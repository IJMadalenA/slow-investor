"""Tests de los algoritmos heurísticos del Radar Semántico (F28)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from apps.nlp.services import sentiment as svc


def test_decay_weight_halflife_48h() -> None:
    now = datetime.now(UTC)
    assert svc.decay_weight(now) == pytest.approx(1.0, abs=1e-9)
    two_days_ago = now - timedelta(days=2)
    assert svc.decay_weight(two_days_ago) == pytest.approx(0.5, abs=0.01)
    week_ago = now - timedelta(days=7)
    assert svc.decay_weight(week_ago) == pytest.approx(0.0884, abs=0.01)


def test_decay_weight_naive_datetime_is_utc() -> None:
    now = datetime.now()
    assert svc.decay_weight(now) == pytest.approx(1.0, abs=1e-9)


def test_volume_multiplier_cluster_vs_isolated() -> None:
    anchor = datetime.now(UTC)
    dense = [anchor + timedelta(minutes=i) for i in range(3)]
    assert svc.volume_multiplier(0, dense) == pytest.approx(1.0 + __import__("math").log1p(2))
    isolated = [anchor, anchor + timedelta(days=5), anchor + timedelta(days=9)]
    assert svc.volume_multiplier(0, isolated) == pytest.approx(1.0)


def test_compute_sentiment_mean_without_dates(monkeypatch) -> None:
    monkeypatch.setattr(svc, "_engine_scores", lambda headlines: [0.6, -0.2, 0.2])
    assert svc.compute_sentiment(["a", "b", "c"]) == pytest.approx(0.2)


def test_compute_sentiment_weighted_by_decay(monkeypatch) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(svc, "_engine_scores", lambda headlines: [1.0, -1.0])
    # Titular fresco bullish pesa exponencialmente más que el viejo bearish.
    published = [now, now - timedelta(days=7)]
    score = svc.compute_sentiment(["fresca", "vieja"], published_at=published)
    fresh_weight = svc.decay_weight(published[0])
    old_weight = svc.decay_weight(published[1])
    expected = (fresh_weight - old_weight) / (fresh_weight + old_weight)
    assert score == pytest.approx(expected)
    assert score > 0.5


def test_compute_sentiment_rejects_score_mismatch() -> None:
    import httpx
    import respx
    from django.test import override_settings

    with (
        override_settings(NLP_ENGINE_URL="http://nlp.test"),
        respx.mock(base_url="http://nlp.test") as router,
    ):
        router.post("/score").mock(return_value=httpx.Response(200, json={"scores": [0.5]}))
        with pytest.raises(ValueError, match="1 scores"):
            svc.compute_sentiment(["a", "b"])
