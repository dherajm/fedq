"""Integration tests always use the small uniform dataset, whichever dataset is active."""

from __future__ import annotations

from pathlib import Path

from fedq.datasets import locations

TEST_DATASET = "sf0.01"
TEST_ORACLE: Path = locations(TEST_DATASET)["oracle"]
