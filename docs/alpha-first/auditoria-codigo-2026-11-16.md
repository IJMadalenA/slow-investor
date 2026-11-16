# Auditoría de código Alpha First — 2026-11-16

**Alcance:** commits `34daea9..4ea8133` (Fases 0–3) y fixes posteriores de auditoría.
**Estado:** fixes aplicados y datos regenerados; compras congeladas.
**Veredicto:** **SHIP CON NOTAS como medición. NO SHIP para capital.**

---

## 1 · Resumen

La auditoría independiente dictó **NO SHIP** sobre la medición inicial. Los diez must-fix iniciales y los cuatro de la verificación final se corrigieron antes de cerrar:

- fechas de señal y base point-in-time;
- mezcla de `close` y `adj_close`;
- alineación exacta ticker/SPY;
- fair value en base ajustada;
- stops inválidos;
- profit factor monetario;
- campos absolutos del shadow;
- ingesta parcial que borraba `adj_close`;
- dividendo aplicado en el día equivocado;
- `filed_date` en ingesta y aislamiento de experimentos.

La suite queda en **1.702 tests**, `ruff` y `ty` limpios. Los artefactos de backtest, baseline y diagnóstico se regeneraron; algunos números cambiaron y están actualizados en sus documentos.

---

## 2 · Must-fix y correcciones

| # | Fallo | Corrección | Evidencia |
|---|---|---|---|
| 1 | La base de outcomes podía ser una sesión futura | `signal_session()` y `forward=0`; base = última sesión cerrada antes del veredicto | `tests/test_sessions.py`, `tests/test_fast_outcomes.py` |
| 2 | Mezcla de `close` y `adj_close` en retornos y benchmark | `_nearest_close` usa `adj_close`; `benchmark_return` ajustado | `tests/test_alpha.py`, `test_fast_outcomes.py` |
| 3 | Fechas distintas para ticker y SPY | `price_on_date`, `spy_return_exact`, base/final alineadas | `tests/test_evaluate_alpha.py` |
| 4 | `sessions_after` contaba una sesión de más si el inicio no era sesión | Offset `-1` cuando la primera fila posterior no coincide con `start` | `tests/test_alpha.py` |
| 5 | Fair value raw contra entrada ajustada | `adjusted_bar` conserva `raw_open`/`raw_close`; `fair_value_for_bar` escala por `adj/raw` | `tests/test_strategy_v2.py` |
| 6 | Stop `<= 0` podía entrar en la simulación | `simulate_trade` y backtest descartan el candidato | `tests/test_strategy_v2.py` |
| 7 | Profit factor sumaba porcentajes, no dólares | PF monetario `(exit-entry)*shares`, fallback a `pnl_pct` | `tests/test_backtest_v2.py` |
| 8 | Shadow dejaba entry/shares/stop/tp obsoletos tras recalcular | `_decorate` persiste todos los campos del resultado | `tests/test_shadow_ledger.py` |
| 9 | Ingesta parcial borraba `adj_close`/OHLCV previos | `defaults` omite `None`; no pisa datos existentes | `tests/test_market_adj_close.py` |
| 10 | Dividendo aplicado en el ex-date, no al cierre previo; `filed_date` solo por backfill; `experiment:` podía generar blueprints | `bisect_left - 1`; `_filed_date` en ingesta; filtros en blueprint | `tests/test_adjust.py`, `test_statements_hardening.py` |
| 11 | `_measure_pending` medía un horizonte no vencido usando el precio de hoy | Guarda `today < end_target → PENDING` | `tests/test_outcomes.py` |
| 12 | `_fast_window` aceptaba una base de hasta 90 días antes; los `fast_results` viejos no se invalidaban | Base a 7 días; `fast_result_valid` re-mide bases futuras/lejanas; `retro_score_outcomes` limpió 700 filas contaminadas | `tests/test_fast_outcomes.py` |
| 13 | `_sector_returns` omitía un mes si el día 1 caía en fin de semana | `first_session_on_or_after`; `end` calculado desde la primera sesión | `tests/test_sessions.py`, `diagnostico.json` con 0 `alpha_sector` nulos |
| 14 | Los shadow RETRO cerrados conservaban la simulación vieja | Se borraron y recrearon 53 RETRO; 49 cerrados, PF 1,16 | `shadow_v2.json` regenerado |

También se corrigió:

- `backfill_adj_close` refresca empresas sin dividendos cuando `close` cambió (split/restatement).
- `evaluate_alpha` resuelve `--output` relativo a `settings.BASE_DIR`.
- `diagnose_alpha` ya no lanza `float(None)` y reimporta `spy_return` para las salidas.
- Se eliminaron variables `losses` no usadas en backtest/shadow.

---

## 3 · Datos regenerados

### Precios ajustados

`backfill_adj_close`:

- 711 empresas con dividendos.
- **446.977 filas actualizadas**.
- Cobertura: **3.618.798 / 3.618.800** (100%; dos filas sin `close`).
- Corrige el día previo al ex-date que antes no se ajustaba.

### Backtest

`backtest_v2 --start 2023-10-01 --end 2026-10-31 --limit 300`:

| Tramo | Retorno | Alpha SPY | Max DD | PF | Win | n | Mediana trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10..2024-12 | +16,45% | -20,71 pp | -4,67% | 2,71 | 65,9% | 91 | -0,05 pp |
| Validación 2025 | +8,92% | -7,72 pp | -3,31% | 1,91 | 61,8% | 76 | +1,30 pp |
| Test 2026 | -1,74% | **-12,36 pp** | -5,45% | 0,89 | 48,8% | 80 | **-0,91 pp** |

Grid: 40/50/60 idénticos; 70 +16,97% / -20,18 pp / 83 trades / +0,31 pp; 80 +12,20% / -24,96 pp / 41 trades / +2,77 pp. El umbral 40 sigue siendo el elegido por muestra y alpha.

### Baseline alpha

`evaluate_alpha` 15/30/63:

| Horizonte | n | Media | Mediana | IC 95% |
|---|---:|---:|---:|---:|
| 15 sesiones | 363 | -1,43 | -2,32 | [-3,09; -0,90] |
| 30 sesiones | 280 | -2,69 | -3,10 | [-4,39; -1,73] |
| 63 sesiones | 0 | — | — | — |

Por nivel a 30 sesiones: BUY n=168, -2,97; SPECULATIVE_BUY n=103, -3,13; STRONG_BUY n=9, -4,39. Por mes: agosto +3,18, septiembre -3,41, octubre +3,82.

### Diagnóstico

Re-ejecutado:

- 1.204 señales, 346 BUY.
- Alpha mediano vs SPY: **-2,35 pp**.
- Equal-weight: +0,73 pp.
- Sector-neutral: **+0,88 pp** (n=346, media +1,92; 0 nulos).
- Artefacto equal-weight vs SPY: **+3,08 pp**; sector-neutral vs SPY: **+3,23 pp**.

El sesgo de benchmark sigue siendo la primera causa de la diferencia entre el scorecard interno y SPY.

### Shadow

`shadow_ledger --update --report`:

- 53 total, 49 cerrados, 4 abiertos actualizados.
- Media +1,82 pp, mediana -2,31 pp, IC 95% [-4,52; +3,33].
- Hit 46,9%, PF 1,16.
- Los 53 RETRO se borraron y recrearon con el simulador corregido; los 49
  cerrados ya no conservan fair value/benchmark de la versión vieja. El
  agregado no cambia materialmente, pero las filas individuales sí.

---

## 4 · Verificación

- `uv run pytest -q --no-cov`: **1.702 passed**, 64 warnings.
- `uv run ruff check .`: limpio.
- `uv run ty check`: limpio.
- Sin migraciones nuevas en esta auditoría.
- `TACTICAL_BUY_PAUSED=true`; `TACTICAL_STRATEGY_VERSION=v1`.
- `TradeBlueprint.order_status=PLACED`: **0**.
- Alpaca paper: solo TTC 32 sh @91,78; OCO TP 115,49 / SL 102,16.

**Verificación independiente final:** no queda ningún must-fix de medición. Veredicto: **SHIP CON NOTAS**. Notas no bloqueantes: la ventana final de 6m usa ±45 días (4,5–7,5 meses); un `unmeasurable` viejo no se reintenta y afecta cobertura, no sesgo; `sessions_after(..., 0)` sigue devolviendo `None` si `start` no es sesión, aunque ya no tiene callers.

---

## 5 · Limitaciones residuales

1. **Split basis point-in-time:** `DailyPrice.close` ya viene split-adjusted, pero los estados financieros históricos usan acciones pre-split. `market_cap`, Altman y `size_log` pueden desviarse; `split_factor` no se usa. No hay serie de splits para corregirlo.
2. **`filed_date` 74,9%:** 25% de los statements no tienen fecha de presentación y quedan fuera del point-in-time.
3. **`adj_close` aproximado:** se calcula desde dividendos; no incorpora splits corporativos ni otras distribuciones.
4. **`_atr_at` cache por `id(bars)`:** seguro dentro de `run_period`, pero frágil si se reutiliza el dict fuera.
5. **`price_on` tolerancia:** el precio final puede estar hasta 7 días después; es tolerancia de medición, no lookahead de señal.
6. **LLM v3 no operativo:** sigue como medición; no genera blueprints ni órdenes.
7. **Coste LLM:** el cap de $0,02 se incumple en parte de la muestra v3; el plan de Fase 4 debe medirlo.
8. **Sin outcomes v3:** no hay alpha ni calibración de confianza todavía.

---

## 6 · Decisión

**Mantener congelado.** La infraestructura de medición es defendible; la estrategia no está validada. No se descongela hasta superar los gates de Fase 4:

- 30 trades shadow cerrados y ≥100 señales BUY medidas a 30 sesiones.
- Alpha mediano vs SPY > 0 con IC 95% inferior > 0.
- Hit rate > 50%, max DD shadow < 8%, PF > 1,2.
- Coste LLM < $0,02/señal.
- Cero incidentes operativos en dos semanas.

La siguiente fase se planifica en `docs/superpowers/plans/2026-11-16-alpha-first-fase4.md`.

---

## 7 · Referencias

- Backtest: `docs/alpha-first/backtest_v2.md`
- Baseline: `docs/alpha-first/baseline.md`
- Diagnóstico: `docs/alpha-first/diagnostico.md`
- Shadow: `docs/alpha-first/shadow_v2.md`
- Auditoría Fase 3: `docs/alpha-first/fase3-auditoria.md`
- Spec: `docs/superpowers/specs/2026-11-16-alpha-first-remediacion-design.md`
