"""Which failures to check: every set of 1, then 2, … worker nodes, smallest first, while the total stays
within a budget. Below the budget every combination is checked; above it, the largest size that still
fits completely, so a size is either checked in full or not at all.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations
from math import comb


@dataclass(frozen=True)
class Plan:
    workers: int
    max_failed: int
    """Largest number of workers failed together; 0 when there is no worker."""
    total: int

    @property
    def complete(self) -> bool:
        """Every combination of every size is checked."""
        return self.max_failed == self.workers


def plan(workers: int, budget: int) -> Plan:
    size, total = 0, 0
    while size < workers and total + comb(workers, size + 1) <= budget:
        size += 1
        total += comb(workers, size)
    if size == 0 and workers:  # single failures are always checked, whatever the budget
        size, total = 1, workers
    return Plan(workers, size, total)


def failure_sets(workers: Sequence[str], p: Plan) -> Iterator[tuple[str, ...]]:
    for size in range(1, p.max_failed + 1):
        yield from combinations(workers, size)
