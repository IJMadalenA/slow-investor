"""Estadística del diagnóstico alpha: IC, deciles y agregados por grupo."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from apps.supply_chain.services.alpha import summarize


def _rank(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return None
    return cov / (vx**0.5 * vy**0.5)


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Correlación de rangos; None si hay menos de 3 pares o varianza cero."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    return _pearson(_rank(xs), _rank(ys))


def decile_spread(rows: list[dict[str, Any]], factor: str, target: str) -> float | None:
    """Media del decil superior menos media del decil inferior."""
    values = [row for row in rows if row.get(factor) is not None and row.get(target) is not None]
    if len(values) < 20:
        return None
    values.sort(key=lambda row: row[factor])
    size = max(1, len(values) // 10)
    low = sum(row[target] for row in values[:size]) / size
    high = sum(row[target] for row in values[-size:]) / size
    return high - low


def group_stats(
    rows: list[dict[str, Any]],
    key: str | Callable[[dict[str, Any]], str],
    target: str = "alpha_spy",
) -> list[dict[str, Any]]:
    """n, media, mediana, IC y hit-rate por grupo."""
    groups: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        value = row.get(target)
        if value is None:
            continue
        label = str(row.get(key) or "unknown") if isinstance(key, str) else key(row)
        groups[label].append(float(value))
    out = []
    for label, values in sorted(groups.items()):
        stats = summarize(values)
        out.append(
            {
                "group": label,
                **stats,
                "hit_rate": round(sum(1 for v in values if v > 0) / len(values) * 100, 1),
            }
        )
    return out
