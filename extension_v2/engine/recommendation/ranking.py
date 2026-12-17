"""Scoring and Ranking. A candidate's score is the criticality-weighted count of workflows that keep
working, summed over failure sets: with one worker down and over every set, at once (stage 4's rule) and
after rescheduling. Ranked by those four in that order; on a tie, the most memory headroom with one worker
down (under the headroom line counts as equal), then fewer unknown checks, fewer changes and fewer pods.
A candidate is ranked only if it improves on today.
"""

HEADROOM = 0.85
"""A survivor above this memory share when one worker fails counts as tight."""


def score(res: list[dict]) -> dict:
    one = [r for r in res if len(r["fail"]) == 1]
    total = lambda rs, k: sum(r[k] for r in rs)  # noqa: E731
    return {"sNow": total(one, "okNow"), "sAfter": total(one, "okAfter"), "sOf": total(one, "units"),
            "aNow": total(res, "okNow"), "aAfter": total(res, "okAfter"), "aOf": total(res, "units"), "unk": total(res, "unkAfter")}


def key(c: dict) -> tuple:
    s = c["score"]
    return (s["sNow"], s["sAfter"], s["aNow"], s["aAfter"])


def peak_one(c: dict) -> float:
    return max((r["peakMem"] for r in c["res"] if len(r["fail"]) == 1), default=0.0)


def improves(c: dict, base: dict) -> bool:
    return c["r"]["ok"] and (c["score"]["aNow"] > base["score"]["aNow"] or c["score"]["aAfter"] > base["score"]["aAfter"])


def rank(cands: list[dict], base: dict) -> list[dict]:
    hot = lambda c: round(100 * max(peak_one(c), HEADROOM))  # noqa: E731
    keep = [c for c in cands if improves(c, base)]
    return sorted(keep, key=lambda c: (tuple(-v for v in key(c)), hot(c), c["unknown"], len(c["changes"]), c["pods"]))
