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
        original = messages
        fresh = _fresh_recall(original)
        reading = _fresh_reading(original)

        def finish(result: tuple[Record, ...]) -> tuple[Record, ...]:
            required = (*fresh, *reading)
            if not required or all(row in result for row in required):
                return result
            # The immutable prefix can already include the current receipt
            # when a continuing advisor causes a second request. Rebuild from
            # original records, not the cached paged column.
            live = (_committed_batch(original, max_tokens, window)
                    or _active_chain(original, max_tokens + 2048, committed_window=window))
            if (live and all(row in live for row in required)
                    and sum(map(estimate_tokens, live)) <= max_tokens + 2048):
                return live
            # Ordinary reading receipts already have durable continuation
            # coordinates. Prefer the complete original when it fits the
            # existing allowance; otherwise keep the established paging path.
            if not fresh:
                return result
            if all(row in result for row in fresh):
                return result
            bounded = _bounded_fresh_recall(original, max_tokens, window, fresh)
            if bounded is not None:
                return bounded
            raise ProviderProtocolError(
                "The fresh history page exceeds the input budget. "
                "Use a smaller read_history page or increase P_PULSE_CONTEXT_TOKENS.",
                code="context_capacity_exceeded",
            )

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
                return finish(messages)
        result = self._chapter(messages, max_tokens, total)
        if result is None:
            # Exceptional shape: a single enormous live exchange, a replay
            # projection or an unresolved batch. Page only addressable payloads.
            result = fit_context(messages, max_tokens)
            if sum(map(estimate_tokens, result)) > max_tokens:
                result = _compact_receipts(result)
            if sum(map(estimate_tokens, result)) > max_tokens:
                result = _active_chain(messages, max_tokens) or result
        if sum(map(estimate_tokens, result)) > max_tokens:
            # A committed first tool batch can itself be larger than a
            # *history* target. Keep its exact admitted input and call
            # authority. Bound extra room to one small continuation, never
            # an arbitrary prior transcript or an unaddressable tool dump.
            live = (_committed_batch(messages, max_tokens, window)
                    or _active_chain(messages, max_tokens + 2048, committed_window=window))
            if live:
                return finish(live)
            if fresh and not all(row in result for row in fresh):
                return finish(result)
            raise ProviderProtocolError(
                "The current exchange exceeds the input budget even after paging saved results. "
                "Increase P_PULSE_CONTEXT_TOKENS or send a smaller attachment.",
                code="context_capacity_exceeded",
            )
        return finish(result)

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


def _fresh_recall(rows: Sequence[Record]) -> tuple[Record, ...]:
    """Identify original history pages in the latest tool batch only."""
    i = len(rows)
    while i and rows[i - 1]["role"] == "system" and str(rows[i - 1].get("item_id", "")).startswith("turn-advice:"):
        i -= 1
    end = i
    while i and rows[i - 1]["role"] == "tool":
        i -= 1
    if not i or i == end or rows[i - 1].get("tool_call_count") != end - i:
        return ()
    result = []
    for row in rows[i:end]:
        try:
            data = json.loads(row["content"])
        except (ValueError, RecursionError):
            continue
        output = data.get("output") if isinstance(data, dict) else None
        if isinstance(output, dict) and output.get("kind") == "historical_reference" and row.get("message_id"):
            result.append(row)
    return tuple(result)


def _fresh_reading(rows: Sequence[Record]) -> tuple[Record, ...]:
    """Protect only addressed successful native reading passages in the live batch."""
    end = len(rows)
    while end and rows[end - 1]["role"] == "system" and str(rows[end - 1].get("item_id", "")).startswith("turn-advice:"):
        end -= 1
    start = end
    while start and rows[start - 1]["role"] == "tool":
        start -= 1
    if not start or start == end or rows[start - 1].get("tool_call_count") != end - start:
        return ()
    try:
        calls = json.loads(rows[start - 1]["content"])["tool_calls"]
        identities = {(call["tool_call_id"], call["action_request_id"])
                      for call in calls if call["name"] == "reading"}
    except (ValueError, KeyError, TypeError, RecursionError):
        return ()
    result = []
    for row in rows[start:end]:
        try:
            receipt = json.loads(row["content"])
            output = receipt["output"]
            identity = (receipt["tool_call_id"], receipt["action_request_id"])
            if (row.get("message_id") and identity in identities
                    and receipt["status"] == "succeeded"
                    and output.get("kind") == "pulse.reading-passage.v1"
                    and output.get("receipt_id") == identity[1]):
                result.append(row)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
    return tuple(result)


def _bounded_fresh_recall(rows: Sequence[Record], budget: int, window: int,
                          fresh: tuple[Record, ...]) -> tuple[Record, ...] | None:
    """Return a nonempty prefix of each oversized, freshly read source page.

    Only the request view is shortened. The original receipt, original source
    digest and call authority stay intact in the durable transcript. Resume at
    the first unseen character, not the end of the originally fetched page.
    Search results and malformed/unaddressed receipts cannot use this path.
    """
    # Use the validated assistant batch, not an arbitrary tool's claim that
    # its output is a historical reference.
    begin = next((i for i in range(len(rows) - 1, 0, -1) if _boundary_at(rows, i)), 0)
    # Only the live exchange can be returned by either continuation path.
    # Do not rebuild or traverse the settled transcript on each page-size trial.
    live_rows = rows[begin:]
    omitted_prefix = bool(begin)
    call_row = next((row for row in reversed(live_rows) if row.get("tool_call_count")), None)
    try:
        calls = json.loads(call_row["content"])["tool_calls"] if call_row else []
        read_ids = {(call["tool_call_id"], call["action_request_id"])
                    for call in calls if call["name"] == "read_history"}
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    pages = {}
    for row in fresh:
        payload = json.loads(row["content"])
        output = payload["output"]
        source = output.get("source")
        content = output.get("content")
        offset, total = output.get("offset"), output.get("total_chars")
        if ((payload.get("tool_call_id"), payload.get("action_request_id")) not in read_ids
                or payload.get("status") != "succeeded" or not isinstance(source, dict)
                or source.get("role") not in {"user", "assistant", "tool"}
                or not isinstance(source.get("message_id"), str) or not source["message_id"]
                or not isinstance(content, str) or not content
                or type(offset) is not int or type(total) is not int
                or not 0 <= offset < offset + len(content) <= total
                or output.get("next_offset") != (offset + len(content)
                    if offset + len(content) < total else None)):
            continue
        pages[id(row)] = (payload, output, content, offset)
    if not pages:
        return None

    def attempt(cap: int) -> tuple[Record, ...] | None:
        replacements = {}
        for key, (payload, output, content, offset) in pages.items():
            if len(content) <= cap:
                continue
            view = {**output, "content": content[:cap], "next_offset": offset + cap,
                    "context_window": {"state": "historical_page_shortened_for_request",
                        "original_page_end": offset + len(content),
                        "next_step": "Continue read_history at next_offset on the same original source."}}
            replacements[key] = {**payload, "output": view}
        def project(row):
            payload = replacements.get(id(row))
            return ({**row, "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}
                    if payload is not None else row)
        modified = tuple(project(row) for row in live_rows)
        required = tuple(project(row) for row in fresh)
        for candidate in (_committed_batch(modified, budget, window, omitted_prefix=omitted_prefix),
                          _active_chain(modified, budget + 2048, committed_window=window,
                                        omitted_prefix=omitted_prefix)):
            if (candidate and all(row in candidate for row in required)
                    and sum(map(estimate_tokens, candidate)) <= budget + 2048):
                return candidate
        return None

    # Reserve at least one visible character for every nonempty source page.
    # Bound the search by the actual page length, not the historical transcript.
    best = attempt(1)
    if best is None:
        return None
    lo, hi = 2, max(len(page[2]) for page in pages.values())
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = attempt(mid)
        if candidate is not None:
            best, lo = candidate, mid + 1
        else:
            hi = mid - 1
    return best


def _committed_batch(rows: Sequence[Record], budget: int, window: int, *,
                     omitted_prefix: bool = False) -> tuple[Record, ...]:
    begin = next((i for i in range(len(rows) - 1, 0, -1) if _boundary_at(rows, i)), 0)
    batch = rows[begin:]
    if not batch or not _saved_user_source(batch[0]):
        return ()
    calls = [i for i, r in enumerate(batch) if r.get("tool_call_count")]
    if len(calls) != 1:
        return ()
    end = calls[0] + 1
    count = batch[end - 1]["tool_call_count"]
    tools, advice = batch[end:end + count], batch[end + count:]
    if (not tools or len(tools) != count
            or any(r["role"] != "tool" or not r.get("message_id") for r in tools)
            or any(r["role"] != "system" or not r.get("message_id")
                   or not str(r.get("item_id", "")).startswith("turn-advice:")
                   for r in advice)):
        return ()
    notice = ({"role": "system", "item_id": "context-window:omitted",
               "content": OMITTED_NOTE},) if begin or omitted_prefix else ()
    # A user input larger than the entire window was already paged
    # before the call. Conversely, a new notice may have reduced only
    # the *remaining* budget. Prefer the intact instruction in that case.
    opening = _project_saved_user_input(batch[0], window)
    if opening is not None:
        batch = (opening, *batch[1:])
    limit = budget + 2048
    if sum(map(estimate_tokens, (*notice, *batch))) <= limit:
        return (*notice, *batch)
    retained = (*batch[:end], *(_project_saved_tool_result(r) or r for r in tools), *advice)
    if sum(map(estimate_tokens, (*notice, *retained))) <= limit:
        return (*notice, *retained)
    # The reserve still counts against the very same bound. A smaller
    # addressed opening is a last resort after paging the tool results.
    if budget < window:
        smaller = _project_saved_user_input(rows[begin], budget)
        if smaller is not None:
            retained = (smaller, *retained[1:])
            if sum(map(estimate_tokens, (*notice, *retained))) <= limit:
                return (*notice, *retained)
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


def _active_chain(rows: Sequence[Record], budget: int, *,
                  committed_window: int | None = None,
                  omitted_prefix: bool = False) -> tuple[Record, ...] | None:
    """Fold completed tool batches before paging the newest observation.

    In particular a read_history page must stay readable. Replacing each
    fresh page by a pointer to itself can otherwise cause endless re-reads.
    Only the live exchange is scanned. Tool batches are indivisible.
    """
    begin = next((i for i in range(len(rows) - 1, 0, -1) if _boundary_at(rows, i)), 0)
    if not rows or rows[begin].get("role") != "user":
        return None
    calls = [i for i in range(begin + 1, len(rows)) if rows[i].get("tool_call_count")]
    if len(calls) < 2:
        return None
    if committed_window is None and sum(map(estimate_tokens, rows[begin:])) <= budget - 64:
        return None
    if committed_window is not None:
        # The existing continuation allowance is for a completed effect,
        # not an unaddressed transcript or an unresolved tool batch.
        end = calls[-1] + 1
        count = rows[end - 1]["tool_call_count"]
        tools, tail = rows[end:end + count], rows[end + count:]
        if (not _saved_user_source(rows[begin]) or len(tools) != count
                or any(r["role"] != "tool" or not r.get("message_id") for r in tools)
                or any(r["role"] != "system" or not r.get("message_id")
                       or not str(r.get("item_id", "")).startswith("turn-advice:") for r in tail)):
            return None
        for tool in tools:
            try:
                payload = json.loads(tool["content"])
            except (ValueError, RecursionError):
                return None
            if (not isinstance(payload, dict) or not isinstance(payload.get("tool_call_id"), str)
                    or not isinstance(payload.get("status"), str)):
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
    header = (OMITTED_NOTE + "\n" if begin or omitted_prefix else "") + (
        "Earlier tool batches are in history. Saved tool message IDs and statuses, newest first: ")
    marker = {"role": "system", "item_id": "context-window:omitted", "content": header}
    if committed_window is not None:
        # Carry only the latest complete batch and source addresses from older
        # batches. Prefer the original admitted opening and the fresh result.
        opening = _project_saved_user_input(body[0], committed_window)
        if opening is not None:
            body = (opening, *body[1:])
        marker["content"] = header + "[]"
        if sum(map(estimate_tokens, (marker, *body))) > budget:
            # Never replace a fresh history page with directions to reread it.
            # The earlier compacted receipts remain addressable in history.
            def page(row):
                if row["role"] != "tool":
                    return row
                replacement = _project_saved_tool_result(row)
                if (replacement is not None
                        and "historical_page_available_from_original" not in replacement["content"]):
                    return replacement
                return row
            body = tuple(page(row) for row in body)
        if sum(map(estimate_tokens, (marker, *body))) > budget:
            # A continuing advisor can add a different contribution at every
            # tool boundary. Completed-round guidance must not consume all
            # room for the next observation. Keep the first (possibly one-time
            # language/source policy) and the current batch's advice intact;
            # only retire addressed contributions from completed rounds.
            initial_advice = {r["content"] for r in rows[begin + 1:latest]
                              if r["role"] == "system"
                              and str(r.get("item_id", "")).startswith("turn-advice:")
                              and ":round:" not in str(r["item_id"])}
            old_rounds = [r for r in advice.values()
                          if r.get("message_id") and r["content"] not in initial_advice
                          and str(r.get("item_id", "")).startswith("turn-advice:")
                          and ":round:" in str(r["item_id"])
                          and str(r["item_id"]).rpartition(":round:")[2].isdigit()]
            if old_rounds:
                shortened_header = ((OMITTED_NOTE + "\n") if begin or omitted_prefix else "") + (
                    "Earlier completed-round advice is omitted here but retained in the transcript. "
                    "Earlier tool batches are in history. Saved tool message IDs and statuses, newest first: ")
                trial = {**marker, "content": shortened_header + "[]"}
                cost = sum(map(estimate_tokens, (trial, *body)))
                removed = set()
                for r in old_rounds:
                    if cost <= budget:
                        break
                    removed.add(id(r))
                    cost -= estimate_tokens(r)
                if removed:
                    body = tuple(r for r in body if id(r) not in removed)
                    header = shortened_header
                    marker["content"] = header + "[]"
        if sum(map(estimate_tokens, (marker, *body))) > budget:
            smaller = _project_saved_user_input(rows[begin], budget - 2048)
            if smaller is not None:
                body = (smaller, *body[1:])
    room = budget - sum(map(estimate_tokens, body))
    for count in range(min(8, len(receipts)), -1, -1):
        marker["content"] = header + json.dumps(receipts[::-1][:count], separators=(",", ":"))
        if estimate_tokens(marker) <= room:
            return (marker, *body)
    if committed_window is not None:
        return None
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
