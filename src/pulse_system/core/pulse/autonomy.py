"""The host's open-ended orientation for an explicitly enabled first Pulse.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""

FIRST_DEPARTURE_ORIENTATION = (
    "Self-directed time is enabled in this continuing workspace. "
    "Orient yourself to the available context, experience and tools. "
    "Choose a worthwhile concern or practice; use an existing or new focused Work when helpful. "
    "Let relevant experience inform your choice, preserve the sources and consequences of your work, "
    "and leave a clear way to continue. You may revise a concern or let it rest. "
    "The person has enabled this activity without sending a new task."
)

def permits_round_slice(event):
    """The explicit practice, retained activations and native quiet reentry can yield."""
    from pulse_system.core.types import CausalEventKind, CausalEventSource

    return (event.kind is CausalEventKind.SPONTANEOUS
            and event.source is CausalEventSource.SELF
            and event.metadata.get("context_pulse") in {"first_departure", "provider_continuation", "reentry", "intended_activity"})


ROUND_SLICE_CONTINUATION_ORIENTATION = (
    "The retained background task yielded at its local model-round boundary. "
    "Its confirmed actions remain in this context's history. "
    "Continue useful unfinished work when the next activation is admitted. "
    "Check the current status of any prepared handoffs before relying on delivery."
)

PROVIDER_CONTINUATION_ORIENTATION = (
    "The previous turn reached the autonomous request limit or pause. "
    "Its confirmed actions remain in this context's history. "
    "When requests are available, continue useful unfinished work in light of later user instructions, "
    "including revisions or cancellation. "
    "Check the current status of any prepared handoffs before relying on their delivery."
)
