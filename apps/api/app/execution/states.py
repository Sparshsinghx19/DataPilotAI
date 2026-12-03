"""Execution state machine (docs/execution.md §States).

    queued ──► preparing ──► running ──► succeeded | succeeded_with_warnings | failed | timed_out
       │            │            │
       │            └─► queued (transient infrastructure error, attempts remain; or recovery)
       ▼            ▼            ▼
    cancelled   cancelling ─► cancelled (or the terminal outcome that won the race, never
                                          a published success)

Terminal states are final: a late or duplicate worker message can never overwrite them
(``transition`` refuses, and the worker writes with a status guard in the same statement).
"""

from __future__ import annotations

TERMINAL = frozenset({"succeeded", "succeeded_with_warnings", "failed", "cancelled", "timed_out"})
ACTIVE = frozenset({"queued", "preparing", "running", "cancelling"})
CLAIMED = frozenset({"preparing", "running", "cancelling"})

TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"preparing", "cancelled", "failed"}),
    "preparing": frozenset({"running", "queued", "cancelling", "failed"}),
    "running": frozenset(
        {"succeeded", "succeeded_with_warnings", "failed", "timed_out", "cancelling", "queued"}
    ),
    "cancelling": frozenset({"cancelled", "failed", "timed_out"}),
}


class InvalidTransition(ValueError):
    pass


def can_transition(current: str, new: str) -> bool:
    return new in TRANSITIONS.get(current, frozenset())


def transition(current: str, new: str) -> str:
    if not can_transition(current, new):
        raise InvalidTransition(f"{current} -> {new}")
    return new
