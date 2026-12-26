"""Role Evidence: what measured trials say about the role of each Service in a workflow.

A workflow is answered exactly when all its required Services are up. So a Service that was down while the
requests were answered is not required, and when requests failed, at least one of the Services that were down is
required. Taking away the first kind from the second, and the Services the saved workflow does not list, often
leaves one Service.

Input: the finished trials of one application before any change, and the request each workflow has now. Output:
per workflow, the roles the trials contradict, each with the trials behind it, and the failures that several
Services could explain. These are suggestions: a role changes only when the user accepts it.

Limitations: an answer is judged by its status, so a page that quietly leaves something out counts as answered.
Services that always fail together, because they share a worker, cannot be told apart. A Service missing from
the saved workflow is considered only when no listed one can explain a failure.
"""

from collections.abc import Mapping, Sequence

from app.engine.validation.observation import ACTIVE, compare


def _runs(trials: Sequence[dict], requests: Mapping[str, tuple]) -> dict[str, list[tuple[str, frozenset[str]]]]:
    """Workflow → ``(measured, Services down)`` per trial. Trials that sent another request are left out."""
    runs: dict[str, list[tuple[str, frozenset[str]]]] = {}
    for trial in trials:
        if trial["phase"] != "before" or trial["state"] in ACTIVE:
            continue
        comparison = compare(trial)
        if comparison["verdict"] not in ("matched", "different"):
            continue
        down = frozenset(comparison["observedDown"])
        sent = {r["workflow"]: request_key(r) for r in trial["requests"]}
        for row in comparison["workflows"]:
            if row["measured"] in ("survives", "fails") and sent[row["id"]] == requests.get(row["id"]):
                runs.setdefault(row["id"], []).append((row["measured"], down))
    return runs


def request_key(request: Mapping) -> tuple:
    return request["service"], request["port"], tuple(request["paths"])


def suggest_roles(trials: Sequence[dict], roles: Mapping[str, Mapping[str, str]], requests: Mapping[str, tuple]) -> list[dict]:
    """``roles``: workflow id → Service → role, as saved now. ``runs`` counts the trials behind a suggestion."""
    found = []
    for workflow, runs in _runs(trials, requests).items():
        if workflow not in roles:
            continue
        have = roles[workflow]
        spared = frozenset().union(*(down for outcome, down in runs if outcome == "survives"))
        failures = [down - spared for outcome, down in runs if outcome == "fails"]
        failures = [left & frozenset(have) or left for left in failures]
        needed = {next(iter(left)) for left in failures if len(left) == 1}
        required = {s for s, role in have.items() if role == "required"} - spared | needed
        changes = [{"service": s, "from": have.get(s), "to": "required", "runs": sum(1 for left in failures if left == {s})}
                   for s in sorted(needed) if have.get(s) != "required"]
        changes += [{"service": s, "from": "required", "to": "optional", "runs": sum(1 for o, down in runs if o == "survives" and s in down)}
                    for s in sorted(spared) if have.get(s) == "required"]
        open_sets = {left for left in failures if left and not left & required}
        unclear = [{"services": sorted(left), "runs": failures.count(left)} for left in open_sets if not any(other < left for other in open_sets)]
        unexplained = sum(1 for left in failures if not left)
        if changes or unclear or unexplained:
            found.append({"workflow": workflow, "changes": changes, "unclear": sorted(unclear, key=lambda u: u["services"]), "unexplained": unexplained})
    return found
