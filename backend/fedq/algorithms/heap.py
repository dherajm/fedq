"""Array-based binary min-heap with a position map (docs/03-algorithms.md A6).

push / pop are O(log n); decrease_key is O(log n) thanks to the position map,
which records where each item currently sits in the array.
"""

from __future__ import annotations

from collections.abc import Hashable
from typing import Any


class BinaryHeap:
    def __init__(self):
        self._a: list[tuple[Any, int, Hashable]] = []  # (priority, insertion seq, item)
        self._pos: dict[Hashable, int] = {}
        self._seq = 0

    def __len__(self) -> int:
        return len(self._a)

    def __contains__(self, item: Hashable) -> bool:
        return item in self._pos

    def push(self, item: Hashable, priority) -> None:
        if item in self._pos:
            raise KeyError(f"{item!r} already in heap")
        self._a.append((priority, self._seq, item))
        self._seq += 1
        self._pos[item] = len(self._a) - 1
        self._up(len(self._a) - 1)

    def peek(self) -> tuple[Hashable, Any]:
        if not self._a:
            raise IndexError("peek from empty heap")
        p, _, item = self._a[0]
        return item, p

    def pop(self) -> tuple[Hashable, Any]:
        if not self._a:
            raise IndexError("pop from empty heap")
        top = self._a[0]
        last = self._a.pop()
        del self._pos[top[2]]
        if self._a:
            self._a[0] = last
            self._pos[last[2]] = 0
            self._down(0)
        return top[2], top[0]

    def decrease_key(self, item: Hashable, priority) -> None:
        i = self._pos[item]
        old = self._a[i]
        if priority > old[0]:
            raise ValueError("new priority is larger than the current one")
        self._a[i] = (priority, old[1], item)
        self._up(i)

    def _less(self, i: int, j: int) -> bool:
        return self._a[i][:2] < self._a[j][:2]

    def _swap(self, i: int, j: int) -> None:
        a = self._a
        a[i], a[j] = a[j], a[i]
        self._pos[a[i][2]] = i
        self._pos[a[j][2]] = j

    def _up(self, i: int) -> None:
        while i > 0:
            parent = (i - 1) // 2
            if self._less(i, parent):
                self._swap(i, parent)
                i = parent
            else:
                return

    def _down(self, i: int) -> None:
        n = len(self._a)
        while True:
            left, right, smallest = 2 * i + 1, 2 * i + 2, i
            if left < n and self._less(left, smallest):
                smallest = left
            if right < n and self._less(right, smallest):
                smallest = right
            if smallest == i:
                return
            self._swap(i, smallest)
            i = smallest
