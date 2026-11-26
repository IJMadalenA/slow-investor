# 09 — Puente de señal Kronos

Estado: brief, pendiente de aprobación. No se escribe código de integración hasta que el estudio pase el gate.
Fecha: 2026-11-26

## 1. Objetivo

Medir si una señal mecánica extraída de los vectores de Kronos tiene ventaja operativa suficiente para sustituir al Tribunal como **único motor primario de entrada**. El estudio se hace sobre backtest walk-forward, no sobre la producción shadow: las predicciones persistidas en producción solo existen desde noviembre de 2026 y no alcanzan potencia.

La pregunta no es "¿acierta la dirección?". Es "¿el trade simulado con esta señal gana dinero después de costes, y sobrevive fuera de muestra?".

## 2. Hipótesis pre-registradas

| ID | Hipótesis |
|----|-----------|
| K1 | `P(up_20d) ≥ 0.55` selecciona entradas con expectancy neta positiva |
| K2 | Añadir `E[ret_20d] ≥ 0%` mejora la expectancy frente a K1 sola |
| K3 | La ventaja sobrevive con las dos geometrías (TP 1.5R y 3R) y con el haircut de 0.15R |
| K4 | La ventaja no se concentra en una fecha, un sector ni un subperiodo |
| K0 | Control: la misma simulación sin filtro (todas las anclas) tiene expectancy ≤ 0 |

K1 es la celda primaria, fijada antes de mirar resultados: reproduce el criterio que el propio plan de Kronos ya declaró como validación (>55% a 10d, >50% a 20d). Las demás celdas de la rejilla son robustez, no descubrimiento.

## 3. Señal

Para cada ancla `t` con un forecast válido:

```
p_up_20  = fracción de paths con close(20) > base_close
e_ret_20 = media(close(20) / base_close - 1) sobre los paths
```

- **S1 (primaria):** `p_up_20 ≥ θ` y `e_ret_20 ≥ γ`.
- **S2 (variante):** `p_up_10 ≥ θ10`, sin condición de retorno.
- Rejilla pre-registrada: `θ ∈ {0.50, 0.55, 0.60}`, `γ ∈ {0.00, 0.01, 0.02}`, `θ10 ∈ {0.50, 0.55, 0.60}` → 12 contrastes.
- La señal **no** puede usar `realized_*`, `evaluated_at`, precios posteriores al ancla ni el resultado de la simulación.

## 4. Fuente de predicciones

La shadow de producción no sirve para el estudio: pocas semanas. Se generan predicciones históricas walk-forward con el motor GPU existente:

1. Extender `kronos_backtest` con `--persist`: por cada ancla, además de agregar aciertos, guarda el forecast en `KronosForecast` con `generated_for="backtest"`, `forecast_date=ancla`, `base_date/base_close` reales, `paths`, `p_up_5/10/20` y `expected_close_20d`.
2. `kronos_accuracy_report` excluye `generated_for="backtest"` para no inflar la precisión de producción.
3. El estudio lee los forecasts persistidos; no vuelve a invocar la GPU.
4. Idempotencia: `(company, forecast_date, model)` ya es único; re-correr no duplica.

Ventana: toda la historia disponible de `DailyPrice` con `lookback + 20` barras por empresa. Anclas: `--windows 8 --cap 120` → hasta 960 forecasts sobre ~3 años.

**Anti-lookahead del forecast:** el engine recibe barras hasta `t` inclusive. El ancla se elige solo si existen 20 sesiones posteriores para evaluar; esas sesiones **no** entran en la predicción.

## 5. Simulación del trade

| Elemento | Regla |
|----------|-------|
| Entrada | cierre de la sesión `t+1` (el cierre de `t` ya es conocido al predecir; entrar en `t` sería lookahead de ejecución) |
| Stop | `entry − 2×ATR(14)` calculado con barras ≤ `t` |
| TP base | `entry + 1.5 × distancia al stop` (3×ATR) |
| TP alterno | `entry + 3 × distancia al stop` (6×ATR) |
| Time stop | 60 sesiones |
| Empate en la misma vela | SL primero (conservador, igual que H4) |
| Coste | haircut fijo de 0.15R por trade |
| Tamaño | 1 unidad de riesgo por trade, sin compounding |

No se optimiza nada: la geometría sale de H4 y se usa como unidad de medida.

## 6. Universo y sesgos

- Universo: toda empresa con `lookback + 20` barras y ATR calculable; sin filtrar por retorno futuro.
- **Supervivencia declarada:** el universo es la tabla `Company` actual; las empresas desaparecidas no están. El sesgo se reporta y limita la conclusión, no se corrige con proxies.
- Precios ajustados por splits/dividendos según el proveedor; una revisión retroactiva del ajuste es un riesgo documentado.
- Sectores: se reporta la concentración por `Company.sector`; si un sector explica >40% de los trades filtrados, la conclusión es condicional.

## 7. Inferencia

- Split cronológico 60/40 con **embargo de 30 sesiones** entre train y test.
- θ y γ son fijos (pre-registrados); no se ajustan en train. El split sirve para confirmar OOS, no para elegir.
- Clustering por **fecha de entrada**: varios tickers el mismo día comparten régimen.
- Block bootstrap por fecha, 1,000 remuestreos, IC 95% de la diferencia contra el control sin filtro.
- Benjamini-Hochberg al 10% sobre los 12 contrastes + permutación dentro de bloques de fecha.
- Se reportan `n_trades`, `n_dates`, peso de la fecha dominante y racha máxima de pérdidas.

## 8. Criterios de aceptación

Todos obligatorios. Si la celda primaria falla, no se promociona ninguna otra celda: una celda de la rejilla que "gana" es una hipótesis nueva, no un hallazgo.

| # | Criterio | Umbral |
|---|----------|--------|
| 1 | Trades filtrados en test | ≥ 120 |
| 2 | Fechas distintas en test | ≥ 30 |
| 3 | Win rate del set filtrado | ≥ 45% |
| 4 | Expectancy neta (haircut 0.15R) | ≥ +0.25R |
| 5 | Diferencia vs control sin filtro | ≥ +0.25R, IC 95% inferior > 0 |
| 6 | Ambas geometrías (1.5R y 3R) | positivas |
| 7 | Tasa de rechazo de la señal | entre 20% y 60% |
| 8 | Racha máxima de pérdidas | ≤ 8 |
| 9 | Peso de la fecha dominante | ≤ 20% del total |
| 10 | FDR + permutación | ≤ 10% y p ≤ 0.05 |
| 11 | Mitades del test y subperiodos | ambas > 0 y ≥ 2/3 |

Comparación de referencia: el Tribunal operado rindió 29.55% de win rate y −0.12R. El control sin filtro es la comparación primaria; el Tribunal es contexto histórico, no el benchmark estadístico.

## 9. Gate de datos (Fase 0)

Antes de simular:

- ≥ 300 anclas con forecast persistido.
- ≥ 60 fechas de ancla distintas.
- Cobertura de barras ≥ 95% en la ventana de simulación.
- Motor GPU sano (`/ready` 200) y `KRONOS_PRED_LEN = 20`.

Si falla, se detiene y se reporta, igual que H5. No se escribe la simulación.

## 10. Fases

| Fase | Trabajo | Verificación |
|------|---------|--------------|
| 0 | `--persist` en backtest + ejecución histórica | conteo de forecasts, fechas y cobertura |
| 1 | Simulador y control | test de no-lookahead: mover el ancla +1 sesión cambia la entrada y no el pasado |
| 2 | Estudio (rejilla, split, bootstrap) | reproducible: dos corridas, misma salida |
| 3 | Decisión | solo con los 11 criterios; sin retuning |

## 11. Entregables

| Pieza | Archivo |
|-------|---------|
| Persistencia histórica | `apps/market/management/commands/kronos_backtest.py` (`--persist`) |
| Simulador y estudio | `apps/tactics/services/kronos_signal_study.py` |
| Comando | `apps/tactics/management/commands/kronos_signal_study.py` (`--from`, `--to`, `--save`) |
| Tests | `tests/test_kronos_signal_study.py` |
| Informe | `docs/refactor/baselines/YYYY-MM-DD-k9.md` |

## 12. Fuera de alcance

- Integrar la señal en `generate_blueprint`, en el sizing o en la cadena de órdenes.
- Retirar el Tribunal del código: su deprecación es una decisión de producto; la ejecución es un plan aparte que solo existe si el estudio pasa.
- Ensemble Tribunal + Kronos, meta-labeling, short, apalancamiento.
- Cambiar stops, heat, compuerta del Juez o sizing.
- Optimizar θ/γ sobre el test.

## 13. Criterio de muerte

Si la celda primaria no cumple los 11 criterios:

- La línea Kronos como motor primario se cierra.
- El Tribunal permanece deprecado: no se reabre por descarte.
- El siguiente generador se propone con su propio brief y su propio gate; no se prueban umbrales nuevos sobre los mismos datos.

## 14. Riesgos

| Riesgo | Mitigación |
|--------|------------|
| Sesgo de supervivencia del universo actual | Se declara; conclusión condicionada, no corregida con proxies |
| Ajuste retroactivo de precios | Se documenta; el haircut 0.15R absorbe parte del error |
| Kronos entrenado hasta 2025: 2026 es OOS real | Ventaja: el test es genuinamente fuera de muestra |
| Rejilla de 12 celdas = pesca de significancia | Celda primaria fijada; BH y permutación; una celda que gana sola no se promociona |
| GPU caída a mitad del backfill | Idempotencia por `(company, forecast_date, model)`; reanudar sin duplicar |
| Coste de cómputo | ~960 inferencias; una corrida única de 1–2 h en la GPU |
| Fechas insuficientes otra vez | Gate de Fase 0 antes de simular |
