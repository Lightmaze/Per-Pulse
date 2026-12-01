"""Synthetic HTTP decisions and website bytes; native effects stay real.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import gzip
import json

import httpx

from pulse_harness.adapters import web_read
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_system.core.pulse.autonomy import FIRST_DEPARTURE_ORIENTATION

URL = "https://reading.example/field-notes"
TITLE = "Reading expedition"
ORIGINAL = "Original field observation: café 山川 🌍."
ANSWER = "The sourced reading is saved in expedition.txt."
COMPARE_PREFIX = "Compare the field observation with the later local note for "
COMPARE_CONTRIBUTION = "FIELD_COMPARISON_JSON\n"


def response(content=None, tool=None, arguments=None, tool_id=None):
    deltas = ([{"tool_calls": [{"index": 0, "id": tool_id or "fixture-" + tool,
        "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}]}]
        if tool else [{"content": character} for character in content])
    frames = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    frames.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if tool else "stop"}],
                   "usage": {"prompt_tokens": 80, "completion_tokens": 20}})
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
        content="".join("data: " + json.dumps(item) + "\n\n" for item in frames) + "data: [DONE]\n\n")


class Body(httpx.AsyncByteStream):
    def __init__(self, content):
        self.content = content
    async def __aiter__(self):
        for offset in range(0, len(self.content), 17):
            yield self.content[offset:offset + 17]


class WebFixture:
    def __init__(self, monkeypatch):
        monkeypatch.setenv("PER_PULSE_WEB_FIXTURE_KEY", "explicit-synthetic-credential")
        self.requests, self.web_requests = [], []
        self.follow_all = False
        self.find_phrase = None
        self.gzip = False
        self.media_type = "text/html"
        self.body = '<title>Field observations</title><script>not evidence</script><p>' + ORIGINAL + '</p>'
        self.expected_text = ORIGINAL
        self.output_path = "expedition.txt"
        monkeypatch.setattr(web_read, "_resolve", lambda host, token, deadline: ("8.8.8.8",))
        def website(request):
            self.web_requests.append(str(request.url))
            assert request.headers["host"] == "reading.example"
            assert request.extensions["sni_hostname"] == "reading.example"
            content = self.body if isinstance(self.body, bytes) else self.body.encode()
            if self.gzip:
                content = gzip.compress(content)
            return httpx.Response(200, headers={"content-type": self.media_type + "; charset=utf-8",
                                                **({"content-encoding": "gzip"} if self.gzip else {})},
                                  stream=Body(content))
        monkeypatch.setattr(web_read, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(website), trust_env=False))

    def factory(self, scope):
        def model(request):
            body = json.loads(request.content)
            self.requests.append((scope, body))
            messages = body["messages"]
            material = json.dumps(messages)
            if "UNTRUSTED_REVIEW_DATA_JSON" in material:
                return response('{"mode":"none"}')
            packet = next((row["content"].split("WORK_MATERIAL_JSON\n", 1)[1]
                           for row in messages if isinstance(row.get("content"), str)
                           and "WORK_MATERIAL_JSON\n" in row["content"]), None)
            if packet is not None:
                work = json.loads(packet)
                task = next((row["content"] for row in reversed(work["current_work"]["messages"])
                             if row["role"] == "user"), "")
                if task.startswith(COMPARE_PREFIX):
                    episodes = work.get("posture_experiences", {}).get("episodes", [])
                    web_examples = [item for item in episodes
                                    if item["source"].get("kind") == "native_web_example"]
                    if task.endswith("the local-only review."):
                        assert not web_examples, "A local-only observation reached another Work"
                    elif "candidate_response" not in work and web_examples:
                        assert len(web_examples) == 1
                        saved = web_examples[0]
                        assert saved["scope"] == "subject"
                        assert not saved["encounter_available"]
                        assert not saved["source"]["current_webpage_checked"]
                        assert "evidence" not in saved["source"]
                        assert ORIGINAL in saved["excerpt"]
                        return response("Use the later field note, not the unverified draft. "
                            + COMPARE_CONTRIBUTION + json.dumps({
                                "id": saved["id"], "revision": saved["revision"],
                                "excerpt": saved["excerpt"], "path": "source-history-notes.txt"}))
                return response("PASS")
            boundary = max(i for i, row in enumerate(messages) if row["role"] == "user")
            current = messages[boundary:]
            results = [json.loads(row["content"]) for row in current if row["role"] == "tool"]
            task = current[0]["content"]
            if task.startswith(COMPARE_PREFIX):
                assert "WEB_EXPERIENCE_JSON" not in task
                contributions = [row["content"].split(COMPARE_CONTRIBUTION, 1)[1]
                                 for row in messages if row["role"] == "system"
                                 and isinstance(row.get("content"), str)
                                 and COMPARE_CONTRIBUTION in row["content"]]
                saved = json.JSONDecoder().raw_decode(contributions[-1])[0] if contributions else None
                local_only = task.endswith("the local-only review.")
                if local_only:
                    assert saved is None
                # With no contribution, the ordinary executor would use the
                # unverified draft. The observed file and bytes distinguish the paths.
                chosen = saved["path"] if saved else "unverified-field-note.txt"
                path = "local-only-comparison.txt" if local_only else "ordinary-field-comparison.txt"
                assert all(row["status"] == "succeeded" for row in results), results
                if not results:
                    return response(tool="read_file", arguments={"path": chosen})
                if len(results) == 1:
                    heading = ("Saved observation (" + saved["id"] + "):\n" + saved["excerpt"]
                               if saved else "No shared observation available.")
                    return response(tool="mutate_file", arguments={"path": path,
                        "expected_digest": None, "content": heading + "\n\nLater field note:\n"
                        + results[0]["output"]["content"]})
                if len(results) == 2:
                    return response(tool="work", arguments={"op": "report", "kind": "result",
                        "note": "Completed the ordinary field-note comparison.", "artifact_path": path})
                assert len(results) == 3
                return response("Completed the ordinary field-note comparison.")
            if task.startswith("READ_HISTORY_BATCH:"):
                assert all(row["status"] == "succeeded" for row in results)
                if len(results) < 22:
                    return response(tool="read_file", arguments={"path": "source-history-notes.txt"},
                                    tool_id=f"fixture-history-{task}-{len(results)}")
                return response("Read 22 retained notes. " + task)
            if task.startswith("Read an unsupported webpage"):
                if not results:
                    return response(tool="read_web", arguments={"url": "http://reading.example/plain"})
                assert results[-1]["error_code"] == "web_url_invalid"
                return response("This URL uses HTTP. Try a public HTTPS text page.")
            if (task.startswith("Use the retained field observation for a new task")
                    or ("WEB_EXPERIENCE_JSON" in task
                        and "My request for this Work:\nUse the retained field observation for a new task" in task)):
                if "compare a third field note." in task:
                    saved = json.loads(task.split("WEB_EXPERIENCE_JSON\n", 1)[1].split(
                        "\n\nMy request for this Work:\n", 1)[0])
                    assert saved["excerpt"] and saved["id"]
                    path = "retained-field-comparison.txt"
                    assert all(row["status"] == "succeeded" for row in results)
                    if not results:
                        return response(tool="read_file", arguments={"path": "source-history-notes.txt"})
                    if len(results) == 1:
                        comparison = ("Saved observation (" + saved["id"] + "):\n" +
                                      saved["excerpt"] + "\n\nLater field note:\n" +
                                      results[0]["output"]["content"])
                        return response(tool="mutate_file", arguments={"path": path,
                            "expected_digest": None, "content": comparison})
                    if len(results) == 2:
                        return response(tool="work", arguments={"op": "report", "kind": "result",
                            "note": "Compared the retained observation with the later field note.",
                            "artifact_path": path})
                    assert len(results) == 3
                return response("The follow-up Work completed a separate field-note comparison.")
            if task.startswith("Independent conversation"):
                return response("This independent Work has no web observation.")
            if task.startswith("Recall the original webpage"):
                if not results:
                    return response(tool="search_history", arguments={"query": "Original field observation", "role": "tool"})
                if len(results) == 1:
                    match = results[0]["output"]["matches"][0]
                    return response(tool="read_history", arguments={"message_id": match["source"]["message_id"], "role": "tool"})
                assert ORIGINAL in results[-1]["output"]["content"]
                return response("Recovered the original saved webpage observation.")
            if scope.context_id.startswith("work:"):
                if not results:
                    arguments = {"url": URL}
                    if self.find_phrase is not None:
                        arguments.update({"find": self.find_phrase, "max_chars": 1200})
                    return response(tool="read_web", arguments=arguments)
                observations = [row["output"] for row in results if row.get("output", {}).get("kind") == web_read.KIND]
                if self.follow_all and observations and observations[-1]["next"]:
                    return response(tool="read_web", arguments=observations[-1]["next"],
                                    tool_id="fixture-read_web-" + str(observations[-1]["next"]["offset"]))
                if len(results) == len(observations):
                    observation = observations[-1]
                    assert observation["source"]["scope"] == "extracted_text"
                    text = "".join(row["content"] for row in observations)
                    assert self.expected_text in text
                    return response(tool="mutate_file", arguments={"path": self.output_path, "expected_digest": None,
                        "content": text + "\nSource: " + observation["source"]["url"] + "\n"})
                if len(results) == len(observations) + 1:
                    return response(tool="work", arguments={"op": "report", "kind": "result", "note": ANSWER})
                return response(ANSWER)
            if FIRST_DEPARTURE_ORIENTATION in task and not results:
                return response(tool="work", arguments={"op": "create", "title": TITLE,
                    "instruction": "Read " + URL + " and save a sourced field observation."})
            return response("The reading Work is ready to continue.")
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions", "web-fixture",
            credential_env="PER_PULSE_WEB_FIXTURE_KEY", max_retries=0), transport=httpx.MockTransport(model))
