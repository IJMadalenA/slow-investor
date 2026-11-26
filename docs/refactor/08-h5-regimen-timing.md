# Etapa H5 — Régimen y timing de entrada

Estado: **brief de diseño**, pendiente de aprobación. No toca producción, no envía órdenes, no cambia compuertas.

Antecede: `02-decision.md` (cierre H4, 2026-11-26). Informe: `baselines/2026-11-26-h4.md`.

## 0. Objetivo

Determinar si una compuerta de **régimen de mercado** y/o una condición de **timing de entrada** convierten la señal BUY del Tribunal en una señal con esperanza positiva, medida out-of-sample.

No objetivos:

- No se optimiza el Fair Value ni los stops (cerrado en H4).
- No se cambia el motor de sizing, heat ni la compuerta del Juez.
- No se toca producción durante el estudio.

## 1. Hechos que condicionan el diseño

| Dato | Disponibilidad | Fuente |
|------|----------------|--------|
| Precios OHLCV de acciones | Sí | `DailyPrice` vía OpenBB (yfinance primario) |
| Veredictos BUY y su fecha | Sí | `TribunalVerdict`, `VerdictOutcome` |
| Series de índices/ETFs (SPY, QQQ, IWM, TLT, HYG, UUP) | No ingeridas; OpenBB las sirve | `ingest_prices` / nuevo `MarketSeries` |
| VIX (índice CBOE) | No ingerido; OpenBB keyless | `MarketSeries` |
| BTC/ETH | No ingerido; OpenBB crypto | `MarketSeries`, opcional |
| Oferta de stablecoins | Sin conector; DefiLlama | **Fuera del primer pase** |
| Funding rate de perpetuos | Sin conector | **Excluido** |
| Libro L2 | Sin feed; Alpaca no lo expone | **Excluido** |

Consecuencia: el estudio se construye con series **negociadas** (ETFs e índices), no con macro revisada. Evita el lookahead por revisión de datos (FRED/ALFRED) y el coste de mantener vintages. Stablecoins, funding y L2 quedan fuera: no son datos de este sistema, son vocabulario de cripto, y un proxy inventado sería peor que no medir.

## 2. Cohort y etiquetas

- **Unidad**: veredicto BUY con fecha y empresa. Se usa **todo el histórico disponible** con precios, no solo los 446 de 90 días; mínimo 300 veredictos y 60 fechas distintas.
- **Ancla**: cierre de la sesión del veredicto (`anchor_close`).
- **Resultado primario** (30 sesiones posteriores):
  - `ret_30` = close(30) / anchor_close − 1.
  - `mfe_30`, `mae_30`.
  - `label_base`: primera salida con la geometría viva (SL 2×ATR, TP 1.5R) → `TP` / `SL` / `TIME`.
  - `label_3r`: idem con TP 3R, como control de robustez.
- **Etiqueta de toxicidad** (para el gate): `SL` con `label_base`.

Los veredictos del mismo día comparten régimen. Por eso el tamaño efectivo no es el número de veredictos sino el número de **fechas**: se reporta siempre `n_trades` y `n_dates`, y la inferencia agrupa por fecha.

## 3. Vectores de régimen (pre-registrados)

Todo indicador se calcula con datos ≤ la sesión anterior al veredicto. Un día de retraso es aceptable para un régimen que cambia despacio, y elimina cualquier ambigüedad intradía.

| ID | Vector | Proxy observable | Estado (regla fija) | Hipótesis |
|----|--------|------------------|---------------------|-----------|
| R1 | Volatilidad implícita | ^VIX | VIX > 20 vs ≤ 20 | El miedo alto precede reversiones y stops |
| R2 | Estructura a plazo del miedo | ^VIX vs ^VIX3M | backwardation (VIX ≥ VIX3M) vs contango | Backwardation = estrés agudo |
| R3 | Tendencia de mercado | SPY vs SMA200 | SPY > SMA200 vs ≤ | Comprar acciones en tendencia bajista es comprar techos |
| R4 | Amplitud | % del universo con close > SMA50 | ≥ 50% vs < 50% | La amplitud confirma o desmiente el índice |
| R5 | Dispersión | desviación estándar transversal de retornos 20d | tercil alto vs resto (corte fijado en train) | Alta dispersión = régimen de selección, no beta |
| R6 | Apetito de crédito | HYG/TLT, retorno 20d | > 0 vs ≤ 0 | El crédito lidera la renta variable |
| R7 | Dólar | UUP, retorno 20d | > 0 vs ≤ 0 | Dólar fuerte = condiciones financieras duras |
| R8 | Volatilidad realizada | SPY, desv. est. de retornos 20d | tercil alto vs resto (corte de train) | Confirmación del régimen de volatilidad |
| R9 | BTC (opcional) | BTC-USD vs SMA50 | > vs ≤ | Apetito de riesgo global; solo si se ingiere |

Rechazados de entrada: RSI de índice, MACD, cruces de medias múltiples, “indicadores mágicos” sin justificación económica. Cada vector tiene una razón causal escrita; si no la tiene, no entra.

Máximo **9 hipótesis de régimen**. Nada de barridos de umbrales: los cortes son fijos (20, 50%, 0) o percentiles calculados **solo en train** y aplicados tal cual a test.

## 4. Timing de entrada (nivel empresa)

Se evalúan cuatro condiciones, cada una como hipótesis separada y **dentro del régimen aceptado** (para medir valor incremental, no duplicar el efecto):

| ID | Condición | Regla fija | Hipótesis |
|----|-----------|------------|-----------|
| T1 | Extensión | close / máximo 20d − 1 ≤ −3% | No comprar el día de máximo local |
| T2 | Sobrecompra | RSI(14) ≤ 70 | Evitar entradas en sobrecompra |
| T3 | Impulso reciente | retorno 5d ≤ +8% | Evitar persecución de velas |
| T4 | Desvío de media | (close − SMA20) / ATR14 ≤ 2 | Evitar entradas estiradas |

Máximo **4 hipótesis de timing**. Total pre-registrado: 13. Se reportan todas, incluidas las que fallan.

## 5. Metodología de aislamiento y retest

### 5.1 Split temporal

- Ordenar los veredictos por fecha.
- **Train**: primeros 60%. **Test**: últimos 40%.
- **Embargo**: se descartan los veredictos de train cuya ventana de 30 sesiones cruce el inicio de test. Sin esto, el resultado de train contiene precios de test.

### 5.2 Selección sin minería

- La selección de qué vector y qué estado funcionan se hace **solo en train**.
- Los cortes por percentil se calculan en train y se congelan.
- En test no se ajusta nada: se aplica la regla congelada.
- Prohibido: elegir el umbral que maximiza el resultado; probar estados intermedios; cambiar la geometría de la etiqueta tras ver los resultados.

### 5.3 Inferencia con clustering

- Los veredictos del mismo día no son independientes. La unidad de remuestreo es la **fecha**.
- **Block bootstrap por fecha** (1.000 remuestras) para el intervalo de confianza del 95% de la diferencia de expectancy (gated − baseline).
- Se reporta `n_trades`, `n_dates`, y el % del resultado aportado por la fecha más grande (máximo permitido: 20%).

### 5.4 Multiplicidad

- 13 hipótesis pre-registradas → Benjamini-Hochberg con FDR 10%.
- Test de permutación adicional: se barajan las etiquetas de régimen **dentro de cada bloque de fecha** (1.000 permutaciones) para preservar la estructura temporal.
- Una hipótesis solo pasa si sobrevive a ambos.

### 5.5 Comparaciones obligatorias

| Comparación | Qué prueba |
|-------------|------------|
| baseline (todos los BUY) vs gate | efecto bruto del filtro |
| gate vs gate + timing | valor incremental del timing |
| gate vs filtro de valoración actual | ¿el régimen subsuma la valoración o aporta aparte? |
| label_base vs label_3r | ¿el efecto depende de una geometría? |

## 6. Criterio de aceptación (innegociable)

Una compuerta se aprueba solo si **todo** se cumple en test:

| # | Criterio | Umbral |
|---|----------|--------|
| 1 | Trades operados en test | ≥ 80 |
| 2 | Fechas distintas en test | ≥ 20 |
| 3 | Win rate del set filtrado | ≥ 45% |
| 4 | Expectancy neta (haircut 0.15R) | ≥ +0.25R |
| 5 | IC 95% bootstrap de la mejora | límite inferior > 0 |
| 6 | Signo y mejora en ambas geometrías | base y 3R |
| 7 | Tasa de rechazo del gate | entre 20% y 60% |
| 8 | Racha máxima de pérdidas | ≤ 8 |
| 9 | Peso de la fecha dominante | ≤ 20% del total |
| 10 | FDR + permutación | p < 0.10 en ambos |
| 11 | Mejora en las dos mitades del test | ambas > 0 |

Si ninguna hipótesis cumple los 11: **se cierra la línea**. No se reintenta con otro umbral, otra geometría ni otro subconjunto. El siguiente paso sería sustituir el generador de señal (Kronos u otra fuente), no seguir filtrando.

## 7. Entregables

| Pieza | Archivo |
|-------|---------|
| Serie de régimen point-in-time | `apps/market/models.py` → `MarketSeries` (symbol, source, trade_date, close; unique symbol+date) |
| Ingesta de series | `apps/market/management/commands/backfill_market_series.py` (`--symbols`, `--years`) |
| Estudio | `apps/tactics/services/regime_study.py` (solo lectura; features, labels, split, bootstrap) |
| Comando | `apps/tactics/management/commands/regime_study.py` (`--since`, `--until`, `--save`) |
| Informe | `docs/refactor/baselines/YYYY-MM-DD-h5.md` |
| Tests | `tests/test_regime_study.py` |

El informe lista **las 13 hipótesis**, con y sin FDR, y una sola recomendación: `ninguna`, `régimen: R<n>`, `timing: T<n>` o `régimen + timing`.

## 8. Fases de ejecución

| Fase | Trabajo | Verificación |
|------|---------|--------------|
| 0 | Backfill de precios del cohorte y de las series de régimen | Cobertura ≥ 95% de los veredictos; `n_dates` reportado |
| 1 | Features point-in-time y etiquetas | Test de no-lookahead: mover la fecha del veredicto +1 sesión cambia los features, nunca el pasado |
| 2 | Estudio train/test + bootstrap | Reproducible: misma salida en dos corridas |
| 3 | Decisión | Solo con los 11 criterios; sin excepciones |

Sin fase 0 completa no hay fase 1. Sin 300 veredictos y 60 fechas, el estudio es descriptivo y **no** confirmatorio: se declara así en el informe.

## 9. Riesgos y límites

| Riesgo | Mitigación |
|--------|------------|
| Régimen calculado con datos del futuro | Features con cierre de la sesión anterior; embargo de 30 sesiones |
| Sobreajuste por 13 hipótesis | Pre-registro, BH 10%, permutación por bloques |
| Verdictos agrupados por fecha | Bootstrap por fecha; `n_dates` como tamaño efectivo |
| Series de régimen con huecos | Cobertura mínima 95%; si falta un día, el estado se marca `SIN_DATO` y se excluye, nunca se rellena |
| VIX/ETFs no ingeridos aún | Fase 0 es prerrequisito; el estudio no arranca sin ella |
| El gate reduce tanto que no opera | Tasa de rechazo ≤ 60% |
| El efecto desaparece al añadir costes | Haircut 0.15R ya incluido en el criterio |

## 10. Fuera de alcance

- Stablecoins, funding de perpetuos y L2: sin datos en este sistema; no se simulan con proxies.
- Cambios de stops, Fair Value, sizing, heat o compuerta del Juez.
- Operar en vivo o modificar la lógica de producción durante el estudio.
- Elección de la geometría de salida: H4 la cerró; se usa solo como unidad de medida.

## 11. Fase 0 — resultado del gate (2026-11-26)

**Estado de la línea: ARCHIVADA — SIN POTENCIA ESTADÍSTICA.** No se ejecuta la Fase 1 ni el estudio. La decisión es del operador (2026-11-26): la fuente de señal del Tribunal no se rescata con filtros macro y se sustituye por el puente Kronos (09).

Backfill ejecutado: 8 series, 753 sesiones completas (2023-11-27 → 2026-11-25; ^VIX hasta 2026-11-26). Cobertura del régimen sobre la cohorte: 100%.

| Métrica | Valor | Gate | Estado |
|---------|-------|------|--------|
| Veredictos BUY | 488 filas | ≥300 | ✅ |
| Pares empresa-fecha | 485 | ≥300 | ✅ |
| Fechas distintas | **21** | ≥60 | ❌ |
| Cobertura de régimen | 100% | ≥95% | ✅ |

**GATE: FALLA.** No se escribe la Fase 1 ni el estudio.

Concentración: 202 de 488 veredictos (41%) caen en dos días (2026-09-02: 108; 2026-09-03: 94). La serie completa del Tribunal cubre 21 días en 86 días naturales (2026-08-23 → 2026-11-16), con lotes de 1 a 108.

Consecuencia estadística: el bootstrap por fecha tiene 21 bloques, no 60. El tamaño efectivo es insuficiente para las 18 comparaciones con FDR; cualquier hallazgo sería descriptivo.

No se implementó `regime_study.py` ni features.

**Decisión del operador (2026-11-26):** la línea se archiva como *Sin Potencia Estadística*. El Tribunal se declara deprecado como generador de señal: H4 mostró que su cohorte no tiene ventaja y H5 no puede probar que un filtro macro la rescate. La sustitución se estudia en `09-kronos-signal-bridge.md`, sin tocar aún la cadena de producción.
