"""Rank feasible placements by weighted survival at failure, then by change cost."""


def score(res: list[dict]) -> dict:
    """Count weighted survivors for single failures and all assessed sets."""
    one = [r for r in res if len(r["fail"]) == 1]
    return {"sNow": sum(r["okNow"] for r in one), "sOf": sum(r["units"] for r in one),
            "aNow": sum(r["okNow"] for r in res), "aOf": sum(r["units"] for r in res)}


def key(c: dict) -> tuple:
    """Prioritize single-worker survival."""
    return c["score"]["sNow"], c["score"]["aNow"]


def improves(c: dict, base: dict) -> bool:
    """Require a strict survival gain over today's placement."""
    return c["r"]["ok"] and key(c) > key(base)


def rank(cands: list[dict], base: dict) -> list[dict]:
    """Prefer fewer unknown checks, changes and added pods on a tie."""
    keep = [c for c in cands if improves(c, base)]
    return sorted(keep, key=lambda c: (tuple(-v for v in key(c)), c["unknown"], len(c["changes"]), c["pods"]))
