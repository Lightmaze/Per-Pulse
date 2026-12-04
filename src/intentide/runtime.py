"""A continuous subject, with independent model, action and event lifetimes.

Only this event loop orchestrates the subject. SQLite commits happen before
external effects; no response terminator implicitly pauses or sleeps the agent.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from typing import Any

from .domain import ActionCancelledBeforeStart, ActionOutcomeUnknown, sample_activity, validate_policy
from .store import Store


def control_tools() -> list[dict[str, Any]]:
    def tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
        return {"type": "function", "function": {"name": name, "description": description,
                "parameters": {"type": "object", "properties": properties,
                               "required": required, "additionalProperties": False}}}
    return [
        tool("set_policy", "Revise the weighted choices for your next activity. The current activity continues until you finish it or its sampled steps run out.",
             {"options": {"type": "array", "items": {"type": "object", "properties": {
                 "id": {"type": "string"}, "title": {"type": "string"},
                 "instruction": {"type": "string"}, "weight": {"type": "number"},
                 "min_steps": {"type": "integer"}, "max_steps": {"type": "integer"}},
                 "required": ["id", "title", "instruction", "weight", "min_steps", "max_steps"]}},
              "reason": {"type": "string"}}, ["options", "reason"]),
        tool("set_intentions", "Replace your durable, revisable intentions. Keep still-relevant intentions when making a change.",
             {"intentions": {"type": "array", "items": {"type": "string"}}}, ["intentions"]),
        tool("finish_activity", "Finish the current activity and sample the next one from your policy, without ending your awake cycle.",
             {"reason": {"type": "string"}}, ["reason"]),
        tool("sleep", "Enter deliberate sleep. Sample a wake delay once from the given range and persist it. Pending actions continue; a human message may wake you.",
             {"min_seconds": {"type": "number"}, "max_seconds": {"type": "number"},
              "reason": {"type": "string"}}, ["min_seconds", "max_seconds", "reason"]),
        tool("recall_event", "Read a retained event by its positive sequence number, including earlier experiences and full action receipts. Read up to 1200 characters per call; continue long events from the returned next_offset.",
             {"seq": {"type": "integer", "minimum": 1},
              "offset": {"type": "integer", "minimum": 0, "default": 0},
              "limit": {"type": "integer", "minimum": 1, "maximum": 1200, "default": 1200}}, ["seq"]),
    ]


class Runtime:
    def __init__(self, store: Store, provider: Any, executor: Any, *,
                 rng: random.Random | None = None, max_actions: int = 8, max_pending: int = 64,
                 clock: Any = time.time):
        if max_actions < 1:
            raise ValueError("max_actions must be positive")
        if max_pending < max_actions:
            raise ValueError("max_pending must be at least max_actions")
        self.store, self.provider, self.executor = store, provider, executor
        self.rng, self.clock = rng or random.Random(), clock
        self.max_actions = max_actions
        self.max_pending = max_pending
        self._signal = asyncio.Event()
        self._main: asyncio.Task | None = None
        self._model: asyncio.Task | None = None
        self._request_id: str | None = None
        self._workers: dict[str, asyncio.Task] = {}
        self._timer_workers: set[str] = set()
        self._closing = False
        self._input_seq = 0
        self._generation = 0
        self._failures = 0
        self._retry_at = 0.0
        self._execution_recovery_error: str | None = None
        self._tools = control_tools() + executor.tool_definitions()
        self._action_names = {item["function"]["name"] for item in executor.tool_definitions()}

    def _commit(self, state: dict, *events: tuple[str, dict], actions: list[dict] | None = None) -> dict:
        return self.store.commit(state, events=list(events), actions=actions or [])

    async def start(self) -> None:
        if self._main and not self._main.done():
            return
        self._execution_recovery_error = None
        await self._reconcile_executions()
        self.store.recover_actions()
        self._closing = False
        self._commit(self.store.load(), ("runtime.started", {}))
        self._main = asyncio.create_task(self._run(), name="intentide-subject")

    async def shutdown(self) -> None:
        """Close the host without changing the subject's persisted awake/sleep mode."""
        self._closing = True
        self._signal.set()
        if self._model:
            self._model.cancel()
        for worker in self._workers.values():
            worker.cancel()
        if self._main:
            await asyncio.gather(self._main, return_exceptions=True)
        if self._model:
            await asyncio.gather(self._model, return_exceptions=True)
        await asyncio.gather(*self._workers.values(), return_exceptions=True)
        # A model reply may have arrived just before close, or an adapter may
        # return one during cancellation. Keep its accounting, not its decision.
        # A cancelled sandbox may carry both partial output and a durable
        # cleanup identity. Settle those facts before generic crash recovery.
        await self._collect()
        await self._reconcile_executions()
        self.store.recover_actions()
        self._commit(self.store.load(), ("runtime.closed", {}))

    async def _reconcile_executions(self) -> None:
        reconcile = getattr(self.executor, "reconcile", None)
        if reconcile is None:
            if self.store.pending_execution_cleanup(limit=1):
                self._execution_recovery_error = "This host cannot reconcile a retained Python execution. Restore its sandbox and restart the host."
                self._commit(self.store.load(), ("execution.cleanup_error", {"message": self._execution_recovery_error}))
            return
        after = ""
        while actions := self.store.pending_execution_cleanup(after=after):
            try:
                await reconcile(actions, self.store.record_execution)
            except Exception:
                # Keep all unresolved identities, and keep ordinary life and
                # inspection available without starting another Python effect.
                self._execution_recovery_error = "Python execution cleanup could not be confirmed. Restart the host after restoring its sandbox."
                self._commit(self.store.load(), ("execution.cleanup_error", {"message": self._execution_recovery_error}))
                return
            after = actions[-1]["id"]

    def _capabilities(self) -> dict:
        describe = getattr(self.executor, "capabilities", None)
        capabilities = describe() if describe else {}
        if self._execution_recovery_error:
            capabilities = {**capabilities, "python_execution": {
                "available": False, "reason": self._execution_recovery_error,
            }}
        return capabilities

    async def _execute_action(self, action: dict) -> dict:
        if action["name"] == "run_python" and self._execution_recovery_error:
            raise ValueError(self._execution_recovery_error)
        execute = getattr(self.executor, "execute_action", None)
        if execute is not None:
            return await execute(action, self.store.record_execution)
        # Explicit test executors and ordinary independent actions need no
        # external-process lifecycle protocol.
        return await self.executor.execute(action["name"], action["arguments"])

    async def control(self, command: str) -> dict:
        if command not in {"pause", "resume", "stop"}:
            raise ValueError("Control must be pause, resume or stop")
        if command == "resume" and self._main and self._main.done():
            raise ValueError("The Intentide host is no longer running. Restart the Intentide host before resuming.")
        state = self.store.load()
        state["generation"] += 1
        state["mode"] = {"pause": "paused", "resume": "awake", "stop": "stopped"}[command]
        if command == "resume":
            state.update(wake_at=None, sleep_reason=None, last_error=None)
            self._retry_at = 0
            self._failures = 0
        self.store.commit(state, events=[("control." + command, {})], stop_actions=command == "stop")
        if self._model:
            self._model.cancel()
        if command == "stop":
            for worker in self._workers.values():
                worker.cancel()
        self._signal.set()
        return self.store.load()

    async def message(self, text: str) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Message must contain text")
        state = self.store.load()
        events = [("human.message", {"text": text})]
        if state["mode"] == "sleeping":
            state.update(mode="awake", wake_at=None, sleep_reason=None)
            events.append(("subject.woke", {"cause": "human.message"}))
        self._commit(state, *events)
        self._signal.set()
        return self.store.load()

    async def direction(self, text: str, expected_version: int) -> dict:
        state = self.store.set_human_direction(text, expected_version)
        if self._model:
            self._model.cancel()
        self._signal.set()
        return state

    def snapshot(self) -> dict:
        state = self.store.load()
        return {"subject": state, "events": self.store.recent_event_views(limit=100),
                "actions": self.store.action_views(limit=200), "runtime_running": bool(self._main and not self._main.done()),
                "model_running": bool(self._model and not self._model.done()),
                "retry_at": self._retry_at or None, "capabilities": self._capabilities()}

    def _begin_cycle(self, state: dict) -> None:
        definitions = self.executor.tool_definitions()
        if self._execution_recovery_error:
            definitions = [tool for tool in definitions if tool["function"]["name"] != "run_python"]
        self._tools = control_tools() + definitions
        self._action_names = {tool["function"]["name"] for tool in definitions}
        if not state["activity"] or state["activity"]["remaining_steps"] <= 0:
            state["activity"] = sample_activity(state["policy"], self.rng)
            state = self._commit(state, ("activity.selected", {
                "activity": state["activity"], "policy": state["policy"]}))
        unread = []
        size = 0
        for event in self.store.events(after=state["seen_event_seq"], limit=100):
            view = self._context_event(event)
            event_size = len(json.dumps(view, ensure_ascii=False))
            if unread and size + event_size > 48_000:
                break
            unread.append(view)
            size += event_size
        self._input_seq = unread[-1]["seq"] if unread else state["seen_event_seq"]
        self._generation = state["generation"]
        # Keep a contiguous working history by size, not twelve implementation
        # events. One action can generate several events; counting those used to
        # evict an activity's source material after a single policy change.
        history = []
        for event in reversed(self.store.events_before(state["seen_event_seq"] + 1, limit=100)):
            view = self._context_event(event)
            event_size = len(json.dumps(view, ensure_ascii=False))
            if size + event_size > 48_000:
                break
            history.append(view)
            size += event_size
        history.reverse()
        context = {"now": self.clock(), "subject": state, "observations": unread,
                   "capabilities": self._capabilities(),
                   "recent_history": history,
                   "history_window": {"first_seq": history[0]["seq"] if history else None,
                                      "earlier_events_available": bool(state["seen_event_seq"] and
                                          (not history or history[0]["seq"] > 1))},
                   "pending_actions": [self._context_action(a) for a in self.store.actions(statuses=["prepared", "running"])],
                   "capacity": {"concurrent_io_actions": self.max_actions,
                                "pending_actions_including_alarms": self.max_pending}}
        self._request_id = str(uuid.uuid4())
        self._model = asyncio.create_task(self.provider.respond(context, self._tools), name="intentide-model")

    def _model_receipt(self, reply: Any = None) -> dict:
        usage = getattr(reply, "usage", None)
        receipt = {"request_id": self._request_id, "usage": usage,
                   "usage_status": "reported" if usage else "unknown"}
        for key in ("response_id", "model"):
            value = getattr(reply, key, None)
            if value is not None:
                receipt[key] = value
        return receipt

    def _discard_model(self, reason: str, outcome: str, reply: Any = None) -> None:
        self._commit(self.store.load(), ("cycle.discarded", {
            "reason": reason, "outcome": outcome, **self._model_receipt(reply),
            "incomplete_reason": getattr(reply, "incomplete_reason", None)}))

    def _apply_reply(self, reply: Any) -> None:
        state = self.store.load()
        if self._closing:
            self._discard_model("Host shutdown superseded the request", "replied", reply)
            return
        if state["generation"] != self._generation or state["mode"] != "awake":
            self._discard_model("Human control superseded the request", "replied", reply)
            return
        state["cycles"] += 1
        state["seen_event_seq"] = self._input_seq
        state["last_error"] = None
        if state["activity"]:
            state["activity"]["remaining_steps"] -= 1
        events: list[tuple[str, dict]] = [("cycle.completed", {
            "cycle": state["cycles"], "text": reply.text, **self._model_receipt(reply),
            "incomplete_reason": getattr(reply, "incomplete_reason", None),
            "activity_id": state["activity"]["id"] if state["activity"] else None})]
        actions = []
        pending_count = len(self.store.actions(statuses=["prepared", "running"]))
        for call in reply.calls:
            try:
                args = call.arguments
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be an object")
                result = self._apply_control_tool(state, call.name, args, events)
                if result is None:
                    if call.name not in self._action_names:
                        raise ValueError("Unknown tool: " + call.name)
                    if pending_count + len(actions) >= self.max_pending:
                        raise ValueError(f"The action queue holds {self.max_pending} pending actions. Continue another activity while they complete.")
                    action_id = str(uuid.uuid4())
                    actions.append({"id": action_id, "name": call.name, "arguments": args})
                    result = {"action_id": action_id, "status": "prepared",
                              "note": "The result will arrive as an observation. You can continue another activity."}
                events.append(("tool.result", {"call_id": call.id, "name": call.name, "result": result}))
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                events.append(("tool.result", {"call_id": call.id, "name": call.name, "error": str(exc)}))
        self._commit(state, *events, actions=actions)
        self._failures = 0
        self._retry_at = 0

    def _apply_control_tool(self, state: dict, name: str, args: dict,
                            events: list[tuple[str, dict]]) -> dict | None:
        if name == "set_policy":
            options = validate_policy(args["options"])
            reason = self._reason(args)
            state["policy"] = {"version": state["policy"]["version"] + 1, "options": options}
            events.append(("policy.changed", {"policy": state["policy"], "reason": reason}))
            return {"version": state["policy"]["version"]}
        if name == "set_intentions":
            intentions = args["intentions"]
            if not isinstance(intentions, list) or len(intentions) > 64 or any(not isinstance(x, str) or not x.strip() for x in intentions):
                raise ValueError("intentions must be a list of at most 64 nonempty strings")
            state["intentions"] = intentions
            events.append(("intentions.changed", {"intentions": intentions}))
            return {"intentions": intentions}
        if name == "finish_activity":
            reason = self._reason(args)
            if state["activity"]:
                state["activity"]["remaining_steps"] = 0
            events.append(("activity.finished", {"reason": reason}))
            return {"next_activity": "Will be sampled at the next awake cycle"}
        if name == "sleep":
            import math
            lo, hi = args["min_seconds"], args["max_seconds"]
            if isinstance(lo, bool) or isinstance(hi, bool) or not isinstance(lo, (float, int)) or not isinstance(hi, (float, int)):
                raise ValueError("Sleep durations must be numbers")
            if not math.isfinite(lo) or not math.isfinite(hi) or not 0 < lo <= hi <= 604800:
                raise ValueError("Sleep range must be positive, ordered and at most seven days")
            reason = self._reason(args)
            if self.store.has_event_after("human.message", self._input_seq):
                raise ValueError("A new human message is waiting. Read it before deciding to sleep.")
            state.update(mode="sleeping", wake_at=self.clock() + self.rng.uniform(lo, hi), sleep_reason=reason)
            events.append(("subject.sleeping", {"wake_at": state["wake_at"], "range_seconds": [lo, hi], "reason": reason}))
            return {"wake_at": state["wake_at"]}
        if name == "recall_event":
            seq, offset, limit = args["seq"], args.get("offset", 0), args.get("limit", 1200)
            if type(seq) is not int or seq < 1 or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1200:
                raise ValueError("seq must be positive, offset nonnegative, and limit between 1 and 1200")
            found = self.store.events(after=seq - 1, limit=1)
            if not found or found[0]["seq"] != seq:
                raise ValueError("Event not found")
            text = json.dumps(found[0], ensure_ascii=False)
            end = min(offset + limit, len(text))
            return {"seq": seq, "text": text[offset:end], "next_offset": end if end < len(text) else None, "total_characters": len(text)}
        return None

    @staticmethod
    def _context_action(action: dict) -> dict:
        # Pending work needs its identity and purpose, not a partial object
        # that silently changes nested values or hides array entries.
        encoded = json.dumps(action, ensure_ascii=False)
        if len(encoded) <= 6000:
            return action
        return {"id": action["id"], "name": action["name"], "status": action["status"],
                "json_excerpt": encoded[:5000], "truncated": True,
                "total_characters": len(encoded),
                "note": "Full arguments are retained in the durable action record and appear in action.updated history events when dispatched."}

    @staticmethod
    def _context_event(event: dict) -> dict:
        # Preserve the receipt's meaning: never shorten text while retaining
        # its original next_offset, or silently discard entries from an array.
        # This is the same JSON encoding used by recall_event, so its cursor
        # continues the excerpt exactly, including non-ASCII text.
        encoded = json.dumps(event, ensure_ascii=False)
        if len(encoded) > 6000:
            return {"seq": event["seq"], "kind": event["kind"], "created_at": event["created_at"],
                    "json_excerpt": encoded[:5000], "truncated": True,
                    "next_offset": 5000, "total_characters": len(encoded),
                    "continuation": "Use recall_event with this seq and next_offset to continue the retained JSON."}
        return event

    @staticmethod
    def _reason(args: dict) -> str:
        reason = args["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a nonempty string")
        return reason

    def _provider_failure(self, exc: Exception) -> None:
        state = self.store.load()
        if self._closing:
            self._discard_model("Host shutdown superseded the request", "failed")
            return
        if state["generation"] != self._generation or state["mode"] != "awake":
            self._discard_model("Human control superseded the request", "failed")
            return
        retryable = bool(getattr(exc, "retryable", False))
        # Provider adapters expose safe messages; unexpected exception details stay out of history.
        message = str(exc) if hasattr(exc, "retryable") else "The model adapter failed unexpectedly."
        state["last_error"] = message
        self._failures += 1
        if retryable:
            delay = min(60.0, 2 ** min(self._failures, 6))
            advised = getattr(exc, "retry_after", None)
            if isinstance(advised, (int, float)) and advised > 0:
                delay = max(delay, advised)
            self._retry_at = self.clock() + delay
        else:
            state["mode"] = "paused"
            self._retry_at = 0.0
        self._commit(state, ("provider.error", {"message": message, "retryable": retryable,
                                               "retry_at": self._retry_at or None,
                                               **self._model_receipt()}))

    async def _collect(self) -> None:
        if self._model and self._model.done():
            task, self._model = self._model, None
            try:
                if task.cancelled():
                    reason = ("Host shutdown superseded the request" if self._closing
                              else "The model request was cancelled")
                    self._discard_model(reason, "cancelled")
                else:
                    try:
                        reply = task.result()
                    except Exception as exc:
                        self._provider_failure(exc)
                    else:
                        self._apply_reply(reply)
            finally:
                self._request_id = None
        for action_id, task in list(self._workers.items()):
            if not task.done():
                continue
            del self._workers[action_id]
            self._timer_workers.discard(action_id)
            action = self.store.action(action_id)
            if action and action["name"] == "alarm":
                if action["status"] != "running":
                    # Stop may have cancelled an alarm after its wait finished
                    # but before its observation was committed.
                    if not task.cancelled():
                        task.exception()
                    continue
                if task.cancelled():
                    # Host shutdown cancels only this in-memory wait. Its
                    # original identity and deadline remain pending in SQLite.
                    continue
            if task.cancelled():
                # Cancellation does not establish whether an external side effect took place.
                execution = action.get("execution") if action else None
                partial = execution.get("partial_result") if isinstance(execution, dict) else None
                result = {**(partial if isinstance(partial, dict) else {}), "reason": "Execution interrupted"}
                self.store.transition_action(action_id, "outcome_unknown", result)
            else:
                try:
                    result = task.result()
                except ActionCancelledBeforeStart as exc:
                    self.store.transition_action(action_id, "cancelled", {"reason": str(exc)})
                except ActionOutcomeUnknown as exc:
                    result = exc.result if exc.result is not None else {"reason": str(exc)}
                    try:
                        json.dumps(result, allow_nan=False)
                    except (ValueError, TypeError):
                        result = {"reason": "The action outcome is uncertain and its partial receipt could not be encoded."}
                    self.store.transition_action(action_id, "outcome_unknown", result)
                except Exception as exc:
                    self.store.transition_action(action_id, "failed", {"error": str(exc)})
                else:
                    try:
                        json.dumps(result, allow_nan=False)
                    except (ValueError, TypeError):
                        self.store.transition_action(action_id, "outcome_unknown", {"error": "The action returned an invalid receipt; inspect the material before repeating it."})
                    else:
                        self.store.transition_action(action_id, "succeeded", result)

    def _dispatch(self) -> None:
        mode = self.store.load()["mode"]
        if mode == "stopped":
            return
        io_workers = len(self._workers) - len(self._timer_workers)
        for action in self.store.actions(statuses=["prepared", "running"]):
            is_timer = action["name"] == "alarm"
            if action["status"] == "running":
                if not is_timer or action["id"] in self._workers:
                    continue
                # Resume an already-started timer after a host restart, even
                # during Pause. Pause still prevents first dispatch below.
            elif mode == "paused":
                continue
            if not is_timer and io_workers >= self.max_actions:
                # Continue to later alarms: a queued I/O effect must not delay
                # starting a timer, and a timer consumes no I/O worker slot.
                continue
            try:
                action = self.store.transition_action(action["id"], "running")
            except ValueError as exc:
                self.store.transition_action(action["id"], "failed", {"error": str(exc)})
                continue
            self._workers[action["id"]] = asyncio.create_task(
                self._execute_action(action), name="action-" + action["id"])
            if is_timer:
                self._timer_workers.add(action["id"])
            else:
                io_workers += 1

    async def _run(self) -> None:
        try:
            while not self._closing:
                self._signal.clear()
                await self._collect()
                state = self.store.load()
                if state["mode"] == "sleeping" and state["wake_at"] <= self.clock():
                    state.update(mode="awake", wake_at=None, sleep_reason=None)
                    state = self._commit(state, ("subject.woke", {"cause": "wake_plan"}))
                self._dispatch()
                state = self.store.load()
                if state["mode"] == "awake" and self._model is None and self.clock() >= self._retry_at:
                    self._begin_cycle(state)
                deadlines = []
                if state["mode"] == "sleeping":
                    deadlines.append(state["wake_at"])
                if state["mode"] == "awake" and self._retry_at > self.clock():
                    deadlines.append(self._retry_at)
                timeout = max(0.0, min(deadlines) - self.clock()) if deadlines else None
                signal = asyncio.create_task(self._signal.wait())
                waiters = [signal, *self._workers.values()]
                if self._model:
                    waiters.append(self._model)
                try:
                    await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    signal.cancel()
                    await asyncio.gather(signal, return_exceptions=True)
        except Exception as exc:
            state = self.store.load()
            state.update(mode="paused", last_error="The runtime stopped after an internal error.")
            self._commit(state, ("runtime.error", {"error_type": type(exc).__name__}))
            raise
