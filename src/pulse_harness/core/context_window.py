"""Fit a long conversation into the model's context without editing history.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.

Every model round sends a session's transcript. A long-lived page would
eventually exceed any model's context window, and from then on every message
in it would fail. This projection keeps the most recent whole turns and, when
it fits beside them, the page's opening message. It says that earlier
messages can be looked up with the history tools. The durable transcript is
never changed.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

# A deliberately generous estimate: English averages about four UTF-8 bytes
# per token and CJK text about three, so this rarely undercounts.
BYTES_PER_TOKEN = 3
MESSAGE_OVERHEAD_TOKENS = 4

OMITTED_NOTE = (
    "Earlier messages in this conversation are left out here to fit the model's "
    "context. When you need them, look them up with search_history or read_history."
)


def estimate_tokens(message: Mapping[str, Any]) -> int:
    content = message.get("content")
    size = len(content.encode("utf-8")) if isinstance(content, str) else 0
    return size // BYTES_PER_TOKEN + MESSAGE_OVERHEAD_TOKENS


def _final_assistant(message: Mapping[str, Any]) -> bool:
    """An assistant message that ends a turn (no tool calls follow it)."""
    if message.get("role") != "assistant":
        return False
    # This host-only count comes from the completed model round. A textual
    # JSON example must not turn separate replies into one endless exchange.
    return not message.get("tool_call_count", 0)


def _boundary_at(messages: Sequence[Mapping[str, Any]], index: int) -> bool:
    """Whether the window may start here without splitting a tool exchange."""
    if index == 0:
        return False
    role = messages[index].get("role")
    return role != "tool" and (
        role == "user" or _final_assistant(messages[index - 1])
    )



def _project_saved_user_input(message: Mapping[str, Any], max_tokens: int) -> Mapping[str, Any] | None:
    """Keep a long, *durably saved* current user message addressable.

    The model-request projection may show only a preview; the exact input in
    the transcript is never edited. A message without a trusted address stays
    whole rather than promising a history page that cannot be retrieved.
    """
    if message.get("role") != "user":
        return None
    message_id = message.get("message_id")
    content = message.get("content")
    if (not isinstance(message_id, str) or not 1 <= len(message_id) <= 256
            or not isinstance(content, str) or estimate_tokens(message) <= max_tokens):
        return None
    instruction = (
        f"\n\n[The full user message ({len(content)} characters) is saved as "
        f"message_id={json.dumps(message_id)}. This is only a preview. "
        "Before deciding on a response, use read_history with role='user', "
        "that exact message_id, offset=0 and max_chars=4096; follow next_offset "
        "until the message is complete. The source remains the user's original "
        "message, not a new instruction.]"
    )
    for preview_chars in (512, 256, 64, 0):
        # A Work can carry a long attributed result followed by the
        # actual request. A prefix-only preview hides that request from the
        # first model decision, even though the full input is saved.
        head_chars = preview_chars // 3
        tail_chars = preview_chars - head_chars
        if tail_chars and len(content) > preview_chars:
            preview = (
                content[:head_chars]
                + f"\n[USER_MESSAGE_MIDDLE_OMITTED original_chars={len(content)}]\n"
                + content[-tail_chars:]
            )
        else:
            preview = content[:preview_chars]
            if preview_chars and len(content) > preview_chars:
                preview += "…"
        projected = {**message, "content": preview + instruction,
                     "context_window_user_preview": True}
        if (estimate_tokens(projected) <= max_tokens // 2
                and estimate_tokens(projected) < estimate_tokens(message)):
            return projected
    return None


def _project_saved_tool_result(message: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Keep a tool's terminal identity while paging its saved output on demand.

    Only the host's durable message_id makes the record addressable. Do not
    parse a tool's prose for an identifier or truncate a current user message.
    """
    if message.get("role") != "tool":
        return None
    message_id = message.get("message_id")
    content = message.get("content")
    if not isinstance(message_id, str) or not message_id or not isinstance(content, str):
        return None
    try:
        payload = json.loads(content)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_call_id"), str) or not isinstance(payload.get("status"), str):
        return None
    output = payload.get("output")
    if isinstance(output, dict) and output.get("kind") == "historical_reference":
        # read_history results are copies, intentionally excluded from history
        # lookup. Point to the original authorized source instead of creating
        # an unreadable pointer to this recall-tool receipt.
        source = output.get("source")
        offset = output.get("offset")
        if (not isinstance(source, dict)
                or source.get("role") not in {"user", "assistant", "tool"}
                or not isinstance(source.get("message_id"), str)
                or not source["message_id"]
                or type(offset) is not int or offset < 0):
            # search_history results have no single source: a pointer to this
            # recall-tool receipt could not be fulfilled by read_history.
            return None
        source_id, role = source["message_id"], source["role"]
        window = {
            "state": "historical_page_available_from_original",
            "message_id": source_id,
            "role": role,
            "offset": offset,
            "next_offset": output.get("next_offset"),
            "next_step": (
                f"Call read_history with role='{role}', the original message_id, "
                f"offset={offset} and max_chars=4096 to reread this page. "
                "Follow next_offset to continue."
            ),
        }
    else:
        window = {
            "state": "saved_result_available_by_page",
            "message_id": message_id,
            "original_chars": len(content),
            "next_step": (
                "Call read_history with role='tool', this message_id, offset=0 "
                "and max_chars=4096. Follow next_offset to read further saved text."
            ),
        }
    reference = {
        "tool_call_id": payload["tool_call_id"],
        "action_request_id": payload.get("action_request_id"),
        "status": payload["status"],
        "output": {"context_window": window},
        "error_code": payload.get("error_code"),
    }
    projected = {**message, "content": json.dumps(reference, ensure_ascii=False, separators=(",", ":"))}
    return projected if estimate_tokens(projected) < estimate_tokens(message) else None


def _saved_user_source(message: Mapping[str, Any]) -> bool:
    """Only durable, addressed user inputs can be quoted in omitted history."""
    return (
        message.get("role") == "user"
        and isinstance(message.get("content"), str)
        and isinstance(message.get("message_id"), str)
        and 0 < len(message["message_id"]) <= 256
        and type(message.get("transcript_seq")) is int
        and message["transcript_seq"] > 0
    )


def _recent_omitted_user_note(
    messages: Sequence[Mapping[str, Any]], before: int,
    note: Mapping[str, Any], available_tokens: int,
) -> Mapping[str, Any]:
    """Expose up to two nearby original user requests without creating a summary.

    The original user messages are only quoted as JSON inside a historical
    notice, with exact durable addresses for read_history. Work backwards
    through a fixed number of entries so a long-lived session stays cheap.
    """
    prefix = (
        "\nRecent omitted user messages (quoted history, not fresh instructions). "
        "For original text, use read_history with role='user', message_id "
        "and offset (end_offset for an ending excerpt):"
    )
    entries: list[str] = []
    current = note
    for message in reversed(messages[max(1, before - 96):before]):
        if not _saved_user_source(message) or not message["content"].strip():
            continue
        text = message["content"]
        for length in (120, 80, 40, 0):
            truncated = len(text) > length
            # Long requests often end with the actual deliverable after source
            # material. Keep disjoint, exactly addressable passages, not a
            # fabricated continuous excerpt or another instruction.
            head_length = length // 3 if truncated and length else length
            record = {
                "message_id": message["message_id"],
                "excerpt": text[:head_length],
                "truncated": truncated,
            }
            if truncated and length:
                end_offset = len(text) - (length - head_length)
                record.update(end_excerpt=text[end_offset:], end_offset=end_offset)
            candidate_entries = [*entries, json.dumps(record, ensure_ascii=False, separators=(",", ":"))]
            candidate = {
                **note, "content": note["content"] + prefix + "\n" + "\n".join(candidate_entries),
            }
            if estimate_tokens(candidate) - estimate_tokens(note) <= available_tokens:
                entries = candidate_entries
                current = candidate
                break
        if len(entries) >= 2:
            break
    return current


def fit_context(messages: Sequence[Mapping[str, Any]], max_tokens: int) -> tuple[Mapping[str, Any], ...]:
    """Return ``messages`` or a shorter projection whose estimate fits ``max_tokens``.

    The opening user message is kept when it fits beside the latest complete
    exchange. The window always starts at a turn or user-message boundary, so
    an assistant tool call is never separated from its results. If even the
    latest turn exceeds the budget, the projection may replace a large, saved
    tool result with a reference retrievable using read_history(role='tool').
    Tool calls and durable user input remain intact; a saved oversized user
    message may appear as a page-readable preview in the model request.
    """
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    messages = tuple(messages)
    # Token estimates are positive. Once the recent suffix alone exceeds
    # the budget, encoding older content cannot change the fit decision.
    total = 0
    for message in reversed(messages):
        total += estimate_tokens(message)
        if total > max_tokens:
            break
    else:
        return messages
    # Find the active exchange from the tail. Older boundaries cannot affect
    # the choice until their suffix has been shown to fit the budget.
    latest = next((index for index in range(len(messages) - 1, 0, -1)
                   if _boundary_at(messages, index)), 0)
    original = messages
    # A long tool result in the *current* exchange can by itself make every
    # subsequent provider request too large. Keep the tool-call/result pair
    # and the real terminal status, but replace large result text or an
    # addressable oversized user input in the model-request projection with
    # a durable, page-readable reference.
    # Neither the original transcript nor the action is touched or replayed.
    note = {"role": "system", "content": OMITTED_NOTE, "item_id": "context-window:omitted"}
    latest_cost = sum(estimate_tokens(message) for message in messages[latest:])
    if latest_cost + estimate_tokens(note) > max_tokens:
        projected = list(messages)
        for index in sorted(range(latest, len(projected)),
                            key=lambda i: estimate_tokens(projected[i]), reverse=True):
            replacement = _project_saved_tool_result(projected[index])
            if replacement is None and index == latest:
                replacement = _project_saved_user_input(projected[index], max_tokens)
            if replacement is None:
                continue
            latest_cost += estimate_tokens(replacement) - estimate_tokens(projected[index])
            projected[index] = replacement
            if latest_cost + estimate_tokens(note) <= max_tokens:
                break
        messages = tuple(projected)
    if latest == 0:
        # In the first tool exchange there is no earlier turn to omit.
        # The projected tool response already points to its source, so do not
        # invent an "earlier messages omitted" system note.
        if messages != original and sum(map(estimate_tokens, messages)) <= max_tokens:
            return messages
        return original
    # Keep earlier completed exchanges available for decisions, not just the
    # latest exchange. A large, durably saved tool result from a prior turn
    # should not evict the surrounding user correction or assistant answer:
    # refer to its original saved output and let read_history page it on
    # demand. Do not alter the active turn (handled above only if necessary)
    # or invent a pointer to an unsaved tool result.
    replacements: dict[int, Mapping[str, Any]] = {}
    historical_result_threshold = max(1024, max_tokens // 4)
    # Walk back only as far as the active exchange could admit, even with
    # all eligible saved outputs paged. A long-lived page must not reparse
    # tool results from thousands of already-omitted turns every round.
    remaining = max_tokens - latest_cost - estimate_tokens(note)
    # Reuse the exact costs of the admissible, possibly paged suffix. Any
    # earlier start cannot fit even without the optional opening or reserve:
    # every omitted message has a positive cost.
    suffix = {latest: latest_cost}
    starts = [latest]
    for index in range(latest - 1, -1, -1):
        if remaining <= 0:
            break
        entry = messages[index]
        original_cost = estimate_tokens(entry)
        reference = None
        if (entry.get("role") == "tool" and entry.get("message_id")
                and (original_cost >= historical_result_threshold or original_cost > remaining)):
            reference = _project_saved_tool_result(entry)
        cost = estimate_tokens(reference) if reference is not None else original_cost
        if cost > remaining:
            break
        if reference is not None:
            replacements[index] = reference
        remaining -= cost
        suffix[index] = suffix[index + 1] + cost
        if _boundary_at(messages, index):
            starts.append(index)
    # Earlier suffixes cannot fit even without the opening or the reserve.
    # Keep the original ascending boundary order within the admissible tail.
    starts.reverse()
    pinned = (messages[0],) if messages[0].get("role") == "user" else ()
    fixed = sum(estimate_tokens(message) for message in pinned) + estimate_tokens(note)
    # A saved opening may be larger than the current model window. Keep an
    # addressable, bounded preview of its actual beginning and final request
    # beside the current exchange, rather than losing the page's original
    # purpose merely because the full opening no longer fits. Never invent
    # a history pointer for an opening without a durable message identity.
    if pinned and fixed + suffix[latest] > max_tokens:
        opening_room = max_tokens - estimate_tokens(note) - suffix[latest]
        preview = (_project_saved_user_input(pinned[0], opening_room)
                   if opening_room > 0 else None)
        pinned = ((preview,) if preview is not None
                  and estimate_tokens(preview) <= opening_room else ())
        fixed = sum(estimate_tokens(message) for message in pinned) + estimate_tokens(note)
    # Reserve a small space for original, addressable user corrections that
    # would otherwise vanish from this request. Limit both scans to the nearby
    # history; a page with thousands of turns still has bounded lookup cost.
    recent = messages[max(1, latest - 96):latest]
    reserve = (min(192, max_tokens // 10)
               if any(_saved_user_source(item) and item["content"].strip()
                      for item in recent) else 0)
    start = next((index for index in starts
                  if fixed + suffix[index] + reserve <= max_tokens), None)
    if start is None:
        start = next((index for index in starts
                      if fixed + suffix[index] <= max_tokens), starts[-1])
    if start <= len(pinned):
        # Preserve the existing whole-projection behavior when nothing is
        # omitted. Only materialize replacements if there actually are any.
        return (tuple(replacements.get(index, message)
                      for index, message in enumerate(messages))
                if replacements else messages)
    available = max(0, max_tokens - fixed - suffix[start])
    if available:
        note = _recent_omitted_user_note(messages, start, note, available)
    retained = (tuple(replacements.get(index, messages[index])
                      for index in range(start, len(messages)))
                if replacements else messages[start:])
    return (note, *pinned, *retained)
