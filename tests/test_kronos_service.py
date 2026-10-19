"""Contrato del servicio kronos_engine (FastAPI, sin torch real).

El predictor se inyecta como fake: el test valida el contrato HTTP, no el
modelo. La carga del modelo real (HF/GPU) es responsabilidad del contenedor.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from kronos_engine import main as svc


class FakePredictor:
    def predict(self, *, df, x_timestamp, y_timestamp, pred_len, **kw):
        import pandas as pd

        last = float(df["close"].iloc[-1])
        return pd.DataFrame(
            {"close": [last * (1 + 0.001 * (i + 1)) for i in range(pred_len)]},
            index=y_timestamp,
        )


def _bars(n: int = 80) -> list[dict]:
    return [
        {
            "timestamps": f"2026-07-{(i % 28) + 1:02d}",
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0 + i * 0.1,
            "volume": 1000.0,
        }
        for i in range(n)
    ]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(svc, "_load_predictor", lambda: FakePredictor())
    svc._state["predictor"] = None
    return TestClient(svc.app)


def test_health_reports_model_state(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_predict_returns_paths_of_requested_size(client) -> None:
    response = client.post(
        "/predict",
        json={
            "ticker": "TEST",
            "bars": _bars(),
            "lookback": 60,
            "pred_len": 10,
            "temperature": 1.0,
            "top_p": 0.9,
            "sample_count": 3,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "TEST"
    assert len(body["paths"]) == 3
    assert all(len(path) == 10 for path in body["paths"])


def test_predict_rejects_short_history(client) -> None:
    response = client.post(
        "/predict",
        json={
            "ticker": "TEST",
            "bars": _bars(10),
            "lookback": 60,
            "pred_len": 10,
            "temperature": 1.0,
            "top_p": 0.9,
            "sample_count": 1,
        },
    )
    assert response.status_code == 422  # min_length=60 en el contrato


def test_predict_degrades_when_model_unavailable(client, monkeypatch) -> None:
    def boom():
        raise RuntimeError("HF caído")

    monkeypatch.setattr(svc, "_load_predictor", boom)
    response = client.post(
        "/predict",
        json={
            "ticker": "TEST",
            "bars": _bars(),
            "lookback": 60,
            "pred_len": 10,
            "temperature": 1.0,
            "top_p": 0.9,
            "sample_count": 1,
        },
    )
    assert response.status_code == 503
