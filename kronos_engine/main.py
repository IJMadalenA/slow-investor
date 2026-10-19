"""Servicio de inferencia Kronos (auditoría 2026-10-19).

Stateless: NO conoce la DB ni emite órdenes. El web lee market_dailyprice y
empuja el payload; aquí solo se ejecuta el modelo. Carga perezosa: el
healthcheck no depende de Hugging Face ni de la GPU.

El repo Kronos se monta en KRONOS_REPO (bind-mount) y se inserta en sys.path
al cargar el predictor — mismo patrón que el motor NLP.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

KRONOS_REPO = os.environ.get("KRONOS_REPO", "/kronos")
MODEL_NAME = os.environ.get("KRONOS_MODEL", "NeoQuasar/Kronos-base")
TOKENIZER_NAME = os.environ.get("KRONOS_TOKENIZER", "NeoQuasar/Kronos-Tokenizer-base")
DEVICE = os.environ.get("KRONOS_DEVICE") or None  # None = autodetecta

app = FastAPI(title="kronos_engine")
_state: dict[str, Any] = {"predictor": None}
_load_lock = threading.Lock()  # una sola carga aunque lleguen requests en paralelo


def _load_predictor() -> Any:
    """Carga perezosa SINGLE-FLIGHT: un cold start (HF + GPU) puede tardar más
    que el timeout del cliente; sin lock, el siguiente request lanzaba OTRA
    carga en paralelo (VRAM x2)."""
    if _state["predictor"] is not None:
        return _state["predictor"]
    with _load_lock:
        if _state["predictor"] is None:
            if KRONOS_REPO not in sys.path:
                sys.path.insert(0, KRONOS_REPO)
            from model import Kronos, KronosPredictor, KronosTokenizer  # ty: ignore

            tokenizer = KronosTokenizer.from_pretrained(TOKENIZER_NAME)
            model = Kronos.from_pretrained(MODEL_NAME)
            _state["predictor"] = KronosPredictor(model, tokenizer, device=DEVICE, max_context=512)
    return _state["predictor"]


class Bar(BaseModel):
    timestamps: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class PredictRequest(BaseModel):
    ticker: str
    bars: list[Bar] = Field(min_length=60)
    lookback: int = 400
    pred_len: int = 20
    temperature: float = 1.0
    top_p: float = 0.9
    sample_count: int = 3


@app.get("/health")
def health() -> dict[str, Any]:
    """Liveness: el proceso vive (no depende de HF/GPU)."""
    return {"status": "ok", "model_loaded": _state["predictor"] is not None}


@app.get("/ready")
def ready() -> dict[str, Any]:
    """Readiness: modelo cargado (tras el cold start)."""
    if _state["predictor"] is None:
        raise HTTPException(status_code=503, detail="modelo aún no cargado")
    return {"status": "ready"}


@app.post("/predict")
def predict(req: PredictRequest) -> dict[str, Any]:
    try:
        predictor = _load_predictor()
    except Exception as exc:  # HF/GPU caídos: error claro, no stack crudo
        raise HTTPException(status_code=503, detail=f"modelo no disponible: {exc}") from exc
    bars = req.bars[-req.lookback :]
    df = pd.DataFrame([b.model_dump() for b in bars])
    df["timestamps"] = pd.to_datetime(df["timestamps"])
    last_day = df["timestamps"].iloc[-1]
    # calc_time_stamps usa el accessor .dt → exige Series, no DatetimeIndex.
    future = pd.Series(
        # freq="B": pasos = sesiones, alineado con evaluación/backtest
        pd.date_range(last_day + pd.Timedelta(days=1), periods=req.pred_len, freq="B")
    )
    paths: list[list[float]] = []
    try:
        for _ in range(max(1, req.sample_count)):
            pred = predictor.predict(
                df=df.set_index("timestamps")[["open", "high", "low", "close", "volume"]],
                x_timestamp=df["timestamps"],
                y_timestamp=future,
                pred_len=req.pred_len,
                T=req.temperature,
                top_p=req.top_p,
                sample_count=1,
                verbose=False,
            )
            paths.append([float(v) for v in pred["close"].tolist()])
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"predicción falló: {exc}") from exc
    return {"paths": paths, "model": MODEL_NAME, "ticker": req.ticker}
