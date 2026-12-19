"""Bloom filter (docs/03-algorithms.md A7).

A bit array of m bits and k hash functions. add(x) sets k bits; x might be in
the set only if all k bits are set. No false negatives; false-positive rate
p ≈ (1 - e^(-kn/m))^k for n inserted keys.

Sizing for n keys and a target p:  m = -n ln p / (ln 2)^2,  k = (m / n) ln 2.
The k bit positions come from double hashing (Kirsch & Mitzenmacher):
    h_i(x) = h1(x) + i * h2(x)  mod m,  i = 0..k-1
with h1, h2 the two halves of one 128-bit BLAKE2b digest, so the filter gives
the same answers in every process (Python's hash() is salted per process).

FedQ uses it for semi-join reduction: instead of shipping every join key to a
source, ship m/8 bytes; the source drops rows whose key is surely absent. False
positives only let a few extra rows through — the hash join removes them.
"""

from __future__ import annotations

import hashlib
import math


def _key_bytes(x) -> bytes:
    # equal SQL values must hash equally: 3 == 3.0, so normalise integral floats
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    return f"{type(x).__name__ if not isinstance(x, (int, float)) else 'n'}:{x}".encode()


class BloomFilter:
    def __init__(self, m_bits: int, k: int):
        if m_bits < 8 or k < 1:
            raise ValueError("a Bloom filter needs at least 8 bits and 1 hash function")
        self.m = m_bits
        self.k = k
        self.bits = bytearray((m_bits + 7) // 8)
        self.n = 0

    @classmethod
    def for_capacity(cls, n: int, fp_rate: float = 0.01) -> BloomFilter:
        n = max(n, 1)
        m = max(8, math.ceil(-n * math.log(fp_rate) / (math.log(2) ** 2)))
        k = max(1, round(m / n * math.log(2)))
        return cls(m, k)

    def _positions(self, x):
        d = hashlib.blake2b(_key_bytes(x), digest_size=16).digest()
        h1 = int.from_bytes(d[:8], "little")
        h2 = int.from_bytes(d[8:], "little") | 1  # odd, so the k positions differ
        m = self.m
        return [(h1 + i * h2) % m for i in range(self.k)]

    def add(self, x) -> None:
        for p in self._positions(x):
            self.bits[p >> 3] |= 1 << (p & 7)
        self.n += 1

    def __contains__(self, x) -> bool:
        bits = self.bits
        return all(bits[p >> 3] >> (p & 7) & 1 for p in self._positions(x))

    @property
    def size_bytes(self) -> int:
        return len(self.bits)

    def expected_fp_rate(self) -> float:
        return (1 - math.exp(-self.k * self.n / self.m)) ** self.k

    def __len__(self) -> int:
        return self.n

    def __repr__(self) -> str:
        return (f"BloomFilter({self.n} keys, {self.m} bits, k={self.k}, "
                f"~{self.expected_fp_rate() * 100:.2f}% false positives)")
