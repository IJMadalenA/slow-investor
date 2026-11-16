# Auditoría Fase 2b — medición defendible

Fecha: 2026-11-16. Alcance: cierre de Fase 2 + Fase 2b (adj_close,
earnings, sector y paridad). Repo: `/home/ijmadalena/MyProjects/slow_investor`.

## Veredicto

**SHIP CON NOTAS como medición. NO SHIP para capital.**

La medición ya es total-return (aproximado), el gate y el sizing vivo están
alineados con el simulador, y el shadow tiene 49 trades cerrados. La v2 sigue
sin batir a SPY: test 2026 con alpha -12,36 pp y shadow con mediana -2,31 pp.
No se descongela.

## Evidencia

- `uv run pytest -q`: **1.671 passed**.
- `uv run ruff check --no-cache .`: limpio.
- `uv run ty check`: limpio.
- Alpaca paper: solo TTC 32 sh y su OCO. Cero compras abiertas.
- `TACTICAL_BUY_PAUSED=true` en `.env`; default `True` en settings.
- Base de datos: 0 blueprints `order_status=PLACED`.
- `adj_close`: 3.618.798 de 3.618.800 filas (100%).

## Qué se cerró en Fase 2b

| Brecha | Resolución |
|---|---|
| `adj_close` vacío | Backfill total-return desde `DividendPayment`: 3.618.800 filas, cobertura 100%. Aproximación: dividendos disponibles, no ajuste oficial. |
| Sin calendario de earnings | `EarningsEvent` + yfinance: 7.030 eventos en 294 empresas; fallback `Filing` ±7d para el resto. |
| Sector vacío | Backfill FMP/SIC para el top líquido: 79% del top-300 con sector. Cap 25% activo en backtest para sectores conocidos. |
| Umbral vivo ≠ backtest | `V2_SCORE_MIN=40`, mismo umbral elegido por el backtest (menor dentro de 1 pp del mejor alpha). |
| Sizing vivo ≠ simulado | v2: riesgo 0,50%, ATR 2,75, RR 2,0 con TP capado en fair value, cap 10% por posición y gross 50%. |
| Salidas del shadow | Stop, TP, trailing y time stop alineados; la entrada sigue siendo open simulado vs LIMIT 0,5×ATR vivo. |
| Trazabilidad | `TradeBlueprint.strategy_version`, `ShadowTrade` con señal, score, snapshot y alpha SPY. |

## Resultado del backtest

| Periodo | Retorno | Alpha SPY | Max DD | PF | Win rate | Trades | Alpha mediano/trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10 a 2024-12 | +16,45% | -20,71 pp | -4,67% | 2,71 | 65,9% | 91 | -0,05 pp |
| Validación 2025 | +8,92% | -7,72 pp | -3,31% | 1,91 | 61,8% | 76 | +1,30 pp |
| Test 2026 | -1,74% | -12,36 pp | -5,45% | 0,89 | 48,8% | 80 | -0,91 pp |

La cartera no supera a SPY en ningún periodo. Parte del gap es estructural
(50% de gross vs SPY 100%), pero el test sigue negativo y el PF monetario cae
por debajo de 1.

## Resultado del shadow

- 482 señales; **66 aprobadas** (13,7%); 53 shadows creados; 49 cerrados.
- Alpha: media +1,82 pp, mediana -2,31 pp, IC 95% [-4,52; +3,33].
- Hit rate 46,9%; PF 1,16.
- La media depende de pocos ganadores; la mediana y el IC no muestran ventaja.

## Limitaciones residuales

1. `adj_close` es total-return aproximado desde dividendos, no el ajuste
   oficial del proveedor. Si faltan dividendos, el retorno queda corto.
2. Sector conocido en 79% del top-300; el 21% restante no tiene cap. No es un
   cap universal.
3. Earnings reales en 294 empresas; el resto usa proxy `Filing`. No cubre todo
   el universo.
4. Sesgo de supervivencia: universo = empresas con precios en DB.
5. Cierre forzado a fin de periodo (`exit_kind=TIME`) en backtest.
6. El backtest usa factores cuantitativos, no señales LLM; mide score, sizing
   y salidas, no la calidad del Tribunal.
7. Entrada simulada al open; el vivo usa LIMIT 0,5×ATR. La paridad de salidas
   está alineada, la de entrada no.
8. `TACTICAL_STRATEGY_VERSION` sigue en `v1`; para operar v2 hay que cambiarlo
   explícitamente.
9. `split_factor` existe pero no se escribe ni se lee; campo muerto.

## Decisión

1. Mantener compras congeladas.
2. Citar la Fase 2 como **total-return aproximado**, no como ajuste oficial.
3. No capital hasta que la mediana de alpha sea positiva con IC 95% por encima
   de cero, en shadow y en el KPI de 63 sesiones.
4. El KPI v1 de 63 sesiones madura el 2026-11-19; es una revisión, no una
   autorización.
5. Si se quiere otra iteración cuantitativa, atacar primero el filtro de valor
   (mayor recorte y sin alpha en la muestra) y la entrada LIMIT vs open.

## Referencias

- `docs/alpha-first/backtest_v2.md` y `.json`
- `docs/alpha-first/shadow_v2.md` y `.json`
- `docs/superpowers/plans/2026-11-16-alpha-first-fase2b.md`
- `docs/superpowers/specs/2026-11-16-alpha-first-remediacion-design.md`
