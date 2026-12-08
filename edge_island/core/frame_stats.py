"""Small helpers for summarizing animation update intervals."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class FrameIntervalSummary:
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    worst_ms: float


def summarize_frame_intervals(samples_ms: Iterable[float]) -> FrameIntervalSummary | None:
    """Return nearest-rank percentiles for finite, non-negative intervals."""
    values = sorted(
        value
        for sample in samples_ms
        if math.isfinite(value := float(sample)) and value >= 0.0
    )
    if not values:
        return None

    def nearest_rank(fraction: float) -> float:
        index = max(0, math.ceil(fraction * len(values)) - 1)
        return values[index]

    return FrameIntervalSummary(
        count=len(values),
        p50_ms=nearest_rank(0.50),
        p95_ms=nearest_rank(0.95),
        p99_ms=nearest_rank(0.99),
        worst_ms=values[-1],
    )
