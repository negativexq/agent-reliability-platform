"""Deployment state machine (§28). Pure: no I/O.

    CREATED -> EVALUATING -> BLOCKED | REVIEW_REQUIRED | APPROVED
    APPROVED -> DEPLOYING -> DEPLOYED | FAILED
    DEPLOYED -> HEALTHY | UNHEALTHY
    HEALTHY <-> UNHEALTHY
    HEALTHY | UNHEALTHY | DEPLOYED -> ROLLING_BACK -> ROLLED_BACK
    HEALTHY | UNHEALTHY | DEPLOYED -> SUPERSEDED   (a newer deployment replaced it)

FAILED (the adapter could not deploy; the previous deployment keeps serving) and SUPERSEDED
extend the lifecycle in the specification. A rollback that cannot complete returns the
deployment from ROLLING_BACK to the state it had before (HEALTHY or UNHEALTHY or DEPLOYED).
"""

DEPLOYMENT_STATES = (
    "CREATED",
    "EVALUATING",
    "BLOCKED",
    "REVIEW_REQUIRED",
    "APPROVED",
    "DEPLOYING",
    "DEPLOYED",
    "FAILED",
    "HEALTHY",
    "UNHEALTHY",
    "ROLLING_BACK",
    "ROLLED_BACK",
    "SUPERSEDED",
)

TRANSITIONS: dict[str, frozenset[str]] = {
    "CREATED": frozenset({"EVALUATING"}),
    "EVALUATING": frozenset({"BLOCKED", "REVIEW_REQUIRED", "APPROVED"}),
    "APPROVED": frozenset({"DEPLOYING", "FAILED"}),
    "DEPLOYING": frozenset({"DEPLOYED", "FAILED"}),
    "DEPLOYED": frozenset({"HEALTHY", "UNHEALTHY", "ROLLING_BACK", "SUPERSEDED"}),
    "HEALTHY": frozenset({"UNHEALTHY", "ROLLING_BACK", "SUPERSEDED"}),
    "UNHEALTHY": frozenset({"HEALTHY", "ROLLING_BACK", "SUPERSEDED"}),
    "ROLLING_BACK": frozenset({"ROLLED_BACK", "HEALTHY", "UNHEALTHY", "DEPLOYED"}),
    "BLOCKED": frozenset(),
    "REVIEW_REQUIRED": frozenset(),
    "FAILED": frozenset(),
    "ROLLED_BACK": frozenset(),
    "SUPERSEDED": frozenset(),
}

TERMINAL = frozenset(s for s, nxt in TRANSITIONS.items() if not nxt)
# A deployment in one of these states holds the environment: no second request may start.
IN_PROGRESS = ("CREATED", "EVALUATING", "APPROVED", "DEPLOYING")
# States in which a deployment is the one serving its environment.
SERVING = ("DEPLOYED", "HEALTHY", "UNHEALTHY", "ROLLING_BACK")


class InvalidTransition(ValueError):
    pass


def check_transition(current: str, new: str) -> None:
    if new not in TRANSITIONS.get(current, frozenset()):
        raise InvalidTransition(f"deployment cannot move from {current} to {new}")


assert set(TRANSITIONS) == set(DEPLOYMENT_STATES)
assert all(n in DEPLOYMENT_STATES for nxt in TRANSITIONS.values() for n in nxt)
