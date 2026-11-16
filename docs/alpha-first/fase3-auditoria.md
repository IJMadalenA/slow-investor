# Auditoría Fase 3 — LLM medible, no validado

**Fecha:** 2026-11-16
**Auditor:** revisión independiente read-only + verificación de código y datos.
**Alcance:** prompts v3, confianza, coste/cap, grounding, routing, comando de experimento, persistencia y aislamiento de `experiment:*`.

---

## Veredicto

**SHIP CON NOTAS como medición. NO SHIP para capital.**

El código es seguro para seguir midiendo y no abre ninguna ruta a órdenes. La estrategia v3 no está validada: no hay outcomes, la muestra es de 8 tickers y el coste incumple el cap en la mitad de las señales. La congelación de compras sigue siendo la decisión correcta.

---

## Evidencia

- `uv run pytest -q --no-cov`: **1.688 tests pasan**, 64 warnings.
- `uv run ruff check .`: limpio.
- `uv run ty check`: limpio.
- Migración `supply_chain.0016_tribunalverdict_grounding_score` aplicada.
- `TACTICAL_BUY_PAUSED=true`; `TACTICAL_STRATEGY_VERSION=v1`.
- `TradeBlueprint.order_status=PLACED`: **0**.
- Alpaca paper: solo **TTC 32 sh @91,78**; OCO abierta TP 115,49 / SL 102,16. Sin órdenes de compra.
- Filas `source=experiment:*` aisladas de memoria, shadow, outcomes, alpha, monitor e informes.

---

## Qué se auditó

| Área | Archivos |
|---|---|
| Prompts y parser | `apps/supply_chain/services/prompts_v3.py`, `tribunal.py` |
| Confianza y escalado | `tribunal.py`, `verdict_store.py` |
| Coste y pricing | `apps/core/services/llm.py`, `pricing.py`, `tribunal.py` |
| Grounding y citas | `apps/supply_chain/services/grounding.py`, `tribunal.py` |
| Persistencia | `apps/supply_chain/models.py`, migración 0016, `verdict_store.py` |
| Experimento | `apps/supply_chain/management/commands/llm_experiment.py` |
| Aislamiento | `lessons.py`, `shadow.py`, `outcomes.py`, `evaluate_alpha.py`, `weekly_report.py`, `margin_watch.py`, `stress.py`, `inflections.py`, `sweep.py`, `discovery.py`, `intrinsic.py`, `diagnose_alpha.py` |
| Tests | `tests/test_tribunal.py`, `test_grounding.py`, `test_lessons.py`, `test_llm_cost.py`, `test_llm_experiment.py`, `test_prompts_v3.py` |

---

## Hallazgos y correcciones

La primera auditoría dictó **NO SHIP**. La segunda, tras corregir, mantuvo **NO SHIP** por las citas. La tercera cerró el must-fix de citas y dictó **SHIP CON NOTAS**.

| # | Hallazgo | Corrección | Evidencia |
|---|---|---|---|
| 1 | `collect_usage` no cruzaba `ThreadPoolExecutor`: el coste de quant/supply/geo se perdía | `copy_context().run` por worker en `_run_analysts` | `test_collect_usage_crosses_threads` |
| 2 | El Juez no recibía los prompts v3 y perdía `CONFIDENCE` | `prompts` propagado a `frontier_ruling` y `_escalate_uncertainty` | `test_v3_frontier_uses_v3_prompts` |
| 3 | El A/B v3 leía la memoria del v2 recién persistido | `use_memory=false` en `llm_experiment`; el payload lo declara | test del comando |
| 4 | `experiment:*` contaminaba memoria, shadow, outcomes y alpha | `.exclude(source__startswith="experiment:")` en todos los consumidores; filas previas borradas | revisión + consultas |
| 5 | `cited` incluía las no verificadas: score mínimo 0,5 | `verified/(verified+unverified)`; penalización máxima 50% | `test_citation_brackets_are_not_figures` |
| 6 | `routing=false` podía cambiar el modelo de analistas | Se conserva Operativo; Flash solo con `routing=true` | `test_default_routing_keeps_operative`, `test_routing_sends_analysts_to_perception` |
| 7 | CITATIONS se descartaban y `[10-K:` contaminaba las cifras | Payload estructurado normalizado; `_parse_cio_citations`; strip de corchetes | `test_cio_structured_payload_normalized` |
| 8 | El fallback $0,025 superaba el cap y alertaba siempre | Cap solo con coste medido; fallback para persistencia | `test_llm_cost` |
| 9 | Precio de tokens cacheados se cobraba dos veces | `(prompt-cached)*prompt + cached*cache_read` | `test_llm_cost` |

También se corrigieron: parser de rationale que incluía `CITATIONS`, placeholders canónicos en los prompts v3, falta de regla anti-inyección, validación de `--versions`, errores por ticker sin abortar el JSON, ablación con baseline/delta/coste/modelo, y `shadow.signal_version` fijado a `v1`.

---

## Resultados

El detalle está en `docs/alpha-first/fase3-llm.md`. Resumen:

- **A/B 8 tickers:** acuerdo v2/v3 2/8 (25%); v3 7 `WEAK_SELL` + 1 `SELL`; confianza media 0,634.
- **Coste v3:** media $0,0317, total $0,2538; **4/8** por encima de $0,02. v2: $0,0091 de media.
- **Grounding:** 7/8 en 1,0; MSFT 0,9. Es cobertura numérica, no de citas.
- **Ablación 4 tickers:** MSFT pasa de `BUY` a `UNCERTAIN` al quitar cualquier rol; UTHR de `WEAK_SELL` a `SELL` sin quant/supply; TWLO y EXEL estables.
- **Varianza:** MSFT fue `WEAK_SELL` 0,551 en el A/B y `BUY` 0,72 en la ablación. Una corrida no es una estrategia.

---

## Limitaciones residuales

1. **Sin outcomes v3:** no hay alpha, hit rate ni drawdown de la versión nueva. No se puede declarar “v3 calibrado”.
2. **Grounding numérico:** las citas se capturan pero no se validan contra `FilingDocument`/`Filing10K`. Un rationale sin cifras da 1,0; `[DOC: ...]` no es un chunk.
3. **Coste:** el cap se incumple en 4/8 señales; las colas de duración (UTHR 941 s) pueden romper timeouts de n8n.
4. **Routing de laboratorio:** el A/B usa `routing=true`; el ciclo operativo usa `routing=false`. No extrapolar.
5. **Muestra:** 8 tickers, una corrida; ablación de 4. Sin potencia estadística.
6. **No determinismo:** temperatura 0 no garantiza reproducibilidad; el proveedor devolvió `content=None` en algunos intentos.
7. **Ablación:** baseline post-grounding/Juez vs ablación cruda/Operativo; sin transcript ni memoria.
8. **v3 no operativo:** `TACTICAL_STRATEGY_VERSION=v1`; no genera blueprints.
9. **Percent/ratio:** el parser de cifras normaliza mal “72%” o “7/10”; documentado, no corregido.
10. **Sin benchmark:** no se ha medido v3 contra SPY.

---

## Riesgo operativo

Ninguno nuevo:

- No hay ruta de compra activa: `TACTICAL_BUY_PAUSED=true` corta `generate_blueprint` y `emit_orders`.
- El experimento solo persiste `TribunalVerdict` con `source=experiment:*`; no crea `TradeBlueprint`, `Position` ni orden.
- Las salidas de TTC siguen vivas (OCO TP/SL) y no se tocaron.
- Los consumidores filtran `experiment:*`; la memoria y el shadow operativo no se contaminan.

---

## Decisión

**Mantener congelado.** v3 queda como candidato de medición. Antes de capital:

- 30 trades shadow v3 cerrados y ≥100 señales BUY medidas a 30 sesiones.
- Alpha mediano vs SPY > 0 con IC 95% inferior > 0.
- Hit rate > 50%, max DD shadow < 8%, profit factor > 1,2.
- Coste medio < $0,02 y sin timeouts.
- Grounding de citas validado contra chunks o métrica renombrada.
- Cero incidentes operativos en dos semanas.

---

## Referencias

- Informe: `docs/alpha-first/fase3-llm.md`
- A/B: `docs/alpha-first/fase3-experiment.json`
- Ablación: `docs/alpha-first/fase3-ablation.json`
- Plan: `docs/superpowers/plans/2026-11-16-alpha-first-fase3.md`
- Spec: `docs/superpowers/specs/2026-11-16-alpha-first-remediacion-design.md`
- Auditoría previa: `docs/alpha-first/fase2-auditoria.md`
