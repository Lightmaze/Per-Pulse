"""Activity selection is the agent's weighted policy, not a fixed task script."""
import random

import pytest

from intentide.domain import initial_state, sample_activity, validate_policy


def option(identity="read", weight=1.0, minimum=2, maximum=4):
    return {"id": identity, "title": "Read", "instruction": "Read available material",
            "weight": weight, "min_steps": minimum, "max_steps": maximum}


@pytest.mark.parametrize("options", [
    [], [option()] * 2, [option(str(i)) for i in range(65)],
    [option(weight=-1)], [option(weight=float("nan"))], [option(weight=float("inf"))],
    [option(weight=0)], [option(weight=10**1000)], [option(minimum=0)], [option(maximum=10_001)],
    [option(minimum=5, maximum=4)], [option(minimum=True)], [option(maximum=2.5)],
    [{**option(), "id": " "}], [{**option(), "instruction": None}],
])
def test_invalid_policy_is_rejected(options):
    with pytest.raises(ValueError):
        validate_policy(options)


def test_policy_validation_returns_independent_values():
    original = [option()]
    result = validate_policy(original)
    result[0]["title"] = "Different"
    assert original[0]["title"] == "Read"


def test_seeded_selection_tracks_weights_and_step_bounds():
    policy = {"version": 7, "options": [option("never", 0), option("read", 1), option("write", 3)]}
    rng = random.Random(117)
    counts = {"read": 0, "write": 0}
    step_counts = {2: 0, 3: 0, 4: 0}
    for _ in range(10_000):
        activity = sample_activity(policy, rng)
        assert activity["policy_version"] == 7
        counts[activity["id"]] += 1
        step_counts[activity["remaining_steps"]] += 1
    assert 2300 < counts["read"] < 2700
    assert all(count > 3000 for count in step_counts.values())
    assert sample_activity(policy, random.Random(3)) == sample_activity(policy, random.Random(3))


def test_large_finite_weights_preserve_relative_sampling():
    policy = {"version": 1, "options": [option("a", 1e308), option("b", 1e308)]}
    rng = random.Random(6)
    chosen = {sample_activity(policy, rng)["id"] for _ in range(20)}
    assert chosen == {"a", "b"}


def test_initial_subject_is_paused_with_open_ended_policy():
    state = initial_state()
    assert state["mode"] == "paused"
    assert state["activity"] is None
    assert state["policy"]["version"] == 1
    assert len(validate_policy(state["policy"]["options"])) == 1
    state["policy"]["options"].clear()
    assert initial_state()["policy"]["options"]
