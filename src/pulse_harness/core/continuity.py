"""Compile an append-only conversation into restartable, source-backed chapters.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.

Boundaries are a function of the original transcript and its budget. No hidden
session state, model-generated memory, second transcript or extra model calls.
"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
from typing import Any

from .context_window import (
    OMITTED_NOTE, _boundary_at, _recent_omitted_user_note, _saved_user_source,
    _project_saved_tool_result, _project_saved_user_input, estimate_tokens, fit_context,
)
from .errors import ProviderProtocolError

Record = Mapping[str, Any]


@dataclass
class ChapterIndex:
    """Cumulative costs of the immutable, validated prefix, owned by its cache."""

    costs: list[int] = field(default_factory=lambda: [0])
    _last: Record | None = None
    _paged: list[Record] = field(default_factory=list)
    _paged_costs: list[int] = field(default_factory=lambda: [0])

    def extend(self, prefix: Sequence[Record]) -> None:
        # A rewind invalidates the prefix as a unit. Only the runner's exact
        # append-only immutable sequence is eligible for incremental indexing.
        n = len(self.costs) - 1
        if n and (n > len(prefix) or prefix[n - 1] is not self._last):
            self.costs = [0]
            self._paged_costs = [0]
            self._paged.clear()
            self._last = None
            n = 0
        for row in prefix[n:]:
            self.costs.append(self.costs[-1] + estimate_tokens(row))
            self._last = row

    def compile(self, messages: Sequence[Record], max_tokens: int, *,
                auxiliary_tokens: int = 0) -> tuple[Record, ...]:
        # Auxiliary messages are appended by the caller. An effect (such as
        # recording a notice) can change their size between two decisions.
        # Charge them now without reclassifying the admitted user input.
        if auxiliary_tokens < 0 or auxiliary_tokens >= max_tokens:
            raise ValueError("invalid auxiliary context reservation")
        window = max_tokens
        max_tokens -= auxiliary_tokens
        # Callers supply the indexed prefix followed by an ephemeral live tail.
        n = len(self.costs) - 1
        if n and (n > len(messages) or messages[n - 1] is not self._last):
            raise ValueError("conversation index does not match the validated prefix")
        total = self.costs[-1] + sum(map(estimate_tokens, messages[n:]))
        if total <= max_tokens:
            return tuple(messages)
        # First reduce the cost of *observations*, preserving the decisions
        # around them. Never page the fresh tool result on this path. Lazily
        # build the second cost column once per immutable transcript record.
        for i in range(len(self._paged), n):
            row = messages[i]
            cost = self.costs[i + 1] - self.costs[i]
            if row["role"] == "tool" and cost >= 1024:
                ref = _project_saved_tool_result(row)
                if ref is not None:
                    row, cost = ref, estimate_tokens(ref)
            self._paged.append(row)
            self._paged_costs.append(self._paged_costs[-1] + cost)
        if self._paged_costs[-1] != self.costs[-1]:
            messages = (*self._paged, *messages[n:])
            total += self._paged_costs[-1] - self.costs[-1]
            if total <= max_tokens:
                return messages
        result = self._chapter(messages, max_tokens, total)
        if result is None:
            # Exceptional shape: a single enormous live exchange, a replay
            # projection or an unresolved batch. Page only addressable payloads.
            result = fit_context(messages, max_tokens)
            newest_is_recall = (messages and messages[-1]["role"] == "tool"
                                 and "historical_page_available_from_original" in result[-1]["content"]
                                 and result[-1] != messages[-1])
            if not newest_is_recall and sum(map(estimate_tokens, result)) > max_tokens:
                result = _compact_receipts(result)
            if newest_is_recall or sum(map(estimate_tokens, result)) > max_tokens:
                result = _active_chain(messages, max_tokens) or result
        if sum(map(estimate_tokens, result)) > max_tokens:
            # A committed first tool batch can itself be larger than a
            # *history* target. Keep its exact admitted input and call
            # authority. Bound extra room to one small continuation, never
            # an arbitrary prior transcript or an unaddressable tool dump.
            live = _committed_batch(messages, max_tokens, window)
            if live:
                return live
            raise ProviderProtocolError(
                "The current exchange exceeds the input budget even after paging saved results. "
                "Increase P_PULSE_CONTEXT_TOKENS or send a smaller attachment.",
                code="context_capacity_exceeded",
            )
        return result

    def _chapter(self, rows: Sequence[Record], budget: int, total: int) -> tuple[Record, ...] | None:
        if not rows or not _saved_user_source(rows[0]):
            return None
        # Retire a *block* of settled exchanges at a time. Rounding UP in
        # absolute coordinates leaves room for subsequent appends. The live
        # exchange never enters a checkpoint. Reopening rebuilds the same cut.
        opening = estimate_tokens(rows[0])
        reserve = min(4096, budget // 5)
        room = budget - opening - reserve
        if room <= 0:
            return None
        step = max(1, room // 3)
        target = ((total - room + step - 1) // step) * step
        start = bisect_left(self._paged_costs, target, lo=2)
        while start < len(self._paged_costs) and start < len(rows) and not _boundary_at(rows, start):
            start += 1
        if start >= len(self._paged_costs) or start >= len(rows):
            return None
        marker = _checkpoint(rows, start, reserve)
        if estimate_tokens(marker) > reserve:
            return None
        return (marker, rows[0], *rows[start:])


def _committed_batch(rows: Sequence[Record], budget: int, window: int) -> tuple[Record, ...]:
    begin = next((i for i in range(len(rows) - 1, 0, -1) if _boundary_at(rows, i)), 0)
    batch = rows[begin:]
    if not batch or not _saved_user_source(batch[0]):
        return ()
    calls = [i for i, r in enumerate(batch) if r.get("tool_call_count")]
    if len(calls) != 1:
        return ()
    end = calls[0] + 1
    tools = batch[end:]
    if (not tools or len(tools) != batch[end - 1]["tool_call_count"]
            or any(r["role"] != "tool" or not r.get("message_id") for r in tools)):
        return ()
    # A user input larger than the entire window was already paged
    # before the call. Conversely, a new notice may have reduced only
    # the *remaining* budget. Prefer the intact instruction in that case.
    opening = _project_saved_user_input(batch[0], window)
    if opening is not None:
        batch = (opening, *batch[1:])
    limit = budget + 2048
    if sum(map(estimate_tokens, batch)) <= limit:
        return tuple(batch)
    retained = (*batch[:end], *(_project_saved_tool_result(r) or r for r in tools))
    if sum(map(estimate_tokens, retained)) <= limit:
        return retained
    # The reserve still counts against the very same bound. A smaller
    # addressed opening is a last resort after paging the tool results.
    if budget < window:
        smaller = _project_saved_user_input(rows[begin], budget)
        if smaller is not None:
            retained = (smaller, *retained[1:])
            if sum(map(estimate_tokens, retained)) <= limit:
                return retained
    return ()


def _compact_receipts(rows: Sequence[Record]) -> tuple[Record, ...]:
    """Prefer the full chain with concise, still addressable tool receipts."""
    seen = set()
    result = []
    for row in rows:
        if row["role"] == "system" and str(row.get("item_id", "")).startswith("turn-advice:"):
            if row["content"] in seen:
                continue
            seen.add(row["content"])
        if row["role"] == "tool" and row.get("message_id"):
            try:
                receipt = json.loads(row["content"])
            except (ValueError, RecursionError):
                return tuple(rows)
            output = receipt.get("output") if isinstance(receipt, dict) else None
            window = output.get("context_window") if isinstance(output, dict) else None
            if (isinstance(window, dict) and window.get("state") == "saved_result_available_by_page"
                    and window.get("message_id") == row["message_id"]):
                # The durable identity and error/status stay in the envelope.
                # One lookup recipe is enough, however many tools ran.
                data = {**receipt, "output": {"context_window": {
                    "state": window["state"], "message_id": row["message_id"],
                    "next_step": "read_history role=tool offset=0",
                }}}
                row = {**row, "content": json.dumps(data, separators=(",", ":"))}
        result.append(row)
    return tuple(result)


def _active_chain(rows: Sequence[Record], budget: int) -> tuple[Record, ...] | None:
    """Fold completed tool batches before paging the newest observation.

    In particular a read_history page must stay readable. Replacing each
    fresh page by a pointer to itself can otherwise cause endless re-reads.
    Only the live exchange is scanned. Tool batches are indivisible.
    """
    begin = next((i for i in range(len(rows) - 1, 0, -1) if _boundary_at(rows, i)), 0)
    if not rows or rows[begin].get("role") != "user":
        return None
    calls = [i for i in range(begin + 1, len(rows)) if rows[i].get("tool_call_count")]
    if len(calls) < 2 or sum(map(estimate_tokens, rows[begin:])) <= budget - 64:
        return None
    latest = calls[-1]
    while latest > begin + 1 and rows[latest - 1]["role"] == "reasoning":
        latest -= 1
    # Keep current advice without repeatedly replaying identical guidance.
    advice = {}
    receipts = []
    for row in rows[begin + 1:latest]:
        if row["role"] == "system":
            advice[row["content"]] = row
        elif row["role"] == "tool":
            try:
                receipt = json.loads(row["content"])
            except (ValueError, RecursionError):
                return None
            if not isinstance(receipt, dict) or not receipt.get("status") or not row.get("message_id"):
                return None
            output = receipt.get("output")
            if isinstance(output, dict) and output.get("kind") == "historical_reference":
                continue
            receipts.append([row["message_id"], receipt["status"]])
    if not receipts and not any(row["role"] == "tool" for row in rows[begin:latest]):
        return None
    body = (rows[begin], *advice.values(), *rows[latest:])
    header = (OMITTED_NOTE + "\n" if begin else "") + (
        "Earlier tool batches are in history. Saved tool message IDs and statuses, newest first: ")
    marker = {"role": "system", "item_id": "context-window:omitted", "content": header}
    room = budget - sum(map(estimate_tokens, body))
    for count in range(min(8, len(receipts)), -1, -1):
        marker["content"] = header + json.dumps(receipts[::-1][:count], separators=(",", ":"))
        if estimate_tokens(marker) <= room:
            return (marker, *body)
    # One remaining large result may itself require addressable paging.
    marker["content"] = header + "[]"
    return (marker, *fit_context(body, budget - estimate_tokens(marker)))


def _checkpoint_receipt(row: Record) -> dict | None:
    body = row["content"]
    if len(body) > 65536:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
        return None
    output = payload.get("output")
    if isinstance(output, dict):
        window = output.get("context_window")
        if output.get("kind") == "historical_reference" or (
            isinstance(window, dict) and window.get("state") == "historical_page_available_from_original"
        ):
            return None
    return payload


def _checkpoint(rows: Sequence[Record], start: int, limit: int) -> Record:
    """Carry original requests, terminal receipts and answers with lookup keys.

    Never quote reasoning, model tool arguments, historical-reference copies,
    system instructions, or a guessed success. Receipts describe past events.
    """
    marker = {"role": "system", "content": OMITTED_NOTE, "item_id": "context-window:omitted"}
    marker = _recent_omitted_user_note(rows, start, marker, max(0, limit - estimate_tokens(marker)))
    through = rows[start - 1].get("transcript_seq")
    if type(through) is not int:
        return marker
    header = (
        f"\nCheckpoint through record {through}. Historical evidence only. "
        "Recover originals with read_history by role and message_id. Verify current state before acting."
    )
    lines: list[str] = []
    counts = {"assistant": 0, "tool": 0, "user": 0}
    users = 0
    # Recall passages are deliberately absent from the archive. The final
    # assistant answer can quote the same passage verbatim. Keep its address
    # only, including when the recall tool itself was paged or has a long ID.
    # A sample starting halfway through a turn has unknown provenance.
    begin = max(0, start - 128)
    receipts = {}
    address_only = set()
    can_quote = False
    for i in range(begin, start):
        row = rows[i]
        if row.get("role") == "user":
            can_quote = True
        elif row.get("role") == "tool":
            receipt = _checkpoint_receipt(row)
            if receipt is None:
                can_quote = False
            else:
                receipts[i] = receipt
        elif row.get("role") == "assistant" and not can_quote:
            address_only.add(i)

    for i in range(start - 1, max(begin, 1) - 1, -1):
        row = rows[i]
        role = row.get("role")
        mid = row.get("message_id")
        if (role not in counts or counts[role] >= 6 or not isinstance(mid, str)
                or not 0 < len(mid) <= 256 or type(row.get("transcript_seq")) is not int):
            continue
        body = row["content"]
        record = {"role": role, "message_id": mid, "seq": row["transcript_seq"]}
        if role == "tool":
            receipt = receipts.get(i)
            if receipt is None:
                continue
            record.update(status=receipt["status"], action_request_id=receipt.get("action_request_id"))
        else:
            if row.get("tool_call_count") or not body.strip():
                continue
            if role == "user":
                users += 1
                if users <= 2:
                    continue  # already covered by the addressed request section
            if i not in address_only:
                record.update(excerpt=body[:240], original_chars=len(body))
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        trial = marker["content"] + header + "\n" + "\n".join([line, *reversed(lines)])
        if estimate_tokens({"content": trial}) <= limit:
            lines.append(line)
            counts[role] += 1
        if all(n >= 6 for n in counts.values()):
            break
    if not lines:
        return marker
    return {**marker, "content": marker["content"] + header + "\n" + "\n".join(reversed(lines))}
