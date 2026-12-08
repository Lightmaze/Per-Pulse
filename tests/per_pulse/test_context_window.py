"""A long conversation is projected to fit the model's context.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json

import pytest

from pulse_harness.core.context_window import OMITTED_NOTE, estimate_tokens, fit_context


def _user(text):
    return {"role": "user", "content": text}


def _answer(text):
    return {"role": "assistant", "content": text}


def _call(call_id):
    return {"role": "assistant", "tool_call_count": 1, "content": json.dumps({"text": "", "tool_calls": [
        {"tool_call_id": call_id, "action_request_id": call_id, "name": "read_file", "arguments": {"path": "a"}}]})}


def _result(call_id, size=10):
    return {"role": "tool", "content": json.dumps({"tool_call_id": call_id, "status": "succeeded",
                                                   "output": {"text": "x" * size}})}


def _turns(count, size=300):
    messages = []
    for index in range(count):
        messages += [_user(f"Question {index} " + "q" * size), _call(f"c{index}"),
                     _result(f"c{index}", size), _answer(f"Answer {index} " + "a" * size)]
    return messages


def test_a_conversation_that_fits_is_unchanged():
    messages = _turns(3)
    assert fit_context(messages, 10_000) == tuple(messages)


def test_a_long_conversation_keeps_the_opening_and_the_latest_whole_turns():
    messages = _turns(40)
    budget = 2_000
    fitted = fit_context(messages, budget)
    assert sum(estimate_tokens(m) for m in fitted) <= budget
    assert fitted[0] == {"role": "system", "content": OMITTED_NOTE, "item_id": "context-window:omitted"}
    assert fitted[1] == messages[0]
    window = fitted[2:]
    assert window[0]["role"] == "user"
    assert window == tuple(messages[len(messages) - len(window):])
    assert window[-1] == messages[-1]
    assert len(window) < len(messages) - 1


def test_a_window_never_starts_with_a_tool_result():
    messages = [_user("Start")]
    for index in range(30):
        messages += [_call(f"c{index}"), _result(f"c{index}", 400)]
    messages.append(_answer("Done"))
    fitted = fit_context(messages, 500)
    # Inside one long tool exchange there is no safe cut: nothing is dropped.
    assert fitted == tuple(messages)


def test_plain_json_tool_call_examples_remain_separate_replies():
    messages = [_user("Start")]
    for index in range(30):
        # These have the internal envelope's exact spelling, but no terminal
        # tool-call authority. They must not bind every later reply together.
        example = {**_call(f"example-{index}"), "tool_call_count": 0}
        messages += [example, {"role": "system", "content": "Context " + "x" * 400}]
    fitted = fit_context(messages, 500)
    assert len(fitted) < len(messages)
    assert fitted[-2:] == tuple(messages[-2:])


def test_the_latest_turn_is_kept_whole_even_when_it_is_larger_than_the_budget():
    messages = _turns(5) + [_user("Big " + "b" * 9_000)]
    fitted = fit_context(messages, 1_000)
    assert fitted[-1] == messages[-1]
    assert messages[0] not in fitted


def test_an_oversized_historical_opening_does_not_crowd_out_a_short_followup():
    messages = [_user("ORIGINAL_OPENING " + "x" * 12_000), _answer("Saved the original."),
                _user("Continue with the next step.")]
    original = tuple(dict(message) for message in messages)
    fitted = fit_context(messages, 2_048)
    assert sum(estimate_tokens(message) for message in fitted) <= 2_048
    assert fitted[-1] == messages[-1]
    assert messages[0] not in fitted
    assert fitted[0]["content"] == OMITTED_NOTE
    assert tuple(messages) == original


def test_durable_large_opening_keeps_its_actual_goal_after_many_turns():
    opening_text = (
        "ORIGINAL_WORK_PURPOSE: analyze the source material. "
        + "long reference passage " * 1200
        + " FINAL_DELIVERABLE: edit the existing report instead of making another."
    )
    opening = {**_user(opening_text), "message_id": "original-work-opening",
               "transcript_seq": 1}
    messages = [opening, _answer("Original result"), *_turns(12, size=180),
                _user("Continue and deliver the corrected file.")]
    fitted = fit_context(messages, 1000)
    assert sum(estimate_tokens(message) for message in fitted) <= 1000
    assert fitted[0]["content"].startswith(OMITTED_NOTE)
    preview = next(message for message in fitted
                   if message.get("message_id") == "original-work-opening")
    assert preview["role"] == "user"
    assert preview["content"].startswith("ORIGINAL_WORK_PURPOSE")
    assert "FINAL_DELIVERABLE: edit the existing report" in preview["content"]
    assert "USER_MESSAGE_MIDDLE_OMITTED" in preview["content"]
    assert "read_history" in preview["content"]
    assert "original-work-opening" in preview["content"]
    assert opening_text not in [message["content"] for message in fitted]
    assert fitted[-1] == messages[-1]
    assert opening["content"] == opening_text


def test_opening_is_optional_only_when_it_cannot_fit_beside_the_current_exchange():
    opening = _user("Original goal " + "x" * 1_800)
    current = [_user("Continue " + "y" * 1_800), _call("current"), _result("current")]
    messages = [opening, _answer("An earlier result."), *current]
    assert estimate_tokens(opening) < 1_000
    assert sum(estimate_tokens(message) for message in current) < 1_000
    fitted = fit_context(messages, 1_000)
    assert opening not in fitted
    assert tuple(fitted[-len(current):]) == tuple(current)
    assert sum(estimate_tokens(message) for message in fitted) <= 1_000


def test_a_first_input_is_never_removed_as_an_old_opening():
    messages = [_user("CURRENT_INPUT " + "x" * 12_000)]
    assert fit_context(messages, 2_048) == tuple(messages)


def test_a_current_exchange_stays_whole_after_an_oversized_opening_is_omitted():
    current = [_user("Read the next part."), _call("current"), _result("current", 9_000)]
    messages = [_user("ORIGINAL_OPENING " + "x" * 12_000), _answer("Done."), *current]
    fitted = fit_context(messages, 2_048)
    assert messages[0] not in fitted
    assert tuple(fitted[-len(current):]) == tuple(current)




def test_long_sourced_work_opening_keeps_the_current_task_in_the_model_preview():
    """A huge selected result cannot hide the task appended to Work B's opening."""
    from per_pulse.page_source import source_content

    task = "Create the complete comparison.csv file using the corrected figures."
    full_text = source_content(
        "work-a", "result-a", "assistant",
        "SOURCE_BEGIN " + "background record " * 2500 + " SOURCE_END",
        task, edited=True,
    )
    original = {"role": "user", "message_id": "persisted-work-b-opening",
                "transcript_seq": 1, "content": full_text}
    fitted = fit_context((original,), 1000)
    assert len(fitted) == 1
    projection = fitted[0]
    assert sum(map(estimate_tokens, fitted)) <= 1000
    assert projection["message_id"] == original["message_id"]
    assert projection["role"] == "user"
    assert projection["content"].startswith("Selected source for this page")
    assert "USER_MESSAGE_MIDDLE_OMITTED" in projection["content"]
    assert task in projection["content"]
    assert "background record " * 150 not in projection["content"]
    assert "read_history" in projection["content"]
    assert "message_id=" in projection["content"]
    assert "persisted-work-b-opening" in projection["content"]
    assert original["content"] == full_text


def test_long_sourced_work_preview_preserves_multibyte_task_end_without_splicing():
    """The model receives complete CJK task text, not an invented continuous quote."""
    full_text = "源材料：" + "实验记录与背景。" * 4000 + "最终要求：生成真实结果文件。"
    original = {"role": "user", "message_id": "cjk-work-b-opening",
                "transcript_seq": 1, "content": full_text}
    fitted = fit_context((original,), 900)
    assert sum(map(estimate_tokens, fitted)) <= 900
    preview = fitted[0]["content"]
    assert "源材料：" in preview
    assert "最终要求：生成真实结果文件。" in preview
    assert "USER_MESSAGE_MIDDLE_OMITTED" in preview
    assert "read_history" in preview
    assert full_text not in preview


def test_large_current_tool_result_is_addressable_without_replaying_the_action():
    result = {**_result("current", 18_000), "message_id": "saved-tool-message-7",
              "item_id": "tool-result:current", "transcript_seq": 7}
    messages = [_user("Opening goal"), _answer("Previous answer"),
                _user("Read and continue."), _call("current"), result]
    original = tuple(dict(message) for message in messages)
    fitted = fit_context(messages, 1_000)
    assert sum(estimate_tokens(message) for message in fitted) <= 1_000
    assert fitted[-3]["role"] == "user"
    assert fitted[-2] == messages[-2]  # tool-call authority stays intact
    note = json.loads(fitted[-1]["content"])
    assert note["tool_call_id"] == "current"
    assert note["status"] == "succeeded"
    reference = note["output"]["context_window"]
    assert reference["message_id"] == "saved-tool-message-7"
    assert reference["original_chars"] == len(result["content"])
    assert "read_history" in reference["next_step"]
    assert "x" * 18_000 not in fitted[-1]["content"]
    assert tuple(messages) == original  # saved original is unchanged



def test_oversized_first_tool_exchange_still_keeps_the_first_user_goal():
    result = {**_result("first", 20_000), "message_id": "saved-first-tool-5"}
    messages = [_user("Investigate this file."), _call("first"), result]
    fitted = fit_context(messages, 1_000)
    assert sum(estimate_tokens(item) for item in fitted) <= 1_000
    assert fitted[0] == messages[0]
    assert fitted[1] == messages[1]
    assert json.loads(fitted[2]["content"])["output"]["context_window"]["message_id"] == "saved-first-tool-5"
    assert not any(item.get("content") == OMITTED_NOTE for item in fitted)
    assert result == messages[-1]


def test_unaddressable_current_tool_result_is_not_silently_discarded():
    messages = [_user("Read"), _call("current"), _result("current", 18_000)]
    fitted = fit_context(messages, 1_000)
    assert fitted[-1] == messages[-1]  # no trusted message_id, no false pointer
    assert sum(estimate_tokens(message) for message in fitted) > 1_000



def test_projected_history_page_points_to_its_original_source_not_its_recall_receipt():
    original_source = "original-saved-tool-result"
    recalled = {
        "tool_call_id": "read_history-call",
        "status": "succeeded",
        "output": {
            "kind": "historical_reference",
            "source": {"role": "tool", "message_id": original_source},
            "offset": 512,
            "next_offset": 1024,
            "content": "多字节记录" * 3000,
        },
    }
    messages = [_user("Read the next page."), _call("read_history-call"),
                {"role": "tool", "message_id": "unreadable-recall-tool-receipt",
                 "content": json.dumps(recalled, ensure_ascii=False)}]
    fitted = fit_context(messages, 1200)
    assert sum(estimate_tokens(message) for message in fitted) <= 1200
    reference = json.loads(fitted[-1]["content"])["output"]["context_window"]
    assert reference["state"] == "historical_page_available_from_original"
    assert reference["message_id"] == original_source
    assert reference["role"] == "tool"
    assert reference["offset"] == 512 and reference["next_offset"] == 1024
    assert "read_history" in reference["next_step"]
    assert "unreadable-recall-tool-receipt" not in fitted[-1]["content"]
    assert "多字节记录" not in fitted[-1]["content"]


def test_oversized_history_search_never_gets_an_unreadable_recall_pointer():
    search = {
        "tool_call_id": "search-history-call",
        "status": "succeeded",
        "output": {
            "kind": "historical_reference",
            "matches": [{"source": {"role": "tool", "message_id": "old"}}] * 1200,
        },
    }
    result = {"role": "tool", "message_id": "excluded-search-history-receipt",
              "content": json.dumps(search)}
    messages = [_user("Search old decisions."), _call("search-history-call"), result]
    fitted = fit_context(messages, 1200)
    assert fitted[-1] == result
    assert sum(estimate_tokens(message) for message in fitted) > 1200


def test_old_saved_tool_output_is_paged_so_a_completed_correction_stays_in_context():
    """The model sees the prior decision, without resending a huge saved read."""
    large = {**_result("large-read", 18_000), "message_id": "durable-old-read"}
    messages = [
        _user("The project goal"), _answer("Beginning work."),
        _user("Correction: deliver a finished file, not an outline."),
        _call("large-read"), large,
        _answer("I will write the finished file."),
        _user("Continue the implementation now."),
    ]
    original = tuple(dict(message) for message in messages)
    fitted = fit_context(messages, 1_200)
    assert sum(estimate_tokens(message) for message in fitted) <= 1_200
    assert messages[2] in fitted
    assert messages[3] in fitted  # tool-call authority stays beside its result
    assert messages[5:] == list(fitted[-2:])
    compacted, = (message for message in fitted if message.get("role") == "tool")
    reference = json.loads(compacted["content"])["output"]["context_window"]
    assert reference["message_id"] == "durable-old-read"
    assert reference["state"] == "saved_result_available_by_page"
    assert "read_history" in reference["next_step"]
    assert "x" * 18_000 not in compacted["content"]
    assert tuple(messages) == original



def test_older_result_that_blocks_a_whole_turn_is_paged_even_below_the_large_threshold():
    """Page a modest saved output only when it blocks the prior decision."""
    saved = {**_result("modest", 2_300), "message_id": "durable-modest-result"}
    messages = [
        _user("Opening"), _answer("Initial reply"),
        _user("Correction: the actual deliverable must be finished."),
        _call("modest"), saved, _answer("The correction is adopted."),
        _user("Continue " + "c" * 1_700),
    ]
    assert estimate_tokens(saved) < 1024
    fitted = fit_context(messages, 1_200)
    assert sum(estimate_tokens(message) for message in fitted) <= 1_200
    assert messages[2] in fitted and messages[5] in fitted
    projected, = (message for message in fitted if message.get("role") == "tool")
    assert json.loads(projected["content"])["output"]["context_window"]["message_id"] == "durable-modest-result"
    assert saved["content"] != projected["content"]



def test_old_unsaved_tool_output_cannot_be_replaced_with_an_unreadable_pointer():
    """When no durable message ID exists, preserve the original authority."""
    messages = [
        _user("The project goal"), _answer("Beginning work."),
        _user("Correction: deliver a finished file, not an outline."),
        _call("large-read"), _result("large-read", 18_000),
        _answer("I will write the finished file."),
        _user("Continue the implementation now."),
    ]
    fitted = fit_context(messages, 1_200)
    assert messages[2] not in fitted  # the oversized old turn must be omitted
    assert fitted[-1] == messages[-1]
    assert not any(message.get("role") == "tool" for message in fitted)



def test_budget_must_be_positive():
    with pytest.raises(ValueError):
        fit_context([], 0)



def test_omitted_user_corrections_keep_exact_recall_sources_without_a_new_instruction():
    """A long Work exposes an older correction and keeps the active turn whole."""
    messages = []
    for index in range(28):
        messages.extend((
            {"role": "user", "message_id": f"user-{index}",
             "transcript_seq": index * 2 + 1,
             "content": f"Correction {index}: ship a finished working artifact. " + "detail " * 90},
            {"role": "assistant", "message_id": f"answer-{index}",
             "transcript_seq": index * 2 + 2,
             "content": f"Acknowledged {index}. " + "response " * 35},
        ))
    before = tuple(dict(item) for item in messages)
    budget = 1_600
    fitted = fit_context(messages, budget)
    assert sum(estimate_tokens(message) for message in fitted) <= budget
    assert fitted[-1] == messages[-1]
    assert fitted[0]["role"] == "system"
    note = fitted[0]["content"]
    assert OMITTED_NOTE in note
    assert "Recent omitted user messages" in note
    assert "role='user'" in note
    assert "not fresh instructions" in note
    source_lines = [line for line in note.splitlines() if line.startswith('{"message_id":')]
    assert 1 <= len(source_lines) <= 2
    omitted = [item for item in messages[2:] if item["role"] == "user"
               and item not in fitted]
    assert omitted
    for line in source_lines:
        entry = json.loads(line)
        source = next(item for item in omitted if item["message_id"] == entry["message_id"])
        assert source["content"].startswith(entry["excerpt"])
        assert entry["truncated"] is True
        assert source["content"] not in note
    assert tuple(messages) == before


def test_omitted_user_previews_never_create_addresses_for_unsaved_messages():
    """Only the real native transcript may supply read_history identities."""
    messages = _turns(24, size=500)
    # A supplied string alone does not make an address; boolean seq values
    # must not accidentally count as integers either.
    for index, item in enumerate(messages):
        if item["role"] == "user" and index:
            item["message_id"] = f"unverified-{index}"
            item["transcript_seq"] = True
    result = fit_context(messages, 1_600)
    assert result[0]["content"] == OMITTED_NOTE
    assert sum(estimate_tokens(item) for item in result) <= 1_600


def test_long_work_fitting_does_not_reencode_omitted_source_bodies(monkeypatch):
    """A continuing Work retains its exact projected decisions as history grows."""
    from pulse_harness.core import context_window

    opening = _user("Compare the source records and deliver a finished file.")
    initial = [opening, _answer("Starting the comparison.")]
    old = _turns(2000, size=2048)
    old_role_reads = 0

    class OmittedMessage(dict):
        def get(self, key, default=None):
            nonlocal old_role_reads
            if key == "role":
                old_role_reads += 1
            return super().get(key, default)

    # Leave room for the bounded look-back that supplies the omitted-user
    # notice. Even the role of distant history must not be read each round.
    old[:-120] = [OmittedMessage(message) for message in old[:-120]]
    recent = _turns(12, size=500)
    for index, message in enumerate(recent, 9001):
        message["message_id"] = f"recent-{index}"
        message["transcript_seq"] = index
    current = [
        _user("Use the corrected figures and finish the report."),
        _call("active-read"),
        {**_result("active-read", 18000), "message_id": "saved-active-read",
         "transcript_seq": 9100},
    ]
    budget = 1600
    expected = fit_context([*initial, *recent, *current], budget)
    original = tuple(dict(item) for item in current)
    older_ids = {id(message) for message in old}
    estimated_old = 0
    original_estimate = context_window.estimate_tokens

    def estimate(message):
        nonlocal estimated_old
        if id(message) in older_ids:
            estimated_old += 1
        return original_estimate(message)

    monkeypatch.setattr(context_window, "estimate_tokens", estimate)
    fitted = fit_context([*initial, *old, *recent, *current], budget)
    assert estimated_old == 0
    assert old_role_reads == 0
    assert fitted == expected
    assert sum(map(original_estimate, fitted)) <= budget
    assert opening in fitted
    assert current[0] in fitted
    assert current[1] in fitted
    assert json.loads(fitted[-1]["content"])["output"]["context_window"]["message_id"] == "saved-active-read"
    assert tuple(current) == original



def test_omitted_long_request_keeps_its_ending_task_and_ignores_blank_pulses():
    """Source addresses and Unicode character offsets survive without splicing."""
    text = "Source notes: " + "背景材料。" * 500 + "Final task: write the corrected report."
    source = {**_user(text), "message_id": "saved-task", "transcript_seq": 3}
    blank = {**_user(""), "message_id": "legacy-pulse", "transcript_seq": 5}
    messages = [_user("Start."), _answer("Ready."), source, _answer("x" * 8000),
                blank, _answer("y" * 8000), _user("Finish it.")]
    fitted = fit_context(messages, 1024)
    note = fitted[0]["content"]
    entries = [json.loads(line) for line in note.splitlines()
               if line.startswith('{"message_id":')]
    entry, = entries
    assert entry["message_id"] == source["message_id"]
    assert "Final task: write the corrected report." in entry["end_excerpt"]
    assert text.startswith(entry["excerpt"])
    assert entry["end_offset"] > len(entry["excerpt"])
    assert text[entry["end_offset"]:] == entry["end_excerpt"]
    assert "legacy-pulse" not in note
    assert sum(map(estimate_tokens, fitted)) <= 1024
    assert source["content"] == text and source not in fitted
    assert fitted[-1] == messages[-1]
