"""Small persistent values for Intentide's continuous life.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import math
import random
from typing import Any


MODES = frozenset({"awake", "sleeping", "paused", "stopped"})
ACTION_STATUSES = frozenset({
    "prepared", "running", "succeeded", "failed", "cancelled", "outcome_unknown",
})
TERMINAL_ACTION_STATUSES = ACTION_STATUSES - {"prepared", "running"}
MAX_HUMAN_DIRECTION_CHARS = 16_000


class ActionOutcomeUnknown(RuntimeError):
    """An action may have run, but its complete result is not established."""

    def __init__(self, message: str, *, result: dict | None = None):
        super().__init__(message)
        self.result = result


class ActionCancelledBeforeStart(RuntimeError):
    """The executor confirms cancellation before submitting any side effect."""


def validate_policy(options: Any) -> list[dict[str, Any]]:
    """Return independent, normalized activity choices or reject bad input."""
    if not isinstance(options, list) or not 1 <= len(options) <= 64:
        raise ValueError("policy must contain between 1 and 64 options")
    validated: list[dict[str, Any]] = []
    identities: set[str] = set()
    for option in options:
        if not isinstance(option, dict):
            raise ValueError("each policy option must be an object")
        value: dict[str, Any] = {}
        for key in ("id", "title", "instruction"):
            text = option.get(key)
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"policy option {key} must be nonempty text")
            value[key] = text
        if value["id"] in identities:
            raise ValueError("policy option ids must be unique")
        identities.add(value["id"])
        weight = option.get("weight")
        try:
            valid_weight = (not isinstance(weight, bool) and isinstance(weight, (int, float))
                            and math.isfinite(weight) and weight >= 0)
        except OverflowError:
            valid_weight = False
        if not valid_weight:
            raise ValueError("policy weights must be finite nonnegative numbers")
        value["weight"] = float(weight)
        for key in ("min_steps", "max_steps"):
            steps = option.get(key)
            if type(steps) is not int or not 1 <= steps <= 10_000:
                raise ValueError(f"{key} must be an integer between 1 and 10000")
            value[key] = steps
        if value["min_steps"] > value["max_steps"]:
            raise ValueError("min_steps must not exceed max_steps")
        validated.append(value)
    if not any(option["weight"] > 0 for option in validated):
        raise ValueError("policy weights must have a positive sum")
    return validated


def sample_activity(policy: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    """Sample the agent's policy, including its intended number of steps.

    Scaling weights preserves their proportions and permits large finite values
    without overflowing the cumulative weight used by ``random.choices``.
    """
    version = policy.get("version")
    if type(version) is not int or version < 1:
        raise ValueError("policy version must be a positive integer")
    options = validate_policy(policy.get("options"))
    maximum = max(option["weight"] for option in options)
    option = rng.choices(options, weights=[item["weight"] / maximum for item in options], k=1)[0]
    return {
        "id": option["id"],
        "title": option["title"],
        "instruction": option["instruction"],
        "remaining_steps": rng.randint(option["min_steps"], option["max_steps"]),
        "policy_version": version,
    }


def initial_state() -> dict[str, Any]:
    """A paused subject with one genuine, open-ended starting activity."""
    return {
        "revision": 0,
        "generation": 0,
        "mode": "paused",
        "policy": {
            "version": 1,
            "options": [{
                "id": "explore",
                "title": "Explore available materials",
                "instruction": (
                    "Explore the materials and capabilities available in this workspace. "
                    "Form your own questions, pursue useful work, and revise your activity "
                    "policy as you learn."
                ),
                "weight": 1.0,
                "min_steps": 1,
                "max_steps": 3,
            }],
        },
        "activity": None,
        "human_direction": {"text": "", "version": 0},
        "intentions": [],
        "wake_at": None,
        "sleep_reason": None,
        "seen_event_seq": 0,
        "cycles": 0,
        "last_error": None,
    }
