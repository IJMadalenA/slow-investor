"""Servidor de inferencia FinBERT (F28) — motor GPU.

Carga lazy de ProsusAI/finbert en fp16 sobre CUDA (RTX 5070 Ti, 16 GB).
POST /score: titulares -> polaridad lineal [-1, 1] por titular
(prob_pos - prob_neg). Los pesos se cachean en HF_HOME=/models (volumen).
"""

from __future__ import annotations

import logging
import os
from typing import Any

import torch
from fastapi import FastAPI
from pydantic import BaseModel, Field

logger = logging.getLogger("nlp_engine")
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="slow-investor-nlp-engine", version="0.2.0")

MODEL_NAME = "ProsusAI/finbert"
MAX_TOKENS = 512

_model: Any = None
_tokenizer: Any = None


def _load() -> tuple[Any, Any]:
    """Carga lazy singleton: tokenizer + modelo fp16 en CUDA (fallback CPU)."""
    global _model, _tokenizer
    if _model is not None:
        return _tokenizer, _model
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    logger.info("cargando %s (HF_HOME=%s)...", MODEL_NAME, os.environ.get("HF_HOME", "-"))
    _tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    _model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda":
        _model = _model.half().to(device)
    else:
        logger.warning("CUDA no disponible, inferencia en CPU")
        _model = _model.to(device)
    _model.eval()
    logger.info("%s cargado en %s", MODEL_NAME, device)
    return _tokenizer, _model


class ScoreIn(BaseModel):
    headlines: list[str] = Field(min_length=1, max_length=100)


class ScoreOut(BaseModel):
    scores: list[float]


def _headline_score(text: str) -> float:
    tokenizer, model = _load()
    encoded = tokenizer(
        text,
        return_tensors="pt",
        truncation=True,
        padding=True,
        max_length=MAX_TOKENS,
    )
    if torch.cuda.is_available():
        encoded = {k: v.to("cuda") for k, v in encoded.items()}
    with torch.inference_mode():
        logits = model(**encoded).logits
    probs = torch.softmax(logits, dim=-1)[0]
    prob_pos = float(probs[0])
    prob_neg = float(probs[2])
    return prob_pos - prob_neg


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/score", response_model=ScoreOut)
def score(payload: ScoreIn) -> ScoreOut:
    """Polaridad lineal por titular: prob_pos - prob_neg en [-1, 1]."""
    scores = [_headline_score(h.strip()) for h in payload.headlines if h.strip()]
    return ScoreOut(scores=scores)
