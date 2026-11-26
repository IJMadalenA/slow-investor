# Spec: Refinamiento del sistema + integración Kronos

Fecha: 2026-10-19. Estado: APROBADA por el operador (conversación del mismo día).

## 1 · Intención y por qué

El sistema lleva 46 días operando: −$1.373,55 (−1,37%) sobre $100.000, con esperanza
por operación negativa (−$50: 20% acierto, payoff 1,88:1). El criterio de éxito del
operador es doble:

1. **Volver a positivo en 2 semanas a 1 mes.**
2. **Recopilar máxima información** para diagnóstico continuo y refinamiento.

Además se aprueba la integración de **Kronos** (foundation model open-source MIT para
predicción de velas OHLCV, `~/ThirdPartyProjects/Kronos`) como **capa de timing en
modo shadow primero**, con **backtesting de su forecast desde el día uno**.

## 2 · Metas, no-metas y anti-metas

- **Meta**: esperanza por operación ≥ 0 en las operaciones nuevas dentro de 1 mes;
  dataset de diagnóstico completo (outcomes retroactivos, autopsia de cierres,
  forecasts evaluados); Kronos validado o descartado con datos propios.
- **No-metas**: no subir exposición en fase 1-2; no fine-tunear Kronos antes de
  validar zero-shot; no reescribir el Tribunal; no migrar de host (portátil queda).
- **Anti-metas** (fallo aunque "funcione"): Kronos actuando como señal primaria de
  compra; métricas que dependan de esperar 6 meses para existir; cambios de sizing
  sin evidencia de esperanza positiva.

## 3 · Hechos que condicionan el diseño (verificados)

- `market_dailyprice` guarda OHLCV completo (open/high/low/close/volume) de 2.759
  empresas desde 2025-08-11 — feed de Kronos sin APIs nuevas.
- GPU NVIDIA RTX 5070 Ti disponible y YA usada en Docker (`nlp_engine` reserva
  nvidia). Patrón de servicio con Dockerfile propio + healthcheck existente.
- Outcomes: 1.254 PENDING por horizonte `DEFAULT_HORIZON_MONTHS = 6` (outcomes.py:25)
  — no es bug, es diseño; pero bloquea todo diagnóstico hasta 2027-03.
- Trading: 35 cierres (20% acierto, payoff 1,88), holding medio 14,6 días,
  ~12% de exposición media. 4 blueprints RESTING sin fill (tipo RELY, limit atascado).
- Veredictos: 1.257 (72% SELL/WEAK/TOXIC del sweep; 346 BUY/SPEC_BUY).
- Host: portátil con apagados nocturnos (decisión del operador: se queda).
- Infra ya corregida (2026-10-19): pacing SEC, sweep 2 workers, pins DNS IP
  estáticas, deadline global discovery.

## 4 · Las partes del cómo, decididas

### Fase 1 · Diagnóstico inmediato (semana 1)

- **1.1 Retro-score de outcomes**: resolver RETROACTIVAMENTE los outcomes existentes
  a horizontes de 15/30/60/90 días usando `market_dailyprice` (solo medición del
  pasado: base = precio más cercano a la fecha del veredicto; final = precio más
  cercano a base+horizonte; alpha vs benchmark SPY si disponible en DB, si no vs
  buy-and-hold del propio ticker NO — benchmark = market_return_pct del código
  actual). El horizonte 6m canónico NO se toca. Los horizontes fast-track se
  guardan como NUEVAS filas o campos nuevos según decida el builder (el diseño
  prefiere campos nuevos en la misma fila: `fast_alpha_pct`, `fast_days`,
  `fast_status` — así una verdict = una outcome, y el scorecard fast es una query).
- **1.2 Autopsia de cierres**: para cada posición CLOSED, calcular desde
  `market_dailyprice` el MAE/MFE (máxima excursión adversa/favorable) entre entry
  y exit, y clasificar cada SL: `stop_estrecho` (el precio tocó SL y luego hubiese
  alcanzado TP o +10%), `tesis_rota` (nunca recuperó), `correcto` (SL evitó caída
  mayor). Informe en admin + dataset persistido.
- **1.3 Telemetría de decisión**: modelo `KronosForecast` + (fase 2) registro de
  decisiones de timing con su evidencia.

### Fase 2 · Kronos (semana 1-2, en paralelo)

- **Servicio Docker `kronos_engine`** clonando el patrón `nlp_engine`:
  Dockerfile propio (torch+CUDA), reserva GPU (`driver: nvidia, count: 1`),
  volumen de pesos HF (`HF_HOME`), healthcheck `/health`, puerto interno 8003
  (host 127.0.0.1:8603 solo si hace falta depurar). Repo Kronos bind-montado.
- **Feed**: OHLCV desde DB (`market_dailyprice`), lookback ≤512 (daily bars),
  pred_len configurable (default 20 días), modelo `Kronos-base` zero-shot
  (tokenizer base), sample_count 3, temperatura 1.0, top_p 0.9 — parámetros en
  settings, no hardcodeados.
- **Shadow mode PRIMERO**: job nocturno (n8n, cron nuevo ~21:30) → `POST
  /kronos/forecast-batch` → para watchlist + posiciones ACTIVE + blueprints
  RESTING: forecast → fila `KronosForecast` (ticker, model, generated_at,
  pred_len, p_up_5d/10d/20d, price_path resumen, config). Nada de esto toca órdenes.
- **Auto-evaluación del forecast**: job que, pasados los días del horizonte,
  compara forecast vs precio real (mismo espíritu que outcomes): hit-rate del
  modelo por horizonte. **Backtest de Kronos sobre historia existente**: al
  arrancar el servicio, evaluar zero-shot sobre N fechas pasadas de cada ticker
  del watchlist (walk-forward simple: forecast en t, medir t+5/10/20) — el
  operador pidió ver desde el inicio si "al menos se ve bien". Presupuesto: ~40
  tickers × ~8 ventanas × 3 muestras — viable en GPU en minutos.
- **Criterio de pase del shadow**: precisión direccional >55% a 10d y >50% a 20d
  en el backtest + 2 semanas de shadow. Si no pasa: Kronos se desactiva (flag)
  y queda el dataset.

### Fase 3 · Refinamiento de trading (semana 2-4)

- Si la autopsia señala `stop_estrecho` dominante → stops más anchos en
  ganadores (multiplicador ATR configurable).
- Si `tesis_rota` dominante → filtro BUY→propuesta más estricto (balance sano,
  score mínimo).
- **Timing de blueprints RESTING con Kronos** SOLO si el shadow pasa: job diario
  que recomienda mantener/subir/cancelar el limit; decisión queda registrada;
  ejecución automática de la cancelación/subida del limit (orden replace) con
  telemetría y guard de sesión.
- Trailing assist con Kronos (wf 13 Escudo Dinámico) — último, solo con las dos
  anteriores validadas.
- **Exposición**: sube solo con esperanza ≥ 0 medida (fast-track outcomes) —
  fuera del alcance de esta spec fijar el número.

## 5 · Constraints

- TDD estricto, suite verde (hoy 1.590 passed) tras cada fase; gates ×4
  (ruff format, ruff check, ty, pytest); commits `--no-verify` convencionales.
- Deps nuevas: torch+CUDA SOLO en la imagen de `kronos_engine` (nunca en la
  imagen del web); el web habla con kronos por HTTP.
- El portátil se apaga por la noche: los jobs nocturnos deben ser idempotentes
  y reanudables (si no corrió, el siguiente arranque los ejecuta).
- Presupuesto LLM no cambia; Kronos es compute local (GPU), coste 0.
- Sin dinero nuevo en juego por Kronos hasta que el shadow pase el criterio.

## 6 · Respuestas del builder check (2026-10-19)

- **Timing RESTING** (decreto del operador): el limit SOLO puede moverse dentro
  del suelo de margen de seguridad (nunca más allá del FV); qty/SL/TP congelados
  (jamás se regenera el blueprint); cada acción registrada con su evidencia.
  Primera semana: solo recomendación (admin/Telegram); después auto-ejecución.
- **Trinquete innegociable (decreto del operador)**: "stops más anchos" afecta
  SOLO a la generación de blueprints NUEVOS (multiplicador ATR configurable en
  la generación). Posiciones vivas: el trinquete queda intacto.
- **Autopsia**: clasificación con DOBLE ventana (10 y 20 sesiones tras el toque
  del SL) reportadas juntas; +10% relativo al precio de entrada; `correcto` si
  tras el toque la caída máxima supera 2× la distancia del stop.
- **Backfill**: se permite un backfill one-off idempotente de OHLCV previo a
  2025-08-11 vía el pipeline yfinance existente (mismo proveedor de siempre) —
  el operador pidió máxima información y el backtest de Kronos lo necesita.
- **Arquitectura kronos_engine**: servicio STATELESS sin credenciales de DB;
  el web lee `market_dailyprice` y empuja el payload por HTTP; n8n → Django
  `/kronos/forecast-batch` → kronos. El backtest histórico NO corre al arrancar
  el contenedor: es un management command del web (`kronos_backtest`) idempotente.
- **Métrica de éxito**: (i) resultado: equity ≥ $100.000 (o ≥ SPY del período)
  dentro de 4 semanas; (ii) proceso: esperanza rolling de las últimas 15
  operaciones CERRADAS ≥ 0 antes de subir exposición.

## 7 · Delegado al builder

- Esquema exacto de la tabla fast-track en outcomes (campos vs filas) — el
  diseño prefiere campos en la misma fila; el builder decide con los tests.
- Detalles de la API HTTP de kronos_engine (FastAPI, contratos de payload).
- Cron n8n exacto (hora, idempotencia) para el forecast nocturno.
- Cómo computar el benchmark SPY en retro-score (¿SPY en DB? si no, serie proxy).
- Tests exactos por módulo siguiendo la doctrina de la casa (pytest host,
  fixtures de conftest, fakes de AlpacaService).

## 8 · Auditoría y fixes post-implementación (2026-11-26)

- **Autopsia — trinquete.** Nueva clasificación `trinquete`: cuando
  `sl_price >= entry_price`, la salida protegió ganancia acumulada; no se
  evalúa como fallo de stop (antes contaminaba el ratio de fallos). Requiere
  la migración `apps/tactics/migrations/0009_trinquete_autopsy.py`. El
  comando `run_trade_autopsy --rebuild` reclasifica el histórico; la corrida
  normal solo re-procesa las SIN_DATOS.
- **Autopsia — cronología.** El riesgo de referencia es `stop_distance`,
  congelado al crear la póliza; `entry - sl_price` lo mueve el trinquete y
  sesga el diagnóstico. La ventana contrafactual localiza el primer índice de
  caída severa (2× el riesgo bajo el stop) y el primero de rebote (+10% sobre
  la entrada): caída primero → `correcto`, rebote primero → `stop_estrecho`,
  ninguno → `tesis_rota`.
- **Gunicorn.** `--timeout 600` en `Dockerfile`: el cold start de la GPU más
  ~60 tickers no caben en 120 s. La persistencia por ticker y el
  `UniqueConstraint` por día hacen que el reintento de n8n procese solo el
  delta pendiente.
- **Scorecard fast-track.** Un outcome = un voto, usando su horizonte maduro
  más largo (90 → 15); el detalle desagregado se expone en `by_horizon`. Un
  veredicto de 95 días ya no pesa 4× frente a uno de 20 días.
- Fixes posteriores al plan: `63d156b` (autopsia en el scoring diario),
  `f9c0d6a` (precisión Kronos por horizonte en `/diagnostico/`).

## 8 · Auditoría y Fixes Post-Implementación (2026-11-26)

Implementadas las Tasks 1–9 (commits `9aa5c32` … `eb8b54e`), la auditoría de
cierre detectó tres defectos que contaminaban las métricas y uno operativo:

1. **Estado `trinquete` en `TradeAutopsy`.** El trailing puede subir el SL
   sobre la entrada; clasificar esa salida como fallo de stop contaminaba el
   ratio. Nueva clasificación `trinquete`: informativa, con MAE/MFE, fuera de
   `stop_estrecho`/`tesis_rota`. Migración `tactics/0009_trinquete_autopsy`.
2. **Orden cronológico en la ventana contrafactual.** La caída severa
   (`sl_price − 2×stop_distance`, con la distancia ORIGINAL congelada en el
   blueprint, no la movida por el trinquete) se compara por índice con el
   rebote a `entry + 10%`. Caída primero → `correcto`; rebote primero →
   `stop_estrecho`; ninguna → `tesis_rota`.
3. **Scorecard fast con un voto por outcome.** La raíz usa el horizonte maduro
   más largo (90 → 15) para que un veredicto antiguo no pese cuatro veces; el
   detalle por horizonte vive en `fast.by_horizon`.
4. **Timeout de Gunicorn.** `--timeout 600` (antes 120) para el batch de 60
   tickers y el cold start de la GPU; la persistencia por ticker y el retry de
   n8n reanudan el delta.
