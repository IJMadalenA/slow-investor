"""Unidad del adaptador n8n (F34.7): parseo puro, sin DB ni FS real (tmp_path)."""

from __future__ import annotations

import json
from pathlib import Path

from apps.core.adapters import n8n_adapter


def _write_workflow(path: Path, nodes: list[dict]) -> Path:
    path.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    return path


def test_load_committee_prompts_translates_placeholders(tmp_path) -> None:
    node = {
        "name": "Quant Analyst",
        "parameters": {
            "options": {"systemMessage": "sys quant"},
            "text": "=Evalúa {{ $('Validate Ticker').item.json.ticker }}",
        },
    }
    prompts = n8n_adapter.load_committee_prompts(_write_workflow(tmp_path / "wf.json", [node]))
    assert prompts["quant"] == {"system": "sys quant", "text": "Evalúa {ticker}"}


def test_load_committee_prompts_skips_unknown_nodes_and_blank_fields(tmp_path) -> None:
    nodes = [
        {"name": "Validate Ticker", "parameters": {"options": {"systemMessage": "x"}}},
        {"name": "CIO Verdict", "parameters": {}},
        {
            "name": "Devil's Advocate",
            "parameters": {"text": 'd={{ $("Devil\'s Advocate").item.json.output }}'},
        },
    ]
    prompts = n8n_adapter.load_committee_prompts(_write_workflow(tmp_path / "wf.json", nodes))
    assert set(prompts) == {"devil"}  # nodo desconocido fuera; CIO sin contenido, omitido
    assert prompts["devil"] == {"system": "", "text": "d={devil}"}


def test_load_committee_prompts_missing_or_corrupt_file_returns_empty(tmp_path) -> None:
    assert n8n_adapter.load_committee_prompts(tmp_path / "nope.json") == {}
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert n8n_adapter.load_committee_prompts(corrupt) == {}
