"""Results across trials: how often the prediction agreed with what was observed, over every finished run.

Input: the experiments of one application. Output: one row per trial, totals, and one row per case (the same
workers, before or after the same change). A wrong prediction has two kinds, kept apart: ``falseSurvives``
(it was predicted to stay up and did not) and ``falseFails``.

Limitation: repeated runs of one case are not independent evidence, so ``cases`` is reported beside ``trials``.
"""

import csv
import io
from collections.abc import Sequence

from app.engine.validation.observation import ACTIVE, compare

COMPARED = ("matched", "different")
COLUMNS = ("trial", "started_at", "phase", "change", "workers", "kind", "name", "predicted", "derived", "observed", "match",
           "requests_judged", "requests_failed", "early_requests", "early_failed", "down_seconds", "note")


def _tally(pairs: Sequence[tuple[str, str]], down: str) -> dict:
    """``(predicted, observed)`` pairs; ``down`` is the state that means failed."""
    counted = [(p == down, o == down) for p, o in pairs if o != "intermittent"]
    return {"compared": len(pairs), "agreed": sum(1 for p, o in counted if p == o),
            "falseSurvives": sum(1 for p, o in counted if o and not p), "falseFails": sum(1 for p, o in counted if p and not o),
            "intermittent": len(pairs) - len(counted), "failed": sum(1 for _, o in counted if o)}


def _add(total: dict, one: dict) -> dict:
    return {k: total.get(k, 0) + v for k, v in one.items()}


def _pairs(comparison: dict) -> tuple[list, list]:
    services = [(r["predicted"], r["observed"]) for r in comparison["services"] if r["predicted"] != "down-before"]
    workflows = [(r["predicted"], r["measured"]) for r in comparison["workflows"] if r["predicted"] and r["measured"]]
    return services, workflows


def _finished(experiments: Sequence[dict]):
    for experiment in experiments:
        change = experiment["change"]
        for trial in experiment["trials"]:
            if trial["state"] not in ACTIVE:
                yield trial, compare(trial), change["label"] if change and trial["phase"] == "after" else None


def summarise(experiments: Sequence[dict]) -> dict:
    trials, cases, left_out = [], {}, 0
    totals = {"services": _tally([], "down"), "workflows": _tally([], "fails")}
    for trial, comparison, change in _finished(experiments):
        if comparison["verdict"] not in COMPARED:
            left_out += 1
            continue
        services, workflows = _pairs(comparison)
        row = {"id": trial["id"], "startedAt": trial["startedAt"], "phase": trial["phase"], "change": change, "workers": trial["workers"],
               "services": _tally(services, "down"), "workflows": _tally(workflows, "fails")}
        trials.append(row)
        case = cases.setdefault((tuple(trial["workers"]), trial["phase"], change), {
            "workers": trial["workers"], "phase": trial["phase"], "change": change, "runs": 0, "services": {}, "workflows": {}})
        case["runs"] += 1
        for kind in ("services", "workflows"):
            case[kind] = _add(case[kind], row[kind])
            totals[kind] = _add(totals[kind], row[kind])
    return {"trials": trials, "cases": list(cases.values()), "totals": totals, "notComparable": left_out}


def to_csv(experiments: Sequence[dict]) -> str:
    """One line per Service and per workflow of every finished trial, those that could not be compared included."""
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, restval="", lineterminator="\n")
    writer.writeheader()
    for trial, comparison, change in _finished(experiments):
        common = {"trial": trial["id"], "started_at": round(trial["startedAt"]), "phase": trial["phase"], "change": change or "",
                  "workers": " ".join(trial["workers"]), "note": comparison["reason"] or ("" if comparison["verdict"] in COMPARED else comparison["verdict"])}
        for r in comparison["services"]:
            writer.writerow({**common, "kind": "service", "name": r["service"], "predicted": r["predicted"], "observed": r["observed"],
                             "match": r["match"], "down_seconds": r["downSeconds"]})
        for r in comparison["workflows"]:
            judged, early = r["judged"] or {}, r["early"] or {}
            writer.writerow({**common, "kind": "workflow", "name": _safe(r["workflow"]), "predicted": r["predicted"], "derived": r["derived"],
                             "observed": r["measured"], "match": r["match"], "requests_judged": judged.get("sent"), "requests_failed": judged.get("failed"),
                             "early_requests": early.get("sent"), "early_failed": early.get("failed"), "note": r["reason"] or common["note"]})
    return out.getvalue()


def _safe(name: str) -> str:
    """A name a person typed must not run as a formula in a spreadsheet."""
    return "'" + name if name[:1] in ("=", "+", "-", "@") else name
