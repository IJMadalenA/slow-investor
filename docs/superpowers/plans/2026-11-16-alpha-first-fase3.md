# Alpha First — Fase 3: LLM con señal y coste medible

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Medir si el Tribunal aporta alpha, versionar prompts, capturar confianza/coste/grounding y ejecutar un A/B v2 vs v3 sin tocar órdenes.

**Architecture:** Se conserva el contrato actual del Tribunal. `load_prompts(version)` selecciona prompts v2 (n8n/fallback) o v3 (rúbrica con citas y confianza). La confianza y el coste viajan por metadatos opcionales para no romper llamadas existentes. Un colector de uso en `complete_json` captura tokens; un comando de experimento compara versiones y ablaciona roles. Todo sigue en paper y con compras congeladas.

**Tech Stack:** Python 3.12, Django 5.2, pytest-django, OpenRouter, yfinance/SEC data.

---

## Estructura de archivos

- `apps/supply_chain/services/prompts_v3.py` — NUEVO: prompts v3.
- `apps/supply_chain/services/tribunal.py` — versionado, confianza, routing, metadata.
- `apps/core/services/llm.py` — colector de uso y coste.
- `apps/core/services/pricing.py` — NUEVO: precios OpenRouter y coste por uso.
- `apps/supply_chain/services/grounding.py` — score de grounding.
- `apps/supply_chain/services/verdict_store.py` — persistencia de confianza/coste/grounding.
- `apps/supply_chain/models.py` — `grounding_score`.
- `apps/supply_chain/migrations/0016_tribunalverdict_grounding_score.py` — NUEVO.
- `apps/supply_chain/management/commands/llm_experiment.py` — NUEVO.
- `tests/test_prompts_v3.py`, `tests/test_llm_cost.py`, `tests/test_llm_experiment.py` — NUEVOS.
- `docs/alpha-first/fase3-llm.md` — informe.

---

### Task 1: Prompts v3 y loader versionado

**Files:**
- Create: `apps/supply_chain/services/prompts_v3.py`
- Modify: `apps/supply_chain/services/tribunal.py:254`

- [x] **Step 1: Crear `prompts_v3.py`**

Define `V3_PROMPTS` con las seis claves (`quant`, `supply`, `geo`, `devil`, `replica`, `cio`), cada una con `system` y `text`. Reglas:
- Todos los informes deben citar `[10-K:...]`, `[10-Q:...]` o `[DOC:...]` cuando afirmen un hecho material.
- El CIO debe emitir exactamente:

```text
VERDICT: <STRONG_BUY|BUY|SPECULATIVE_BUY|WEAK_SELL|SELL|TOXIC|UNCERTAIN>
CONFIDENCE: <0.00-1.00>
RATIONALE: <una frase con al menos una cita>
CITATIONS: <lista separada por punto y coma>
```

- Vetos explícitos: sin cita material, sin margen de seguridad, tesis rota o disidencia del devil no resuelta → `UNCERTAIN` o venta, nunca compra.
- Devil: tres ataques concretos (contable, competitivo, geopolítico) y veredicto de tesis.
- Replica: solo responde al devil, no repite los informes.

- [x] **Step 2: Versionar el loader**

En `tribunal.py`:

```python
def load_prompts(version: str = "v2") -> dict[str, dict[str, str]]:
    if version == "v3":
        from apps.supply_chain.services.prompts_v3 import V3_PROMPTS

        return {role: dict(prompt) for role, prompt in V3_PROMPTS.items()}
    prompts = {role: {"system": FALLBACK_SYSTEMS[role], "text": FALLBACK_TEXTS[role]}
               for role in ("quant", "supply", "geo", "devil", "replica", "cio")}
    prompts.update(n8n_adapter.load_committee_prompts())
    return prompts
```

- [x] **Step 3: Test**

`tests/test_prompts_v3.py`:

```python
from apps.supply_chain.services.prompts_v3 import V3_PROMPTS
from apps.supply_chain.services.tribunal import load_prompts


def test_v3_prompts_are_versioned_and_complete():
    assert set(V3_PROMPTS) == {"quant", "supply", "geo", "devil", "replica", "cio"}
    assert "CONFIDENCE:" in V3_PROMPTS["cio"]["text"]
    assert load_prompts("v3")["cio"]["text"] == V3_PROMPTS["cio"]["text"]
    assert load_prompts("v2")["cio"]["text"] != V3_PROMPTS["cio"]["text"]
```

Run: `uv run pytest tests/test_prompts_v3.py -q --no-cov`
Expected: PASS.

- [x] **Step 4: Commit**

```bash
git add apps/supply_chain/services/prompts_v3.py apps/supply_chain/services/tribunal.py tests/test_prompts_v3.py
git commit -m "feat(llm): prompts v3 versionados"
```

---

### Task 2: Confianza sin romper el contrato

**Files:**
- Modify: `apps/supply_chain/services/tribunal.py:594-702`
- Test: `tests/test_tribunal.py`, `tests/test_llm_resilience.py`

- [x] **Step 1: Parsear confianza aparte**

Añadir:

```python
_CONFIDENCE_RE = re.compile(r"CONFIDENCE\s*:\s*([0-9]*\.?[0-9]+)", re.I)


def _parse_cio_confidence(output: str) -> float | None:
    match = _CONFIDENCE_RE.search(output)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return min(max(value, 0.0), 1.0)
```

No cambiar `_parse_cio_output`: sigue devolviendo `(verdict, rationale)`.

- [x] **Step 2: `run_cio` acepta metadata**

Firma:

```python
def run_cio(..., metadata: dict | None = None) -> tuple[str, str]:
```

Después de `output = _run_role(...)`:

```python
    if metadata is not None:
        metadata["confidence"] = _parse_cio_confidence(output)
    return _parse_cio_output(output)
```

`frontier_ruling` y `_escalate_uncertainty` aceptan y propagan `metadata`.

- [x] **Step 3: Test**

Añadir a `tests/test_tribunal.py`:

```python
def test_parse_cio_confidence_clamps():
    from apps.supply_chain.services.tribunal import _parse_cio_confidence

    assert _parse_cio_confidence("VERDICT: BUY\nCONFIDENCE: 0.72") == 0.72
    assert _parse_cio_confidence("CONFIDENCE: 1.4") == 1.0
    assert _parse_cio_confidence("CONFIDENCE: -0.2") == 0.0
    assert _parse_cio_confidence("VERDICT: BUY") is None
```

Run: `uv run pytest tests/test_tribunal.py -q --no-cov`
Expected: PASS (los tests existentes de `_parse_cio_output` siguen pasando).

- [x] **Step 4: Commit**

```bash
git add apps/supply_chain/services/tribunal.py tests/test_tribunal.py
git commit -m "feat(llm): confianza v3 sin romper el parser"
```

---

### Task 3: Coste real y cap de $0,02

**Files:**
- Create: `apps/core/services/pricing.py`
- Modify: `apps/core/services/llm.py`
- Test: `tests/test_llm_cost.py`

- [x] **Step 1: Colector de uso**

En `apps/core/services/llm.py`:

```python
from contextlib import contextmanager
from contextvars import ContextVar

_USAGE: ContextVar[list[dict] | None] = ContextVar("llm_usage", default=None)


@contextmanager
def collect_usage():
    records: list[dict] = []
    token = _USAGE.set(records)
    try:
        yield records
    finally:
        _USAGE.reset(token)
```

En `complete_json`, después de `body = resp.json()`:

```python
    collector = _USAGE.get()
    if collector is not None:
        collector.append({"model": model_name, "usage": body.get("usage") or {}})
```

No cambiar la firma ni el retorno.

- [x] **Step 2: Pricing y coste**

`apps/core/services/pricing.py`:

```python
from __future__ import annotations

import httpx
from django.conf import settings

_CACHE: dict[str, dict[str, float]] = {}


def fetch_pricing() -> dict[str, dict[str, float]]:
    if _CACHE:
        return _CACHE
    try:
        response = httpx.get(
            f"{settings.OPENROUTER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            timeout=30,
        )
        response.raise_for_status()
    except Exception:
        return {}
    for item in response.json().get("data", []):
        pricing = item.get("pricing") or {}
        if item.get("id") and pricing:
            _CACHE[item["id"]] = {
                "prompt": float(pricing.get("prompt", 0)),
                "completion": float(pricing.get("completion", 0)),
                "cache_read": float(pricing.get("input_cache_read", 0)),
            }
    return _CACHE


def usage_cost(records: list[dict]) -> float:
    pricing = fetch_pricing()
    total = 0.0
    for record in records:
        usage = record.get("usage") or {}
        price = pricing.get(record.get("model") or "")
        if not price:
            continue
        total += float(usage.get("prompt_tokens", 0)) * price["prompt"]
        total += float(usage.get("completion_tokens", 0)) * price["completion"]
        total += float((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)) * price[
            "cache_read"
        ]
    return total
```

- [x] **Step 3: Test**

`tests/test_llm_cost.py`:

```python
from apps.core.services.pricing import usage_cost


def test_usage_cost_sums_tokens(monkeypatch):
    monkeypatch.setattr(
        "apps.core.services.pricing.fetch_pricing",
        lambda: {"m": {"prompt": 1e-6, "completion": 2e-6, "cache_read": 1e-7}},
    )
    records = [{"model": "m", "usage": {"prompt_tokens": 1000, "completion_tokens": 500}}]
    assert usage_cost(records) == 0.002
```

Run: `uv run pytest tests/test_llm_cost.py -q --no-cov`
Expected: PASS.

- [x] **Step 4: Commit**

```bash
git add apps/core/services/pricing.py apps/core/services/llm.py tests/test_llm_cost.py
git commit -m "feat(llm): telemetria de coste por tokens"
```

---

### Task 4: Grounding score y persistencia

**Files:**
- Modify: `apps/supply_chain/services/grounding.py`
- Modify: `apps/supply_chain/models.py`
- Create: `apps/supply_chain/migrations/0016_tribunalverdict_grounding_score.py`
- Modify: `apps/supply_chain/services/verdict_store.py`

- [x] **Step 1: Devolver score**

`check_grounding` devuelve:

```python
{"cited": cited, "unverified": len(unverified), "score": cited / (cited + len(unverified)) if cited + len(unverified) else 1.0}
```

Mantiene el `SystemEvent`. Si no hay cifras, devuelve `{"cited": 0, "unverified": 0, "score": 1.0}`.

- [x] **Step 2: Modelo y migración**

En `TribunalVerdict`:

```python
grounding_score = models.FloatField(null=True, blank=True)
```

Crear migración con:

```bash
uv run python manage.py makemigrations supply_chain --name tribunalverdict_grounding_score
```

- [x] **Step 3: Persistir**

`record_verdict` añade:

```python
confidence=result.confidence,
prompt_version=result.prompt_version,
estimated_cost=result.estimated_cost or COST_PER_TICKER,
grounding_score=result.grounding_score,
```

- [x] **Step 4: Test**

En `tests/test_grounding.py`:

```python
def test_check_grounding_returns_score(...):
    score = check_grounding("MSFT", "Revenue was 123.", "Revenue was 123.")
    assert score["score"] == 1.0
```

Run: `uv run pytest tests/test_grounding.py tests/test_tribunal.py -q --no-cov`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add apps/supply_chain/services/grounding.py apps/supply_chain/models.py apps/supply_chain/migrations/0016_tribunalverdict_grounding_score.py apps/supply_chain/services/verdict_store.py tests/test_grounding.py
git commit -m "feat(llm): grounding score y metadatos persistidos"
```

---

### Task 5: Tribunal v3 con routing y resultado enriquecido

**Files:**
- Modify: `apps/supply_chain/services/tribunal.py:233,822`
- Test: `tests/test_tribunal.py`

- [x] **Step 1: Extender `TribunalResult`**

```python
@dataclass(frozen=True)
class TribunalResult:
    ...
    confidence: float | None = None
    prompt_version: str = "v2"
    estimated_cost: Decimal | None = None
    grounding_score: float | None = None
```

- [x] **Step 2: `run_tribunal` acepta versión y routing**

Firma:

```python
def run_tribunal(
    ticker: str,
    *,
    model: str | None = None,
    use_memory: bool = True,
    prompt_version: str = "v2",
    routing: bool = False,
) -> TribunalResult:
```

Dentro:

```python
    prompts = load_prompts(prompt_version)
    effective = model or settings.OPENROUTER_MODEL_OPERATIVE
    analyst_model = settings.OPENROUTER_MODEL if routing else effective
    ...
    quant, supply, geo = _assemble_deliberation(ticker, prompts, model=analyst_model)
    metadata: dict = {}
    ...
    verdict, rationale = run_cio(..., metadata=metadata)
    confidence = metadata.get("confidence")
    if confidence is None and prompt_version == "v3":
        confidence = 0.5
    if prompt_version == "v3" and confidence is not None and confidence < 0.45:
        verdict, rationale, decider = _escalate_uncertainty(..., metadata=metadata)
        confidence = metadata.get("confidence", confidence)
```

Envolver las llamadas en `with collect_usage() as usage:` y al final:

```python
    estimated = Decimal(str(round(usage_cost(usage), 6)))
```

Si `estimated == 0`, usar `COST_PER_TICKER`. Si `> Decimal("0.02")`, crear `SystemEvent` LLM con mensaje de cap.

Grounding:

```python
    grounding = check_grounding(...)
    if grounding and confidence is not None and grounding["cited"] + grounding["unverified"] > 0:
        confidence *= 1 - 0.5 * grounding["unverified"] / (grounding["cited"] + grounding["unverified"])
```

Devolver `confidence`, `prompt_version`, `estimated_cost`, `grounding_score=grounding["score"]`.

- [x] **Step 3: Test**

Añadir un test que monkeypatchee `run_cio` para escribir `metadata["confidence"]=0.8` y verificar que `result.confidence == 0.8`; y otro con `prompt_version="v3"` que use `load_prompts("v3")`.

Run: `uv run pytest tests/test_tribunal.py -q --no-cov`
Expected: PASS.

- [x] **Step 4: Commit**

```bash
git add apps/supply_chain/services/tribunal.py tests/test_tribunal.py
git commit -m "feat(llm): tribunal v3 con routing y metadatos"
```

---

### Task 6: Comando de experimento y ablación

**Files:**
- Create: `apps/supply_chain/management/commands/llm_experiment.py`
- Test: `tests/test_llm_experiment.py`

- [x] **Step 1: Implementar**

Argumentos: `--tickers`, `--versions` (default `v2,v3`), `--routing`, `--ablate`, `--output` (default `docs/alpha-first/fase3-experiment.json`).

Para cada ticker/versión:

```python
started = time.monotonic()
result = run_tribunal(ticker, prompt_version=version, routing=options["routing"])
row = record_verdict(result, source=f"experiment:{version}", duration_ms=int((time.monotonic() - started) * 1000))
payload.append({
    "ticker": ticker, "version": version, "verdict": result.verdict,
    "confidence": result.confidence, "cost": float(result.estimated_cost or 0),
    "grounding": result.grounding_score, "rationale": result.rationale,
    "duration_ms": ..., "model": result.model,
})
```

Ablación (`--ablate`, solo v3): para cada rol en `quant/supply/geo/devil`, llamar `run_cio` con ese informe vacío y `metadata={}`, comparar veredicto/confianza. No persistir ablaciones.

Escribir JSON y imprimir resumen.

- [x] **Step 2: Test**

`tests/test_llm_experiment.py` monkeypatchea `run_tribunal` y `record_verdict`, ejecuta `call_command("llm_experiment", "--tickers", "MSFT", "--versions", "v3", "--output", str(tmp_path / "x.json"))` y asserta que el JSON tiene una fila.

Run: `uv run pytest tests/test_llm_experiment.py -q --no-cov`
Expected: PASS.

- [x] **Step 3: Commit**

```bash
git add apps/supply_chain/management/commands/llm_experiment.py tests/test_llm_experiment.py
git commit -m "feat(llm): experimento A/B y ablacion de roles"
```

---

### Task 7: Ejecutar, informar y auditar

**Files:**
- Create: `docs/alpha-first/fase3-llm.md`
- Create: `docs/alpha-first/fase3-experiment.json`
- Create: `docs/alpha-first/fase3-ablation.json`
- Create: `docs/alpha-first/fase3-auditoria.md`

- [x] **Step 1: Ejecutar A/B**

```bash
uv run python manage.py llm_experiment \
  --tickers MSFT,UTHR,TWLO,EXEL,DUOL,DOCU,RCUS,TTC \
  --versions v2,v3 --routing \
  --output docs/alpha-first/fase3-experiment.json

uv run python manage.py llm_experiment \
  --tickers MSFT,UTHR,TWLO,EXEL \
  --versions v3 --routing --ablate \
  --output docs/alpha-first/fase3-ablation.json
```

Expected: 8 tickers × 2 versiones, 16 filas; ablación v3 de 4 tickers (16 llamadas).
La ablación se separó del A/B para acotar coste y duración; la muestra de 4
tickers queda declarada en el informe.

- [x] **Step 2: Escribir informe**

`docs/alpha-first/fase3-llm.md` con:
- Tabla v2 vs v3: veredicto, confianza, coste, grounding, duración.
- Ablación: delta de confianza/veredicto al quitar cada rol.
- Coste medio por señal y cap.
- Limitación: no hay 30 días de outcomes; no se puede calibrar contra alpha todavía.
- Decisión: mantener congelado.

- [x] **Step 3: Verificar**

```bash
uv run pytest -q --no-cov
uv run ruff check .
uv run ty check
```

Expected: suite verde, ruff/ty limpios.

- [x] **Step 4: Auditoría**

Revisar:
- Que `run_tribunal` v2 no cambia de comportamiento.
- Que el coste no supera $0,02/senal o alerta.
- Que no hay órdenes de compra.
- Que `TACTICAL_BUY_PAUSED=true`.
- Que la confianza se persiste y se penaliza por grounding.

Escribir `docs/alpha-first/fase3-auditoria.md` con veredicto.

- [x] **Step 5: Commit**

```bash
git add docs/alpha-first/fase3-llm.md docs/alpha-first/fase3-experiment.json docs/alpha-first/fase3-auditoria.md
git commit -m "docs(alpha-first): informe y auditoria fase 3"
```
