# Diagnóstico Alpha First — Fase 1

**Fecha:** 2026-11-16 · **Horizonte:** 30 sesiones · **Muestra:** 1.190 señales medidas, 332 BUY, 43 trades resueltos.
**Benchmark oficial:** SPY con `adj_close`. El horizonte de 63 sesiones aún no madura (primer KPI ~2026-11-19).

---

## 1 · Resumen ejecutivo

1. **El lado comprador no bate a SPY.** Las señales BUY tienen alpha mediano **−2,08 pp** a 30 sesiones (n=332, acierto 43,1%). La cohorte de septiembre concentra el daño: **−4,48 pp** (n=214, acierto 31,3%), frente a +0,32 pp en agosto y +4,72 pp en octubre.
2. **El benchmark interno inflaba el resultado +3,25 pp.** Contra equal-weight el alpha mediano es **+1,17 pp**; contra sector-neutral, **+0,06 pp**. La mayor parte del “alpha” histórico era composición de benchmark y sector, no selección de acciones.
3. **El lado vendedor sí tiene señal.** TOXIC: 79,9% underperform (mediana −6,37 pp); SELL: 72,2% (−4,81 pp); WEAK_SELL: 62,7% (−3,34 pp). La asimetría compra/venta es el hallazgo más fuerte del diagnóstico.
4. **Liquidez y tamaño mandan.** ADV20 >$100M: +0,11 pp; $10–100M: −3,70 pp; <$10M: −10,08 pp. Small caps <$2B: −4,98 pp; large $10–50B: −1,91 pp. Altman (IC +0,115), precio (+0,117) y ADV (+0,096) son los únicos factores con IC positivo; probablemente son proxies de tamaño, liquidez y calidad.
5. **El value barato no funcionó en esta ventana.** Margen de valuación: IC −0,042 y decile spread −2,86 pp. Piotroski: IC −0,075, prácticamente ruido. Momentum (+0,052) y tamaño (+0,046) aportan poco pero en la dirección esperada.
6. **Los stops están ajustados, pero ensancharlos no es gratis.** 29 de 34 SL tenían MAE mejor que −2,5 ATR; el contrafactual a 20 sesiones mejora +5,62 pp medianos (18 mejor, 6 peor), con una cola de −47 pp (DT). Candidato a shadow, no a cambio ciego.
7. **El LLM no es medible todavía.** Coste total $9,09; $0,011 por BUY, por debajo del cap de $0,02. Los cuatro informes están presentes en el 100% de las señales, no hay confianza declarada y el modelo está confundido con el mes. Sin Brier ni contribución marginal.

---

## 2 · Atribución

### Por veredicto

| Veredicto | n | Alpha mediano vs SPY | Acierto alpha>0 |
|---|---:|---:|---:|
| BUY | 187 | −1,75 pp | 43,9% |
| SPECULATIVE_BUY | 136 | −3,36 pp | 42,6% |
| STRONG_BUY | 9 | −4,46 pp | 33,3% |
| WEAK_SELL | 276 | −3,34 pp | 37,3% |
| SELL | 418 | −4,81 pp | 27,8% |
| TOXIC | 164 | −6,37 pp | 20,1% |

Para ventas, el “acierto” es alpha negativo: 62,7% en WEAK_SELL, 72,2% en SELL y 79,9% en TOXIC. **STRONG_BUY es el peor grupo comprador** (n=9; muestra insuficiente para conclusión fuerte).

### Por sector (solo BUY)

| Sector | n | Alpha mediano | Acierto |
|---|---:|---:|---:|
| Technology | 69 | +5,49 pp | 65,2% |
| Basic Materials | 21 | +0,98 pp | 57,1% |
| Healthcare | 40 | −0,56 pp | 47,5% |
| Industrials | 66 | −2,04 pp | 42,4% |
| Communication Services | 9 | −2,33 pp | 11,1% |
| Financial Services | 55 | −3,95 pp | 29,1% |
| Consumer Cyclical | 23 | −4,29 pp | 34,8% |
| Real Estate | 20 | −7,62 pp | 30,0% |
| Energy | 21 | −8,04 pp | 28,6% |
| Consumer Defensive | 5 | −9,99 pp | 20,0% |

Tecnología es el único sector grande con alpha positivo. Energía, Real Estate y Consumer Defensive arrastran la cartera. Los grupos con n<10 no son concluyentes.

### Por tamaño, precio y liquidez (solo BUY)

| Dimensión | Grupo | n | Alpha mediano |
|---|---|---:|---:|
| Tamaño | small <$2B | 26 | −4,98 pp |
| Tamaño | mid $2–10B | 176 | −2,50 pp |
| Tamaño | large $10–50B | 96 | −1,91 pp |
| Tamaño | mega >$50B | 27 | −1,17 pp |
| Precio | <$5 | 2 | −12,68 pp |
| Precio | $5–20 | 16 | −7,62 pp |
| Precio | $20–100 | 154 | −3,80 pp |
| Precio | >$100 | 160 | −0,87 pp |
| Liquidez | thin <$10M | 6 | −10,08 pp |
| Liquidez | liquid $10–100M | 203 | −3,70 pp |
| Liquidez | deep >$100M | 123 | +0,11 pp |

El patrón es monótono en tamaño y liquidez: **cuanto más pequeño e ilíquido, peor alpha**. La mayor parte de la muestra compradora está en el tramo líquido $10–100M, que pierde 3,7 pp.

### Por mes

| Mes | Señales | n BUY | Alpha mediano BUY | Acierto BUY |
|---|---:|---:|---:|---:|
| 2026-08 | 43 | 24 | +0,32 pp | 54,2% |
| 2026-09 | 954 | 214 | −4,48 pp | 31,3% |
| 2026-10 | 193 | 94 | +4,72 pp | 67,0% |

Septiembre no es un problema de régimen: SPY estuvo por encima de su media de 200 sesiones en todas las señales (`risk_on` 332/332). Es un problema de **selección y timing de entrada** en esa cohorte.

### Por modelo

| Modelo | n | Alpha mediano |
|---|---:|---:|
| `deepseek/deepseek-v4-pro-0813` | 206 | +4,28 pp |
| `unknown` (vacío) | 984 | −5,17 pp |

**No interpretar como calidad del modelo:** `pro` solo aparece en octubre-noviembre y `unknown` en agosto-septiembre. Está confundido con el mes. Hace falta `prompt_version` y modelo estable para comparar.

---

## 3 · Factor IC y deciles (BUY, 30 sesiones)

| Factor | n | Cobertura | IC | Spread decil 10−1 |
|---|---:|---:|---:|---:|
| Altman Z | 262 | 78,9% | **+0,115** | **+7,89 pp** |
| Precio | 330 | 99,4% | **+0,117** | +2,33 pp |
| ADV20 USD | 332 | 100% | **+0,096** | **+4,10 pp** |
| Gross margin | 238 | 71,7% | +0,079 | −1,41 pp |
| FCF margin | 284 | 85,5% | +0,058 | +1,67 pp |
| Momentum 6m | 330 | 99,4% | +0,052 | +1,49 pp |
| Tamaño (log mcap) | 325 | 97,9% | +0,046 | +3,71 pp |
| ROE | 328 | 98,8% | +0,007 | −4,18 pp |
| Piotroski F | 142 | 42,8% | −0,075 | +4,62 pp |
| Margen de valuación | 304 | 91,6% | −0,042 | −2,86 pp |
| Supply score | 51 | 15,4% | −0,156 | −11,21 pp |

Lectura:

- **Altman, precio y liquidez** son los únicos con IC positivo relevante. Altman y precio pueden ser proxies de calidad y tamaño; no son una tesis causal.
- **Piotroski no discrimina** en esta muestra; su spread positivo con IC negativo indica relación no monótona.
- **Margen de valuación negativo**: comprar lo más barato respecto al fair value produjo peor alpha. Es el resultado más incómodo para la doctrina deep-value y exige un gate adicional, no eliminar la valuación.
- **Supply score** tiene n=51 y no es concluyente; no usarlo para decisiones todavía.

---

## 4 · Auditoría de salidas

43 trades resueltos: 34 SL y 9 TP. Mediana de holding: **10 días**. MAE mediano: **−5,51%**; MFE mediano: **+2,40%**.

| Salida | n | Alpha mediano vs SPY |
|---|---:|---:|
| SL | 34 | −5,04 pp |
| TP | 9 | +9,66 pp |

| Autopsia | n | Alpha mediano |
|---|---:|---:|
| tesis_rota | 15 | −5,59 pp |
| sin_datos | 12 | −5,49 pp |
| correcto | 5 | −3,80 pp |
| stop_estrecho | 2 | +4,11 pp |
| tp | 9 | +9,66 pp |

- **Whipsaw:** solo 2 casos `stop_estrecho`; 15 `tesis_rota` y 12 `sin_datos` (ventana de 20 sesiones incompleta). No se puede afirmar que el stop sea el problema principal con la evidencia actual.
- **Anchura:** 30 trades con stop 5–10%, 10 con ≤5%, 3 con >10%. Los de >10% perdieron 10 pp medianos, pero n=3.
- **Contrafactual ATR 2,5:** 29 de 34 SL no habrían tocado un stop a 2,5 ATR. En los 24 con datos a 20 sesiones, el retorno contrafactual mejora **+5,62 pp** medianos (18 mejor, 6 peor). La cola es dura: DT −47,08 pp. Conclusión: **probar en shadow ATR 2,5–3,0 + trailing + time stop 20 sesiones**, no cambiar el stop vivo.
- **Time stop:** la mediana de 10 días sugiere que la mayoría de trades se resuelven antes de 20 sesiones; el time stop afectaría a la cola lenta, no al núcleo.

---

## 5 · Sensibilidad de benchmark (BUY, 30 sesiones)

| Benchmark | n | Alpha mediano | Media |
|---|---:|---:|---:|
| SPY | 332 | **−2,08 pp** | −1,02 pp |
| Equal-weight universo | 332 | **+1,17 pp** | +1,69 pp |
| Sector-neutral (aprox. mensual) | 332 | **+0,06 pp** | +1,24 pp |

- **Artefacto equal-weight vs SPY: +3,25 pp.**
- **Artefacto sector-neutral vs SPY: +2,14 pp.**
- El resultado interno positivo de fases anteriores era, en gran parte, un artefacto de benchmark. Contra SPY, la selección de acciones dentro de sector es prácticamente nula (+0,06 pp). La diferencia restante es asignación de sector/tamaño.

Método: equal-weight sale de `fast_results` (mediana del universo local en la ventana); sector-neutral usa la mediana mensual del sector (aproximación, no ventana exacta por señal). La conclusión cualitativa es robusta; los pp exactos son orientativos.

---

## 6 · LLM y coste

| Veredicto | n | Coste total | Coste/señal |
|---|---:|---:|---:|
| BUY | 187 | $2,113 | $0,0113 |
| SPECULATIVE_BUY | 136 | $1,363 | $0,0100 |
| STRONG_BUY | 9 | $0,057 | $0,0063 |
| WEAK_SELL | 276 | $1,839 | $0,0067 |
| SELL | 418 | $2,953 | $0,0071 |
| TOXIC | 164 | $0,761 | $0,0046 |
| **Total** | **1.190** | **$9,086** | — |

- **Coste bajo control**: el peor caso por señal es $0,0113, por debajo del cap de $0,02.
- **Contribución marginal no medible**: `quant_report`, `supply_report`, `geopolitical_report` y `devil_report` están presentes en el 100% de las señales; no hay grupo de control. No se puede atribuir alpha a ningún rol.
- **Confianza**: 0 señales con `confidence` histórica. Brier no calculable. La migración `0014` deja el campo listo para v3.
- **Modelo**: confundido con el mes; no hay comparación limpia pro vs flash.

---

## 7 · Ranking de causas raíz

| # | Causa | Evidencia | Impacto estimado | Esfuerzo | Fase |
|---|---|---|---:|---|---|
| 1 | Benchmark inflado | Equal-weight +1,17 vs SPY −2,08 | **+3,25 pp** de artefacto | Bajo (ya corregido) | 0 |
| 2 | Cohorte septiembre / timing de entrada | Sep −4,48 vs Ago +0,32 / Oct +4,72 | **4–5 pp** | Medio | 2 |
| 3 | Sesgo a small/illiquid | small −4,98 vs large −1,91; liquid −3,70 vs deep +0,11 | **3–4 pp** | Bajo | 2 |
| 4 | Asignación de sector | sector-neutral +0,06 vs SPY −2,08 | **2,1 pp** | Medio | 2 |
| 5 | Value barato sin filtro de calidad | margen valuación decil −2,86; IC −0,042 | **2–3 pp** | Medio | 2 |
| 6 | Stops ajustados | 29/34 bajo 2,5 ATR; contrafactual +5,62 pp, cola −47 pp | **+5,6 pp potencial, con riesgo de cola** | Medio | 2 (shadow) |
| 7 | LLM sin calibración | confianza 0%; informes 100%; coste $0,011 | No medible | Medio | 3 |
| 8 | Datos incompletos | 12 autopsias sin datos; 25% statements sin `filed_date`; 63d n=0 | Sesga el diagnóstico | Bajo | 0/1 |

**Regla de lectura:** los impactos son estimaciones de asociación, no efectos causales. No sumar la columna: hay solapamiento (tamaño, sector y liquidez comparten varianza).

---

## 8 · Limitaciones

- Horizonte de 30 sesiones; el KPI oficial de 63 aún no tiene muestra.
- Una sola ventana de régimen (SPY siempre sobre 200d); no hay evidencia de mercado bajista.
- 332 BUY y 43 trades: potencia limitada; los subgrupos con n<10 no son concluyentes.
- Sesgo de supervivencia en el universo y en la tabla de empresas (solo 1.020 de 10.409 tienen sector; las señales sí están cubiertas).
- `filed_date` cubre 68.057 de 90.920 statements (74,9%); las filas sin fecha quedan excluidas del point-in-time.
- Altman usa market cap y puede correlacionar con tamaño/calidad; no es un factor independiente.
- Equal-weight y sector-neutral usan aproximaciones mensuales; los pp exactos son orientativos.
- 12 autopsias `sin_datos`; la ventana contrafactual de 20 sesiones aún no está completa para todos.
- No hay confianza histórica ni versión de prompt; la contribución del LLM no es identificable.

---

## 9 · Implicaciones para la Fase 2

1. **Entry gate v2**: ADV20 > $2M, precio > $5, market cap > $2B, cap por sector 25%, máximo 10 posiciones, blackout de earnings 5 sesiones, régimen SPY 200d/VIX.
2. **Sizing v2**: riesgo fijo 0,5%, tamaño máximo 10% de equity, exposición bruta 50%, sin apalancamiento.
3. **Exits v2**: ATR 2,5–3,0, trailing tras +1R, time stop 20 sesiones; todo en shadow antes de vivo.
4. **Factores**: subir Altman/calidad/liquidez/momentum; bajar Piotroski a confirmación; usar valuación como filtro, no como tesis única.
5. **LLM v3**: `confidence` obligatoria, `prompt_version`, A/B contra v2, cap $0,02 y métrica de grounding.
6. **Medición**: conservar solo SPY como criterio; equal-weight y sector-neutral como diagnóstico; no agregar versiones distintas.

El detalle de implementación y los gates están en `docs/superpowers/specs/2026-11-16-alpha-first-remediacion-design.md`. Los datos crudos y las tablas reproducibles están en `docs/alpha-first/diagnostico.json`.
