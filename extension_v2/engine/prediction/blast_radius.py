"""Blast Radius: the share of assessed workflows a failure breaks, from 0 to 100.

``None`` when no workflow could be assessed: an unknown impact is not 0%.
"""

from collections.abc import Sequence

from extension_v2.engine.prediction.workflow_survival import WorkflowOutcome


def calculate_blast_radius(workflows: Sequence[WorkflowOutcome]) -> float | None:
    if not workflows:
        return None
    return round(100.0 * sum(not w.survives for w in workflows) / len(workflows), 2)
