# H5 — Régimen y timing de entrada

Estado: **brief de diseño**, pendiente de aprobación. No toca producción, no cambia señales, no opera.

Antecede: `02-decision.md` (cierre H4). La señal BUY del Tribunal pierde de forma estructural: 29.55% de acierto y −0.12R. El filtro de valoración no roba alpha. Queda una sola pregunta recuperable: **¿existe un estado de mercado o una condición de entrada que separe los BUY que funcionan de los que no?**

## 0. Tesis y no-objetivos

- Esto es un **filtro**, no un generador de señal. No se inventan entradas nuevas.
- No se toca Fair Value, stops, sizing, heat ni compuerta B.
- No se optimiza la geometría: H4 la cerró.
- Si ningún vector pasa el criterio de aceptación, la conclusión es que la señal no es recuperable con régimen/timing y la siguiente línea es **reemplazar el generador** (Kronos u otra fuente), no seguir ajustando.

## 1. Unidad de análisis y etiquetas

**Unidad:** veredicto BUY (`company`, `vdate`), con `vdate = verdict.created_at.date()`.

**Cohorte:** todos los BUY con al menos 30 sesiones posteriores. Referencia: 446 en los 90 días de la línea base. Se extiende al histórico completo si el backfill lo permite (objetivo ≥ 300; si no se alcanza, el estudio se declara sin potencia y no se abre compuerta).

**Ejecución constante:** la compuerta solo decide *qué veredictos se operan*. La entrada se simula igual para la cohorte base y la filtrada:

- entrada = cierre de la primera sesión posterior a `vdate`;
- geometría primaria = SL 2×ATR(14), TP 1.5R, SL primero en empate intrabar, time-stop 60 sesiones;
- geometría secundaria = mismo SL, TP 3R (robustez, no selección).

**Etiquetas:**

| Etiqueta | Definición |
|----------|------------|
| `win` | TP tocado antes que SL |
| `R_base` | `(exit − entry) / (2×ATR)` con la geometría primaria |
| `ret_15`, `ret_30` | cierre(h) / entry − 1, en % |
| `mfe_30`, `mae_30` | máximo/mínimo del high/low en 30 sesiones, en % |

## 2. Vectores de régimen pre-registrados

Ningún vector entra al estudio si su serie point-in-time no cubre ≥ 95% de las sesiones de la ventana. Sin datos, no hay hipótesis.

| # | Vector | Serie | Estado (definición fija) | Por qué |
|---|--------|-------|--------------------------|---------|
| R1 | Volatilidad realizada | SPY, 20 sesiones | tercil alto vs bajo (corte calculado **solo en train**) | La señal value pierde más cuando la vol se expande |
| R2 | Estructura a plazo de vol | ^VIX / ^VIX3M | contango (≤1.0) vs backwardation (>1.0) | Backwardation = estrés agudo; el mercado castiga todo |
| R3 | Tendencia de mercado | SPY vs MA200 y pendiente MA50 | alcista (close>MA200 y MA50 sube) vs resto | Comprar valor en tendencia bajista es comprar cuchillos |
| R4 | Amplitud | universo local: % sobre MA50 y % en máximo de 20d | fuerte (≥55% sobre MA50) vs débil (≤40%) | Un BUY en mercado estrecho tiene menos probabilidad |
| R5 | Dispersión | desviación cross-sectional de retornos 20d | alta vs baja (terciles de train) | Alta dispersión = régimen de stock-picking |
| R6 | Apetito de riesgo crediticio | HYG/TLT, cambio 20d | risk-on (>0) vs risk-off (≤0) | Proxy de crédito sin revisiones de FRED |
| R7 | Apetito cripto (opcional) | BTC-USD vs MA200 | alcista vs no | Solo si se ingesta; segunda pasada, no bloquea |
| R8 | Liquidez de stablecoins (opcional) | DefiLlama, cambio 30d | expansión vs contracción | Solo si se ingesta; proxy de liquidez global, no de equities |

**Excluidos explícitamente:**

- **Funding rate de perpetuos**: no existe equivalente en equities; usarlo como proxy de apetito exige datos de exchanges y añade una capa de interpretación. Fuera de esta línea.
- **Libro L2**: el sistema decide a cierre diario y no tiene feed L2. Es una herramienta de ejecución intradía, no un filtro de régimen. Engañoso incluirlo.
- **Indicadores "mágicos"** (RSI de mercado, MACD, cruces): no se admiten como régimen. Solo los seis vectores de la tabla, más los dos opcionales.

**Point-in-time:** todo vector se calcula con observaciones cuyo timestamp ≤ cierre de `vdate`. Los cortes de terciles se calculan en train y se congelan para test. Prohibido recalcular cortes con test.

## 3. Timing de entrada (nivel empresa)

Tres features medidos en `vdate`, mismos cortes congelados:

| # | Feature | Estado | Hipótesis |
|---|---------|--------|-----------|
| T1 | distancia al máximo de 20d | ≤ −5% (pullback) vs > −2% (extendido) | El Tribunal compra techos |
| T2 | retorno 5d | ≤ −3% vs ≥ +3% | Entrar tras 5 días de subida es peor |
| T3 | RSI(14) | ≤ 35 vs ≥ 65 | Sobrecompra = techo |

Cada feature se prueba **sola** y **de forma incremental** sobre el mejor vector de régimen. Si el timing no aporta sobre régimen, no se implementa.

## 4. Metodología de aislamiento y retest

1. **Split cronológico:** train = primeros 60% de la cohorte; test = últimos 40%. **Embargo de 30 sesiones** entre ambos (se descartan los veredictos del hueco) para que las ventanas de 30 sesiones no se solapen.
2. **Selección solo en train:** qué estado y qué vector. Nada se elige mirando test.
3. **Aplicación congelada:** cortes y reglas de train se aplican tal cual a test.
4. **Clustering por fecha:** todos los veredictos del mismo día comparten régimen. La unidad efectiva es el **día**, no el veredicto. Se reporta `n_dias` y se usa **bootstrap por bloques de fecha** (1.000 remuestras) para los intervalos de confianza. Un IC que ignora el clustering es propaganda.
5. **Múltiples hipótesis:** 6 vectores + 3 timing = 9 familias, 2 estados cada una = 18 contrastes. Benjamini-Hochberg con FDR 10% sobre los 18; además, test de permutación (1.000 barajados de la etiqueta dentro de bloques de fecha) para el finalista.
6. **Robustez obligatoria del finalista:**
   - mejora en las dos mitades del test;
   - mejora con las dos geometrías (1.5R y 3R);
   - mejora en ≥ 2 de 3 sub-periodos iguales;
   - sin dependencia de un solo día (ver criterio 8).
7. **Sin re-selección:** si el finalista falla en test, se declara fallido. No se prueba otro umbral, no se cambia el estado, no se reordenan las hipótesis.

## 5. Criterio de aceptación (innegociable)

Una compuerta solo se implementa si **todo** lo siguiente se cumple en test out-of-sample:

| # | Criterio | Umbral |
|---|----------|--------|
| 1 | Operaciones filtradas | ≥ 60 |
| 2 | Días distintos con operación | ≥ 15 |
| 3 | Win rate | ≥ 45% (base: 29.55%) |
| 4 | Expectancy neta | ≥ +0.25R después de 0.15R de coste |
| 5 | IC 95% bootstrap por fecha de la expectancy | límite inferior > 0 |
| 6 | Total R vs base | mayor, no solo mejor ratio |
| 7 | Racha máxima de pérdidas | ≤ 8 |
| 8 | Concentración | ningún día > 20% de las operaciones filtradas |
| 9 | Tasa de rechazo | entre 20% y 60% de los BUY |
| 10 | Robustez | ambas geometrías y ≥ 2/3 sub-periodos |
| 11 | Significancia | FDR ≤ 10% y permutación p ≤ 0.05 |

Si falla un solo criterio, **no hay compuerta**. Se documenta el fallo con sus números y se cierra la línea.

## 6. Datos requeridos

| Dato | Estado | Acción |
|------|--------|--------|
| Precios de la cohorte | Parcial: ingesta bajo demanda | `backfill_daily_prices --years 2` sobre los tickers de la cohorte |
| SPY, QQQ, IWM, TLT, HYG, UUP | No ingeridos | Nueva serie de mercado vía OpenBB (misma cadena que `prices.py`) |
| ^VIX, ^VIX3M | No ingeridos | Ídem |
| BTC-USD | No ingerido | Opcional, fase 2 |
| Stablecoin supply | No ingerido | Opcional, fase 2 (DefiLlama) |

Modelo nuevo `MarketSeries` (`source`, `symbol`, `trade_date`, `value`) para series exógenas. No se mezclan con `DailyPrice` ni con el universo de `Company`: un índice no es una empresa.

**Ventaja de usar instrumentos negociados (SPY, HYG, TLT, UUP) en lugar de series macro de FRED:** no hay revisiones. Las series macro revisadas introducen lookahead silencioso; las cotizaciones no.

## 7. Entregables

1. `apps/tactics/services/regime_study.py`: features point-in-time, etiquetas, split con embargo, bootstrap por fecha, FDR y criterios de aceptación. Solo lectura.
2. `manage.py regime_study --days N --save`: informe Markdown en `docs/refactor/baselines/YYYY-MM-DD-h5.md`.
3. `tests/test_regime_study.py`:
   - una feature en `t` no lee la barra `t+1` (test anti-lookahead);
   - el embargo elimina las ventanas solapadas;
   - el bootstrap por fecha no subestima el IC con filas duplicadas;
   - la función de aceptación rechaza una mejora que no pasa un umbral.
4. Aprobación firmada al final de este documento antes de escribir una compuerta en producción.

## 8. Fases

| Fase | Contenido | Gate |
|------|-----------|------|
| 0 | Backfill de precios + ingesta de series de régimen | cobertura ≥95% |
| 1 | Features y etiquetas point-in-time | test anti-lookahead |
| 2 | Estudio train/test, FDR, bootstrap | informe firmado |
| 3 | Decisión: implementar compuerta o cerrar la línea | criterios §5 |

La fase 0 es la que puede matar el estudio: si no hay cobertura histórica, no hay régimen que medir.

## 9. Riesgos

| Riesgo | Mitigación |
|--------|------------|
| 90 días pueden contener un solo régimen (sin contraste) | Reportar `n_dias` por estado; si un estado tiene <15 días, no se evalúa |
| Veredictos del mismo día correlacionados | Bootstrap por bloques de fecha, no por veredicto |
| 18 contrastes → falso positivo | FDR 10% + permutación + test congelado |
| La compuerta se confunde con el filtro de valoración | Medir incremental: valoración sola vs valoración + régimen |
| Régimen y timing miden lo mismo | Exigir mejora incremental del timing sobre el régimen |
| Series macro revisadas | Solo instrumentos negociados; nada de FRED en la primera pasada |
| La compuerta deja el sistema sin operar | Tasa de rechazo máxima 60% y mínimo 60 trades OOS |

## 10. Definición de fracaso

Si ningún vector cumple §5, el resultado no es "seguir probando": es la evidencia de que el generador de señal no tiene edge recuperable con información de régimen. En ese caso la línea H5 se cierra y la siguiente decisión es reemplazar el generador (H6), no añadir más filtros.

Firmado: pendiente.
