"""Measured workflow outcomes: whether real requests to a workflow were answered while its workers were down.

Part of Predicted versus Observed. Input: a trial and the answers to the requests sent during it. Output: one
row per workflow, with the predicted, derived and measured outcome side by side.

The prediction is about the moment of failure, before Kubernetes moves any pod, so only requests sent after
the failure settled, and within ``JUDGE_SECONDS`` of it, are judged. Until Kubernetes notices a stopped worker
it still sends requests there; those failures are reported apart (``early``), not compared. When the engine did
not stop the worker itself, the moment it stopped is unknown, so failures up to ``NOTICE_SECONDS`` before it was
reported not Ready count as early too.

Limitation: a request counts as answered by its HTTP status (2xx or 3xx). An answer with less in it, because
an optional Service is down, still counts, and a workflow is only as well covered as the request chosen for it.
"""

from collections.abc import Mapping

INTERVAL_SECONDS = 2.0
"""Between requests of one workflow; the next waits for the last to finish."""
ANSWER_SECONDS = 10.0
"""No answer within this time is a failed request."""
JUDGE_SECONDS = 120.0
"""Well before Kubernetes starts replacements on other workers, five minutes after a worker is lost."""
MIN_REQUESTS = 3
NOTICE_SECONDS = 60.0
"""Kubernetes reports a lost worker as not Ready at most about this long after it stopped."""
MAX_REQUESTS = 1000
"""Requests per workflow in one trial."""

NO_ANSWER = 0
"""Recorded status of a request that ran out of time. ``None`` means it could not be sent: unknown."""


def request_key(request: Mapping) -> tuple:
    """Two trials measured the same thing only when they sent the same request."""
    return request["service"], request["port"], tuple(request["paths"])


def answered(status: int) -> bool:
    return 200 <= status < 400


def add_answer(trial: dict, workflow_id: str, sent: float, finished: float, status: int | None) -> None:
    trial["answers"].setdefault(workflow_id, []).append(
        [round(sent - trial["startedAt"], 2), round(finished - trial["startedAt"], 2), status])


def _count(answers: list[list]) -> dict:
    known = [status for _, _, status in answers if status is not None]
    return {"sent": len(known), "failed": sum(1 for s in known if not answered(s))}


def _between(answers: list[list], start: float | None, end: float | None) -> list[list]:
    """Requests sent from ``start`` on and finished by ``end``."""
    if start is None:
        return []
    return [a for a in answers if a[0] >= start and (end is None or a[1] <= end)]


def _measured(trial: dict, answers: list[list]) -> dict:
    at = lambda key: None if trial[key] is None else trial[key] - trial["startedAt"]
    settled, failed_at = at("settledAt"), at("stopAt") if trial["stopAt"] is not None else at("downAt")
    back = at("startAt") if trial["startAt"] is not None else at("returnedAt")
    unsure_from = failed_at - NOTICE_SECONDS if failed_at is not None and trial["stopAt"] is None else None
    unsure = lambda a: unsure_from is not None and unsure_from < a[1] and a[0] < failed_at and a[2] is not None and not answered(a[2])
    before = _count([a for a in answers if (failed_at is None or a[1] <= failed_at) and not unsure(a)])
    early = _count([a for a in answers if failed_at is not None and (a[0] >= failed_at or unsure(a)) and (settled is None or a[0] < settled)])
    limit = None if settled is None else settled + JUDGE_SECONDS
    judged_answers = _between(answers, settled, limit if back is None else min(back, limit) if limit else back)
    judged = _count(judged_answers)
    outcome, reason = None, None
    if before["sent"] < MIN_REQUESTS:
        reason = "too few requests before the failure"
    elif before["failed"]:
        reason = f"{before['failed']} of {before['sent']} requests failed before any worker stopped"
    elif judged["sent"] < MIN_REQUESTS:
        reason = "too few requests during the failure"
    else:
        outcome = "survives" if not judged["failed"] else "fails" if judged["failed"] == judged["sent"] else "intermittent"
    statuses: dict[str, int] = {}
    for _, _, status in judged_answers:
        if status is not None:
            statuses[str(status)] = statuses.get(str(status), 0) + 1
    return {"measured": outcome, "reason": reason, "before": before, "early": early, "judged": judged, "statuses": statuses}


def compare_workflows(trial: dict, predicted: dict[str, bool], derived: dict[str, bool] | None) -> list[dict]:
    """``predicted`` and ``derived``: workflow id → survives, for the workflows that could be assessed;
    ``derived`` is ``None`` while the observed Services cannot be compared."""
    say = lambda outcomes, key: None if outcomes is None or key not in outcomes else "survives" if outcomes[key] else "fails"
    asked = {r["workflow"] for r in trial["requests"]}
    rows = []
    for w in trial["workflows"]:
        row = {"id": w["id"], "workflow": w["name"], "predicted": say(predicted, w["id"]), "derived": say(derived, w["id"])}
        if w["id"] in asked:
            row |= _measured(trial, trial["answers"].get(w["id"], []))
            if derived is None:
                row["measured"], row["reason"] = None, "the trial cannot be compared"
        else:
            row |= {"measured": None, "reason": "no request sent", "before": None, "early": None, "judged": None, "statuses": {}}
        row["match"] = row["measured"] == row["predicted"] if row["measured"] and row["predicted"] else None
        rows.append(row)
    return rows
