"""Adaptador n8n → dominio (F34.7, purga F2).

ÚNICO módulo autorizado a conocer el esquema del export de n8n: claves
``parameters.options.systemMessage``, textos con prefijo ``=`` y placeholders
de expresión ``{{ $('Nodo').item.json.X }}``. Módulo puramente funcional:
solo I/O de lectura JSON y traducción a tokens canónicos del dominio. No
importa Django ni lógica de negocio.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TypedDict

logger = logging.getLogger(__name__)

WORKFLOW_PATH = (
    Path(__file__).resolve().parents[3] / "n8n_workflows" / "02_investment_committee.json"
)

# Nombre de nodo n8n → rol de dominio.
NODE_ROLES: dict[str, str] = {
    "Quant Analyst": "quant",
    "Supply Auditor": "supply",
    "Geopolitical Analyst": "geo",
    "Devil's Advocate": "devil",
    "CIO Verdict": "cio",
}

# Placeholder de expresión n8n → token canónico del dominio.
_PLACEHOLDER_TOKENS: dict[str, str] = {
    "{{ $('Validate Ticker').item.json.ticker }}": "{ticker}",
    "{{ $('Quant Analyst').item.json.output }}": "{quant}",
    "{{ $('Supply Auditor').item.json.output }}": "{supply}",
    "{{ $('Geopolitical Analyst').item.json.output }}": "{geo}",
    '{{ $("Devil\'s Advocate").item.json.output }}': "{devil}",
    "{{ $('Devil\\'s Advocate').item.json.output }}": "{devil}",
}


class RolePrompts(TypedDict):
    system: str
    text: str


def _to_tokens(text: str) -> str:
    for placeholder, token in _PLACEHOLDER_TOKENS.items():
        text = text.replace(placeholder, token)
    return text


def load_committee_prompts(path: Path = WORKFLOW_PATH) -> dict[str, RolePrompts]:
    """Lee el export n8n y devuelve {rol: {"system", "text"}} con tokens limpios.

    Solo incluye nodos conocidos; un rol se omite si no aporta system ni
    text. Archivo ausente o corrupto → {} (nunca lanza por contenido).
    """
    if not path.exists():
        logger.warning("workflow n8n no encontrado: %s", path)
        return {}
    try:
        workflow = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("no se pudo leer el workflow n8n")
        return {}
    prompts: dict[str, RolePrompts] = {}
    for node in workflow.get("nodes", []):
        role = NODE_ROLES.get(node.get("name"))
        if role is None:
            continue
        params = node.get("parameters", {})
        system = str(params.get("options", {}).get("systemMessage") or "")
        text = _to_tokens(str(params.get("text") or "").lstrip("="))
        if not system and not text:
            continue
        prompts[role] = RolePrompts(system=system, text=text)
    return prompts
