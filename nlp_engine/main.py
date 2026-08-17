"""Servidor de inferencia FinBERT (F28) — scaffolding.

Mañana: carga del modelo ProsusAI/finbert en CUDA fp16, endpoint POST /score
que recibe titulares desde Django y devuelve el Sentiment_Score agregado.
Hoy: solo liveness — el build descarga PyTorch CUDA 12.8 de antemano.
"""

from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="slow-investor-nlp-engine", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
