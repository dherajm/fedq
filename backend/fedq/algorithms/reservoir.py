"""Reservoir sampling (Vitter's Algorithm R) — docs/03-algorithms.md A8.

Keeps a uniform random sample of k items from a stream of unknown length in O(k) memory:
the first k items fill the reservoir; item i (0-based, i >= k) replaces a random slot with
probability k / (i + 1). Every item ends up in the sample with probability k / n.
ANALYZE uses it so that statistics of a 6-million-row table need ~100k rows in memory.
"""

from __future__ import annotations

import random
from typing import Generic, TypeVar

T = TypeVar("T")


class Reservoir(Generic[T]):
    def __init__(self, k: int, seed: int = 0):
        if k < 1:
            raise ValueError("reservoir size must be at least 1")
        self.k = k
        self.seen = 0
        self.items: list[T] = []
        self._rng = random.Random(seed)

    def add(self, item: T) -> None:
        if self.seen < self.k:
            self.items.append(item)
        else:
            j = self._rng.randrange(self.seen + 1)
            if j < self.k:
                self.items[j] = item
        self.seen += 1

    def extend(self, items) -> None:
        for x in items:
            self.add(x)

    @property
    def complete(self) -> bool:
        """True while every item seen is in the sample (no sampling has happened)."""
        return self.seen <= self.k

    def __len__(self) -> int:
        return len(self.items)
