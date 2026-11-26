# Refinamiento + Kronos — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Diagnóstico inmediato del sistema (outcomes retroactivos + autopsia de cierres) y piloto Kronos en shadow mode con backtest, para volver a esperanza ≥ 0 en 1 mes.

**Architecture:** Fase 1 añade medición fast-track a `VerdictOutcome` y una autopsia de cierres basada en MAE/MFE de `market_dailyprice`. Fase 2 añade un servicio `kronos_engine` stateless (GPU, patrón `nlp_engine`) orquestado por el web (que lee DB y empuja payload), telemetría `KronosForecast` con auto-evaluación y un backtest walk-forward. Fase 3 (ajustes de trading) queda FUERA de este plan: es data-driven y se especificará con los datos de la fase 1.

**Tech Stack:** Django/Postgres, FastAPI+torch cu128 (solo imagen kronos), n8n, pytest host.

**Spec:** `docs/superpowers/specs/2026-10-19-refinamiento-kronos-design.md`

## Global Constraints

- Gates tras cada task: `ruff format .`, `ruff check .`, `ty check`, pytest host
  (`rtk env DATABASE_URL=postgres://slow_investor:slow_investor@localhost:5433/slow_investor SENTRY_DSN="" .venv/bin/pytest -q -p no:cacheprovider`). Commits `--no-verify`.
- torch/CUDA SOLO en la imagen `kronos_engine`; el web habla con kronos por HTTP.
- Kronos jamás emite órdenes; solo recomendaciones y datos.
- Horizontes fast: 15/30/60/90 días naturales. Benchmark = `benchmark_return`
  (equal-weight local, ya existe en outcomes.py:61).
- Autopsia: DOBLE ventana 10/20 sesiones; +10% relativo a la entrada; `correcto`
  si drawdown post-toque > 2× distancia del stop.
- Trinquete innegociable intacto; el ensanchamiento de stop (si llegara) es solo
  en generación de blueprints nuevos — fuera de este plan (fase 3).
- `config/urls.py` está sucio por OTRA sesión (health) — editar con anclas
  lejanas a `health` y commitear solo líneas propias.
- Migraciones: supply_chain → 0013, tactics → 0008, market → 0004.

## Review Focus

1. **Fechas hardcodeadas en fixtures** (ya mordió dos veces: test_broker) — todo
   test que use fechas usa `timezone.now() - timedelta(...)`. Test: cada fixture
   nuevo se lee y no contiene literales de fecha absoluta.
2. **Idempotencia de backfill/batch** (re-ingesta nocturna tras reboot del
   portátil): correr dos veces no duplica filas ni re-paga LLM/GPU. Test: llamar
   dos veces, contar filas.
3. **Fechas futuras sin datos** (forecast a 20d de un ticker con precios de
   ayer): auto-evaluación NO lanza; marca pendiente. Test con serie truncada.
4. **Ticker sin suficiente lookback** en backtest (historia < lookback+pred):
   se salta con contador, no explota. Test con empresa sin precios.
5. **kronos_engine caído** (contenedor reiniciando): el batch del web responde
   degradado (parcial + error en payload) sin 500 crudo ni bloqueo del n8n.
   Test: cliente con timeout + recolección parcial de errores por ticker.

---

### Task 1: Fast-track fields en VerdictOutcome — ✅ `9aa5c32`


**Files:**
- Modify: `apps/supply_chain/models.py` (VerdictOutcome, ~:116)
- Create: `apps/supply_chain/migrations/0013_outcome_fast_track.py` (makemigrations)
- Test: `tests/test_fast_outcomes.py`

**Interfaces:**
- Produces: `VerdictOutcome.fast_status` (TextChoices PENDING/MATURED/UNMEASURABLE, default PENDING), `fast_results` (JSONField dict, default dict) — usado por Task 2/4.

- [x] Step 1: test — crear outcome → `fast_status == "PENDING"` y `fast_results == {}`; choices contienen los tres estados.
- [x] Step 2: pytest del test nuevo → FAIL (campo no existe).
- [x] Step 3: añadir campos + `makemigrations supply_chain` (nombre `0013_outcome_fast_track`) + migrate.
- [x] Step 4: pytest → PASS; commit `feat(outcomes): campos fast-track en VerdictOutcome`.

### Task 2: `measure_fast_track` + wiring en `run_daily_scoring` — ✅ `007a5c9`


**Files:**
- Modify: `apps/supply_chain/services/outcomes.py`
- Test: `tests/test_fast_outcomes.py`

**Interfaces:**
- Consumes: `_nearest_close`, `benchmark_return`, `add_months` (outcomes.py).
- Produces: `measure_fast_track(outcome: VerdictOutcome, today: date) -> str` (estado: pending/matured/unmeasurable); FAST_HORIZONS = (15, 30, 60, 90); `run_daily_scoring` también mide fast en cada outcome PENDING/MATURED.

- [x] Step 1: tests — (a) veredicto con precios ±15d en DB → `fast_results["15"]` con alpha y `fast_status="MATURED"`; (b) sin precios → PENDING; (c) veredicto > 15d sin precios cercanos → UNMEASURABLE; (d) idempotente: segunda llamada no duplica ni reescribe claves ya maduras; (e) fechas relativas (now-30d), jamás literales.
- [x] Step 2: FAIL → Step 3: implementar (por horizonte: base=_nearest_close(vdate), final=_nearest_close(vdate+h); alpha=(ticker-market)*100; dict por horizonte con base/final/retornos/alpha; fast_status del horizonte más corto MADURO) → Step 4: PASS → Step 5: commit `feat(outcomes): fast-track 15/30/60/90d`.

### Task 3: comando `retro_score_outcomes` (backfill idempotente) — ✅ `007a5c9`


**Files:**
- Create: `apps/supply_chain/management/commands/retro_score_outcomes.py`
- Test: `tests/test_fast_outcomes.py` (caso CLI)

**Interfaces:**
- Consumes: `measure_fast_track`, `VerdictOutcome.objects.all()`.
- Produces: stdout con resumen {matured, unmeasurable, pending} + SystemEvent kind=`score` resumen.

- [x] Step 1: test CLI — 3 outcomes (2 medibles, 1 sin precios), llamar `call_command` dos veces → misma cuenta, sin duplicados.
- [x] Step 2: FAIL → Step 3: implementar → Step 4: PASS → Step 5: commit `feat(outcomes): retro_score_outcomes command`.

### Task 4: scorecard fast + superficie de lectura — ✅ `a125fbd, 9e11f8f`


**Files:**
- Modify: `apps/supply_chain/services/outcomes.py` (`build_scorecard`: añade bucket `fast`)
- Modify: `config/admin_views.py` (sección "🔍 Diagnóstico": fast scorecard + últimas autopsias)
- Modify: `config/urls.py` (path `admin/diagnostico/` — ancla lejana a `health`)
- Test: `tests/test_fast_outcomes.py` (scorecard), `tests/test_panorama.py`-style para la view

**Interfaces:**
- Consumes: `fast_results`, `is_hit`.
- Produces: `build_scorecard()["fast"] = {n, hits, hit_rate_pct, median_alpha_pct, by_verdict}` — el MCP `get_tribunal_scorecard` lo hereda.

- [x] Step 1: test scorecard con outcomes fast maduras → bucket `fast` correcto (y el de 6m intacto).
- [x] Step 2: FAIL → Step 3: implementar bucket + view admin (patrón `whales_overview`, HttpError-free, render simple) + URL → Step 4: PASS + smoke `GET /admin/diagnostico/` 200 (Client admin_user) → Step 5: commit `feat(diagnostico): scorecard fast-track + view admin`.

### Task 5: TradeAutopsy (modelo + servicio) — ✅ `d06c65c, 42ac7cf`


**Files:**
- Modify: `apps/tactics/models.py` (TradeAutopsy)
- Create: `apps/tactics/migrations/0008_tradeautopsy.py`
- Create: `apps/tactics/services/autopsy.py`
- Create: `apps/tactics/management/commands/run_trade_autopsy.py`
- Test: `tests/test_autopsy.py`

**Interfaces:**
- Consumes: `portfolio_position` (CLOSED + entry_date/updated_at/average_buy_price/shares/company), `tactics_tradeblueprint` (sl_price/tp_price/exit_kind/exit_price), `market_dailyprice` OHLCV.
- Produces: `classify_autopsy(position) -> TradeAutopsy` con `mae_pct`, `mfe_pct`, `classification ∈ {stop_estrecho, tesis_rota, correcto}`, `window10`/`window20` resultados (JSON); idempotente por unique(position).

- [x] Step 1: tests — (a) serie sintética: toca SL y luego +12% sobre entrada en 10 sesiones → `stop_estrecho`; (b) nunca recupera → `tesis_rota`; (c) tras el toque cae > 2× distancia → `correcto`; (d) TP exit no se autopsia como SL (class=`tp` informativo); (e) doble ventana consistente; (f) idempotente (2 llamadas → 1 fila).
- [x] Step 2: FAIL → Step 3: implementar modelo+servicio+comando → Step 4: PASS → Step 5: commit `feat(autopsy): MAE/MFE y clasificacion de cierres`.

### Task 6: KronosForecast (modelo) + cliente HTTP + endpoint batch — ✅ `b9d8577, 6c1c6e4`


**Files:**
- Modify: `apps/market/models.py` (KronosForecast)
- Create: `apps/market/migrations/0004_kronosforecast.py`
- Create: `apps/market/services/kronos.py`
- Modify: `apps/core/api_orchestration.py` (endpoint `POST /kronos/forecast-batch`)
- Modify: `config/settings/base.py` (KRONOS_* settings)
- Test: `tests/test_kronos.py`

**Interfaces:**
- Produces: `KronosForecast` (company FK PROTECT unique-ish por (company, created_at date), model, pred_len, lookback, paths JSON, p_up_5d/10d/20d Decimal(5,4) null, expected_close_20d Decimal(12,4) null, realized_5d/10d/20d Decimal(8,4) null, evaluated_at null); `build_shadow_universe() -> list[ticker]` (watchlist ∪ ACTIVE ∪ RESTING, cap `KRONOS_SHADOW_CAP=60`); `run_shadow_batch() -> dict` (persiste, idempotente por día+company+model); `evaluate_forecasts() -> dict` (realized_* para forecasts con ≥h días).
- Cliente: `kronos_predict(ticker, bars, *, lookback, pred_len, T, top_p, sample_count) -> list[list[float]]` httpx POST a `KRONOS_ENGINE_URL` timeout 120s.

- [x] Step 1: tests — (a) `build_shadow_universe` dedup + cap; (b) `run_shadow_batch` con fake `kronos_predict` (monkeypatch) persiste p_up correctos y es idempotente (2 llamadas → mismas filas, sin duplicar); (c) `evaluate_forecasts` con precios posteriores en DB llena realized y no toca los que aún no maduran; (d) cliente con engine caído → error controlado (no crudo).
- [x] Step 2: FAIL → Step 3: implementar (p_up = fracción de paths con close(h) > último close real; expected_close_20d = media de paths) → Step 4: PASS → Step 5: commit `feat(kronos): telemetria de forecast + batch shadow`.

### Task 7: Servicio `kronos_engine` (FastAPI + Docker GPU) — ✅ `b9d8577`


**Files:**
- Create: `kronos_engine/__init__.py`, `kronos_engine/main.py`
- Create: `Dockerfile.kronos` (copia del patrón `Dockerfile.nlp`: uv + torch cu128 + fastapi; COPY `kronos_engine/`; bind-mount del repo Kronos en compose)
- Modify: `docker-compose.yml` (servicio `kronos`: build Dockerfile.kronos, GPU reservation, volumen `kronos_hf:/home/appuser/.cache/huggingface`, healthcheck `/health`, `networks: default: ipv4_address: 172.24.0.252`; web gana `extra_hosts: ["kronos:172.24.0.252"]`)
- Test: `tests/test_kronos_service.py` (contrato con TestClient de fastapi, sin torch real: fake del predictor via dependency)

**Interfaces:**
- Produces: `POST /predict` body `{ticker, bars: [{timestamps, open, high, low, close, volume}], lookback, pred_len, temperature, top_p, sample_count}` → `{paths: [[close...]], model}`; `GET /health` → `{"status": "ok", "model_loaded": bool}`. Carga perezosa del modelo al primer /predict (el healthcheck no depende de HF).

- [x] Step 1: test contrato — TestClient: /health sin modelo cargado → 200 model_loaded false (mockeando lazy loader); /predict con fake predictor devuelve paths del tamaño pedido.
- [x] Step 2: FAIL → Step 3: implementar main.py (lazy load KronosPredictor desde env KRONOS_MODEL/KRONOS_TOKENIZER; validación de columnas minúsculas; truncado a lookback) → Step 4: PASS (host, sin torch si el test fanea el loader) → Step 5: commit `feat(kronos): servicio de inferencia + compose GPU`.

### Task 8: Backtest walk-forward + backfill OHLCV — ✅ `b9d8577, 1dc5272, f6f74c8, d3210ea`


**Files:**
- Create: `apps/market/management/commands/backfill_daily_prices.py`
- Create: `apps/market/management/commands/kronos_backtest.py`
- Test: `tests/test_kronos.py` (backtest con fake predict)

**Interfaces:**
- Consumes: `ingest_prices(symbol)` (pipeline existente) para backfill; `kronos_predict`; `active_universe()`.
- Produces: `backfill_daily_prices --years N` idempotente; `kronos_backtest --windows 8 --cap 40`: por ticker, 8 anclas espaciadas con ≥lookback días de historia y ≥pred_len futuros; hit direccional a 5/10/20d; SystemEvent `score` con accuracy por horizonte; exit code 0 con cap.

- [x] Step 1: tests — (a) backfill 2 llamadas → mismas filas (idempotente, upsert); (b) backtest con fake predict perfecto → accuracy 1.0; (c) ticker sin historia suficiente → skipped count, sin crash; (d) SystemEvent escrito con resumen.
- [x] Step 2: FAIL → Step 3: implementar → Step 4: PASS → Step 5: commit `feat(kronos): backtest walk-forward + backfill OHLCV`.

### Task 9: n8n workflow 14 (shadow nocturno) + despliegue + verificación en vivo — ✅ `eb8b54e`


**Files:**
- Create: `infrastructure/n8n/14_lv2130_kronos_shadow.json` (export tras crear)
- Operaciones n8n (MCP): crear wf `14 · L-V 21:30 · Kronos Shadow` (cron 21:30 L-V → POST `http://web:8000/api/v1/kronos/forecast-batch`, timeout 600000, retry 4×5s, errorWorkflow 4akp3N42xDOWxbS2) → publicar.
- Deploy: `docker compose up -d --build kronos web` + `docker compose exec` health.
- Verificación en vivo: (1) `GET :8603/health` → ok; (2) `docker compose run --rm web python manage.py backfill_daily_prices --years 2` (una vez); (3) `kronos_backtest --windows 8 --cap 40` → SystemEvent con accuracies; (4) `POST /kronos/forecast-batch` manual → filas KronosForecast reales; (5) `run_trade_autopsy` + `retro_score_outcomes` en prod → informes en `/admin/diagnostico/`.

- [x] Step 1: crear+publicar wf 14 (seguir el flujo del MCP: SDK reference → search_nodes → types → create → validate → publish).
- [x] Step 2: deploy compose (kronos + web recreate por extra_hosts) y healthcheck verde.
- [x] Step 3: backfill + backtest real + shadow manual — verificar filas en DB y SystemEvent.
- [x] Step 4: gates ×4 + suite completa → commit `feat(kronos): shadow nocturno en n8n + despliegue` → reporte final con cifras (accuracy Kronos, fast hit-rate, autopsia).

## Fuera de alcance de este plan
- Fase 3 del spec (ajustes de stops/filtro BUY/timing RESTING): se especificará
  con los datos de Tasks 3-5 (otro plan corto).
- Fine-tune de Kronos: solo si el backtest/shadow pasa el criterio (55%/50%).
