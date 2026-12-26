"""Change Check: whether every workflow still answers right after a change, with every worker up.

Input: the answers of a few requests per workflow sent before the change and after its rollout. Output: one row
per workflow and the names of those the change broke.

Limitation: it shows that the change broke a workflow, not which part of the change did. A second copy that
does not share its data fails only some requests, so a few requests can miss it.
"""

from collections.abc import Mapping, Sequence

from app.engine.validation.measurement import answered

ROUNDS_BEFORE = 3
ROUNDS_AFTER = 8
MIN_FAILED = 2
"""One failed request can be the rollout itself."""


def check_change(requests: Sequence[dict], before: Mapping[str, Sequence[int | None]], after: Mapping[str, Sequence[int | None]]) -> dict:
    """Workflow id → statuses; ``None`` is a request that could not be sent. A workflow that already failed
    before, or was not asked often enough, is not judged."""
    rows = []
    for r in requests:
        then, now = ([s for s in side.get(r["workflow"], ()) if s is not None] for side in (before, after))
        failed = sum(1 for s in now if not answered(s))
        judged = len(now) >= MIN_FAILED and len(then) > 0 and all(answered(s) for s in then)
        rows.append({"id": r["workflow"], "workflow": r["name"], "sent": len(now), "failed": failed,
                     "broken": failed >= MIN_FAILED if judged else None})
    return {"workflows": rows, "broken": [r["workflow"] for r in rows if r["broken"]]}


def suspects(copies: Sequence[str], broken: Sequence[Mapping[str, str]]) -> list[str]:
    """The Services given a second copy that a broken workflow uses. ``broken``: Service → role per workflow."""
    used = {service for roles in broken for service in roles}
    return [s for s in copies if s in used] or list(copies)
