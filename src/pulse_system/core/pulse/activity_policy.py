"""Weighted local activity choices for the native Context Body.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The weighted choice follows Intentide's scaled-weight sampler. An activity
step here is an admitted native activation, not a separate provider loop.
"""
from __future__ import annotations

import math
import random
from datetime import timedelta


LIMITS = {"work": ("min_steps", "max_steps", 256),
          "rest": ("min_seconds", "max_seconds", 86400)}


def validate_options(options):
    if not isinstance(options, list) or not 1 <= len(options) <= 16:
        raise ValueError("activity plan requires 1..16 choices")
    seen = set()
    rated_experiences = set()
    for option in options:
        if not isinstance(option, dict) or option.get("kind") not in LIMITS:
            raise ValueError("activity kind must be work or rest")
        kind = option["kind"]
        low, high, cap = LIMITS[kind]
        expected = {"id", "kind", "weight", low, high}
        if kind == "work":
            expected.add("instruction")
        if kind == "work" and "rated_experience_id" in option:
            expected.add("rated_experience_id")
            reference = option["rated_experience_id"]
            if (not isinstance(reference, str) or not reference.strip()
                    or len(reference) > 128 or reference in rated_experiences):
                raise ValueError("rated experience IDs must be nonempty and unique within a plan")
            rated_experiences.add(reference)
        if set(option) != expected:
            raise ValueError("activity choice has unexpected or missing fields")
        name = option["id"]
        if not isinstance(name, str) or not name.strip() or len(name) > 128 or name in seen:
            raise ValueError("activity ids must be unique nonempty text of at most 128 characters")
        seen.add(name)
        weight = option["weight"]
        try:
            valid = type(weight) in (int, float) and math.isfinite(weight) and weight >= 0
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("activity weights must be finite nonnegative numbers")
        if (type(option[low]) is not int or type(option[high]) is not int
                or not 1 <= option[low] <= option[high] <= cap):
            raise ValueError(f"activity bounds must be integers in 1..{cap}")
        if kind == "work":
            instruction = option["instruction"]
            if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 4096:
                raise ValueError("activity instruction must contain 1..4096 characters")
    if not any(o["weight"] > 0 for o in options):
        raise ValueError("activity plan needs a positive weight")


def sample(options, now, user_seq, rng=None):
    """Draw once; caller persists the result before admitting any action."""
    rng = rng or random
    maximum = max(o["weight"] for o in options)
    option = rng.choices(options, weights=[o["weight"] / maximum for o in options], k=1)[0]
    selected = {"id": option["id"], "kind": option["kind"]}
    if option["kind"] == "rest":
        seconds = rng.randint(option["min_seconds"], option["max_seconds"])
        selected.update(wake_at=(now + timedelta(seconds=seconds)).isoformat(), user_seq=user_seq)
    else:
        selected.update(remaining_steps=rng.randint(option["min_steps"], option["max_steps"]),
                        activation_id=None)
    return selected
