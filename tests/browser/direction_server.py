"""Explicit local HTTP double for the direction browser journey only."""
import argparse
import json
import os
from pathlib import Path

import httpx
import uvicorn

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter


def factory(scope):
    def answer(request):
        rows = json.loads(request.content)["messages"]
        notes = [json.loads(r["content"].split("PAGE_DIRECTION_JSON\n", 1)[1]) for r in rows
                 if r["role"] == "system" and "PAGE_DIRECTION_JSON\n" in r["content"]]
        assert len(notes) <= 1
        if not scope.context_id:
            text = ("I’ll keep the station out of the opening. The words and sound can start with the same three steps."
                    if "Leave the train" in rows[-1]["content"] else "I’d start with a short walk. Let’s try the words and the sound separately.")
        elif not notes:
            text = "First sketch. A train pulls into the station under the morning light."
        elif "ice" in notes[0]["text"].lower():
            text = ("A hairline crack runs across the ice. Three steps later, the lake answers."
                    if "Write" in rows[0]["content"] else "Three soft footsteps, then a low crack beneath the ice.")
        else:
            text = "A whistle cuts through the snow."
        events = [{"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content="".join("data: " + json.dumps(e) + "\n\n" for e in events)
                              + "data: [DONE]\n\n")
    return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
        "direction-fixture", credential_env="PER_PULSE_DIRECTION_TEST"), transport=httpx.MockTransport(answer))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--data-dir", required=True)
    args = p.parse_args()
    os.environ["PER_PULSE_DIRECTION_TEST"] = "synthetic"
    uvicorn.run(create_app(Path(args.data_dir), model_factory=factory, pulse=PulseSettings(enabled=False)),
                host="127.0.0.1", port=args.port, log_level="warning")
