"""How long a planned run takes, and plan-time warnings about its targets.

``plan`` prints both, so the operator can tell the user when the first
result arrives before any machine exists.
"""

from __future__ import annotations

from .profiles import Target
from .runs import RunConfig

# Measured on runs with 7 to 12 clients in November 2026: from the start of
# `provision` to the first rung took 8.5 to 10 minutes (machines ready after
# about 3, the rest is installing, funding and connecting).
SETUP_MIN = 10
CONNECT_NEXT_TARGET_MIN = 3
# Closing channels has a 5 minute notice period; with many clients it took up to 30.
TEARDOWN_MIN = (10, 30)


def ladder_minutes(config: RunConfig) -> float:
    """One target's ladder: every rung runs to its deadline at most, plus the gap."""
    ladder = config.ladder
    return len(ladder.rungs) * (ladder.deadline_s + ladder.gap_s) / 60


def describe(config: RunConfig) -> list[str]:
    targets = len(config.target_names)
    per_target = ladder_minutes(config)
    measuring = targets * per_target + (targets - 1) * CONNECT_NEXT_TARGET_MIN
    low = SETUP_MIN + measuring + TEARDOWN_MIN[0]
    high = SETUP_MIN + measuring + TEARDOWN_MIN[1]
    rung_s = config.ladder.deadline_s + config.ladder.gap_s
    return [
        f"estimate: first rung about {SETUP_MIN} min after `provision` starts (create, install, fund, connect)",
        f"estimate: ladder about {per_target:.0f} min per exit ({len(config.ladder.rungs)} rungs x {rung_s:.0f} s)"
        + (f", {measuring:.0f} min for {targets} exits" if targets > 1 else ""),
        f"estimate: teardown {TEARDOWN_MIN[0]}-{TEARDOWN_MIN[1]} min; whole run about {low:.0f}-{high:.0f} min",
    ]


def name_warning(target: Target) -> str | None:
    """A warning when a target's file name says something its label and location do not.

    The file name is typed by hand and is what run logs show; a name such as
    ``frankfurt-…`` for an exit labelled ``GVPN-FRA-1`` in France gets repeated
    in every summary.
    """
    place = target.name.removesuffix(f"-{target.network}")
    described = f"{target.label} {target.location}".lower()
    words = [word for word in place.lower().split("-") if word]
    if not words or any(word in described for word in words):
        return None
    return (
        f"target file name {target.name!r} matches neither its label {target.label!r} "
        f"nor its location {target.location!r}; call the exit by its label"
    )
