# Diagnóstico Alpha First — Fase 1

**Fecha:** 2026-11-16 · **Horizonte:** 30 sesiones · **Muestra:** 1.204 señales medidas, 346 BUY, 43 trades resueltos.
**Benchmark oficial:** SPY con `adj_close`. El horizonte de 63 sesiones aún no madura (primer KPI ~2026-11-19).

---

## 1 · Resumen ejecutivo

1. **El lado comprador no bate a SPY.** Las señales BUY tienen alpha mediano **−2,35 pp** a 30 sesiones (n=346, acierto 43,9%). La cohorte de septiembre concentra el daño: **−3,87 pp** (n=250, acierto 36,4%), frente a +0,91 pp en agosto y +5,43 pp en octubre.
2. **El benchmark interno inflaba el resultado.** Contra equal-weight el alpha mediano es **+0,73 pp**; contra sector-neutral, **+0,88 pp**. El artefacto equal-weight vs SPY es **+3,08 pp**; el sector-neutral vs SPY, **+3,23 pp**. La selección dentro de sector es positiva pero pequeña; la mayor parte de la diferencia es composición de benchmark y asignación de sector/tamaño.
3. **El lado vendedor sí tiene señal.** TOXIC: 81,7% underperform (mediana −6,42 pp); SELL: 72,2% (−4,83 pp); WEAK_SELL: 63,4% (−3,23 pp). La asimetría compra/venta es el hallazgo más fuerte del diagnóstico.
4. **Liquidez y tamaño mandan.** ADV20 >$100M: +0,07 pp; $10–100M: −3,34 pp; <$10M: −7,93 pp. Small caps <$2B: −4,27 pp; mega >$50B: −0,63 pp. Gross margin (IC +0,103), Altman (+0,068), FCF margin (+0,069), momentum (+0,053) y precio (+0,052) son los factores con IC positivo; muchos son proxies de calidad, tamaño y liquidez.
5. **El value barato no funcionó en esta ventana.** Margen de valuación: IC −0,038 y decile spread −0,85 pp. Piotroski: IC −0,033, prácticamente ruido. Momentum (+0,053) y tamaño (+0,004) aportan poco.
6. **Los stops están ajustados, pero ensancharlos no es gratis.** 29 de 34 SL tenían MAE mejor que −2,5 ATR; el contrafactual a 20 sesiones mejora +5,62 pp medianos (18 mejor, 6 peor), con una cola de −47 pp (DT). Candidato a shadow, no a cambio ciego.
7. **El LLM no es medible todavía.** Coste total $9,436; $0,0113 por BUY, por debajo del cap de $0,02. Los cuatro informes están presentes en el 100% de las señales, no hay confianza declarada y el modelo está confundido con el mes. Sin Brier ni contribución marginal.

---

## 2 · Atribución

### Por veredicto

| Veredicto | n | Alpha mediano vs SPY | Acierto alpha>0 |
|---|---:|---:|---:|
| BUY | 187 | −1,75 pp | 43,9% |
| SPECULATIVE_BUY | 150 | −2,98 pp | 44,7% |
| STRONG_BUY | 9 | −4,50 pp | 33,3% |
| WEAK_SELL | 276 | −3,23 pp | 36,6% |
| SELL | 418 | −4,83 pp | 27,8% |
| TOXIC | 164 | −6,42 pp | 18,3% |

Para ventas, el “acierto” es alpha negativo: 63,4% en WEAK_SELL, 72,2% en SELL y 81,7% en TOXIC. **STRONG_BUY es el peor grupo comprador** (n=9; muestra insuficiente para conclusión fuerte).

### Por sector (solo BUY)

| Sector | n | Alpha mediano | Acierto |
|---|---:|---:|---:|
| Technology | 75 | +2,81 pp | 61,3% |
| Basic Materials | 21 | +0,41 pp | 52,4% |
| Healthcare | 44 | +0,30 pp | 52,3% |
| Industrials | 66 | −1,92 pp | 42,4% |
| Utilities | 3 | −2,32 pp | 33,3% |
| Financial Services | 55 | −3,76 pp | 29,1% |
| Consumer Cyclical | 25 | −4,08 pp | 36,0% |
| Real Estate | 21 | −6,66 pp | 33,3% |
| Energy | 22 | −7,59 pp | 36,4% |
| Communication Services | 9 | −6,83 pp | 22,2% |
| Consumer Defensive | 5 | −10,36 pp | 20,0% |

Tecnología es el único sector grande con alpha positivo. Energía, Real Estate y Consumer Defensive arrastran la cartera. Los grupos con n<10 no son concluyentes.

### Por tamaño, precio y liquidez (solo BUY)

| Dimensión | Grupo | n | Alpha mediano |
|---|---|---:|---:|
| Tamaño | small <$2B | 28 | −4,27 pp |
| Tamaño | mid $2–10B | 182 | −2,54 pp |
| Tamaño | large $10–50B | 101 | −1,75 pp |
| Tamaño | mega >$50B | 27 | −0,63 pp |
| Precio | <$5 | 2 | −6,70 pp |
| Precio | $5–20 | 19 | −4,58 pp |
| Precio | $20–100 | 161 | −3,35 pp |
| Precio | >$100 | 164 | −1,52 pp |
| Liquidez | thin <$10M | 7 | −7,93 pp |
| Liquidez | liquid $10–100M | 208 | −3,34 pp |
| Liquidez | deep >$100M | 131 | +0,07 pp |

El patrón es monótono en tamaño y liquidez: **cuanto más pequeño e ilíquido, peor alpha**. La mayor parte de la muestra compradora está en el tramo líquido $10–100M, que pierde 3,3 pp.

### Por mes

| Mes | Señales | n BUY | Alpha mediano BUY | Acierto BUY |
|---|---:|---:|---:|---:|
| 2026-08 | 43 | 24 | +0,91 pp | 58,3% |
| 2026-09 | 1.089 | 250 | −3,87 pp | 36,4% |
| 2026-10 | 72 | 72 | +5,43 pp | 65,3% |

Septiembre no es un problema de régimen: SPY estuvo por encima de su media de 200 sesiones en todas las señales (`risk_on` 346/346). Es un problema de **selección y timing de entrada** en esa cohorte.

### Por modelo

| Modelo | n | Alpha mediano |
|---|---:|---:|
| `deepseek/deepseek-v4-pro-0813` | 220 | +4,29 pp |
| `unknown` (vacío) | 984 | −5,25 pp |

**No interpretar como calidad del modelo:** `pro` solo aparece en octubre-noviembre y `unknown` en agosto-septiembre. Está confundido con el mes. Hace falta `prompt_version` y modelo estable para comparar.

---

## 3 · Factor IC y deciles (BUY, 30 sesiones)

| Factor | n | Cobertura | IC | Spread decil 10−1 |
|---|---:|---:|---:|---:|
| Gross margin | 250 | 72,3% | **+0,103** | +2,04 pp |
| FCF margin | 295 | 85,3% | **+0,069** | +2,97 pp |
| Altman Z | 274 | 79,2% | **+0,068** | **+4,86 pp** |
| Momentum 6m | 343 | 99,1% | +0,053 | +1,65 pp |
| Precio | 343 | 99,1% | +0,052 | +0,26 pp |
| ADV20 USD | 346 | 100% | +0,042 | **+2,54 pp** |
| Tamaño (log mcap) | 338 | 97,7% | +0,004 | +0,84 pp |
| ROE | 341 | 98,6% | −0,009 | −4,55 pp |
| Piotroski F | 145 | 41,9% | −0,033 | +7,36 pp |
| Margen de valuación | 315 | 91,0% | −0,038 | −0,85 pp |
| Supply score | 51 | 14,7% | −0,185 | −15,94 pp |

Lectura:

- **Gross margin, FCF y Altman** son los factores con IC positivo más relevante; pueden ser proxies de calidad. Altman y liquidez no son una tesis causal.
- **Piotroski no discrimina** en esta muestra; su spread positivo con IC negativo indica relación no monótona.
- **Margen de valuación negativo**: comprar lo más barato respecto al fair value produjo peor alpha. Es el resultado más incómodo para la doctrina deep-value y exige un gate adicional, no eliminar la valuación.
- **Supply score** tiene n=51 y no es concluyente; no usarlo para decisiones todavía.

---

## 4 · Auditoría de salidas

43 trades resueltos: 34 SL y 9 TP. Mediana de holding: **10 días**. MAE mediano: **−5,51%**; MFE mediano: **+2,40%**.

| Salida | n | Alpha mediano vs SPY |
|---|---:|---:|
| Stop loss | 34 | −5,04 pp |
| Take profit | 9 | +9,66 pp |

Por clasificación de autopsia:

| Clasificación | n | Retorno mediano |
|---|---:|---:|
| Tesis rota | 15 | −5,59 pp |
| Sin datos | 12 | −5,49 pp |
| Correcto | 5 | −3,80 pp |
| Stop estrecho | 2 | +4,11 pp |
| Take profit | 9 | +9,66 pp |

Por ancho de stop:

| Stop | n | Retorno mediano |
|---|---:|---:|
| ≤5% | 10 | −4,05 pp |
| 5–10% | 30 | −4,56 pp |
| >10% | 3 | −10,00 pp |

**Contrafactual:** 29 de 34 SL habrían sobrevivido a un stop de 2,5 ATR; 31 de 34 a 3,0 ATR. En los 24 trades con datos suficientes, extender a 20 sesiones mejora +5,62 pp medianos (18 mejor, 6 peor), con una cola de −47 pp en DT. Es un candidato para shadow, no para cambiar el stop en vivo.

---

## 5 · Sensibilidad de benchmark (BUY, 30 sesiones)

| Benchmark | n | Alpha mediano | Media |
|---|---:|---:|---:|
| SPY | 346 | **−2,35 pp** | −0,51 pp |
| Equal-weight universo | 346 | **+0,73 pp** | +1,41 pp |
| Sector-neutral (aprox. mensual) | 346 | **+0,88 pp** | +1,92 pp |

- **Artefacto equal-weight vs SPY: +3,08 pp.**
- **Artefacto sector-neutral vs SPY: +3,23 pp.**
- El resultado interno positivo de fases anteriores era, en gran parte, un artefacto de benchmark. Contra SPY, la selección de acciones dentro de sector es modesta (+0,88 pp). La diferencia restante es asignación de sector/tamaño.

---

## 6 · LLM y coste

| Veredicto | n | Coste total | Coste/señal |
|---|---:|---:|---:|
| BUY | 187 | $2,113 | $0,0113 |
| SPECULATIVE_BUY | 150 | $1,713 | $0,0114 |
| STRONG_BUY | 9 | $0,057 | $0,0063 |
| WEAK_SELL | 276 | $1,839 | $0,0067 |
| SELL | 418 | $2,953 | $0,0071 |
| TOXIC | 164 | $0,761 | $0,0046 |
| **Total** | **1.204** | **$9,436** | — |

- Los cuatro informes están presentes en el 100% de las señales; no hay evidencia de ablación histórica.
- `confidence` histórica no registrada; Brier no calculable.
- El modelo está confundido con el mes: no se puede atribuir alpha al modelo.
- El coste por BUY está por debajo del cap de $0,02, pero la Fase 3 mostró que v3 puede superarlo en señales largas.

---

## 7 · Ranking de causas raíz

| # | Causa | Evidencia | Impacto estimado | Esfuerzo | Prioridad |
|---|---|---|---:|---:|---:|
| 1 | Benchmark inflado | Equal +0,73 vs SPY −2,35 | **+3,08 pp** de artefacto | Bajo (ya corregido) | 0 |
| 2 | Cohorte de septiembre | Sep −3,87 vs Ago +0,91 / Oct +5,43 | **4–5 pp** | Medio | 1 |
| 3 | Sesgo a small/illiquid | thin −7,93; small −4,27 | **3–4 pp** | Medio | 1 |
| 4 | Asignación de sector | sector-neutral +0,88 vs SPY −2,35 | **3,2 pp** | Medio | 2 |
| 5 | Value barato negativo | valuation IC −0,038; spread −0,85 | **1–2 pp** | Bajo | 2 |
| 6 | Stop estrecho | 29/34 sobrevivirían a 2,5 ATR; +5,62 pp contrafactual | **4–6 pp** (con cola) | Medio | 2 |
| 7 | LLM no medible | confianza 0; sin ablación histórica | Desconocido | Alto | 3 |
| 8 | Datos incompletos | `filed_date` 74,9%; `adj_close` aproximado | Desconocido | Medio | 3 |

Los impactos son asociaciones, no sumas causales. El ranking prioriza qué medir después, no qué “arreglar” a ciegas.

---

## 8 · Limitaciones

- **Horizonte:** 63 sesiones aún no madura (n=0). Todo el diagnóstico es a 30 sesiones.
- **Muestra:** 1.204 señales y 43 trades; los subgrupos con n<10 no son concluyentes.
- **Supervivencia:** el universo es lo que hay en `DailyPrice`; no se corrige por empresas excluidas.
- **Point-in-time:** `filed_date` cubre 74,9% de los statements; el 25% restante no entra en los factores.
- **Splits:** `close` es split-adjusted del proveedor, pero `weighted_ave_diluted_shares_os` es pre-split; market cap/Altman pueden desviarse en empresas con splits.
- **`adj_close`:** calculado desde dividendos; es una aproximación, no el ajuste oficial del proveedor.
- **Coste:** no incluye slippage ni comisiones; el diagnóstico mide retorno de precio.
- **LLM:** no hay `confidence` histórica ni `prompt_version` comparable; el modelo está confundido con el mes.
- **Datos de experimento:** las señales `source=experiment:*` se excluyen de este análisis.

---

## 9 · Implicaciones para la Fase 2

1. **No comprar small/illiquid** sin un gate explícito; el alpha se concentra en el tramo profundo.
2. **Atacar la cohorte de septiembre**: timing de entrada y selección, no solo benchmark.
3. **Mantener el value como filtro de riesgo**, no como señal de compra; el cheapness puro perdió.
4. **Probar stops más anchos en shadow**, no en vivo; la cola de DT muestra el riesgo.
5. **Medir el LLM con confianza y ablación** antes de atribuirle valor; el coste no es el problema principal.
6. **Corregir el basis point-in-time** (splits, filed_date) antes de usar factores para sizing.
