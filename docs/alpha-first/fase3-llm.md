# Fase 3 — LLM con señal, no narrativa

**Fecha:** 2026-11-16
**Estado:** medición cerrada. Compras congeladas (`TACTICAL_BUY_PAUSED=true`).
**Alcance:** prompts v3 con rúbrica, citas y confianza; routing Flash/Operativo/Juez; coste real con cap; grounding numérico; A/B v2 vs v3; ablación de roles.

---

## 1 · Resumen ejecutivo

La Fase 3 construye la infraestructura para que el LLM sea medible: versión de prompt en cada veredicto, confianza declarada, citas, coste real por señal, score de grounding y un comando de experimento reproducible.

Resultados de la muestra (8 tickers, una corrida por versión, `routing=true`, `use_memory=false`):

- **v3 cambió 6 de 8 veredictos** frente a v2. Acuerdo: 2/8 (25%).
- v3 terminó en **7 `WEAK_SELL` y 1 `SELL`**; v2 repartió 5 compras (`STRONG_BUY`/`SPECULATIVE_BUY`), 1 `SELL`, 1 `TOXIC` y 1 `WEAK_SELL`.
- Confianza v3: media **0,634**, mediana **0,615**, rango 0,50–0,80. No hay calibración contra retorno: todavía no existen outcomes a 30/63 sesiones para v3.
- Coste v3: media **$0,0317**/señal, mediana $0,0223, total $0,2538. v2: media **$0,0091**, total $0,0730. **4 de 8** señales v3 superan el cap de $0,02.
- Grounding numérico: 7/8 en 1,0; MSFT en 0,9 por una cifra no verificada (`112.9B`). Es cobertura de cifras, **no** validación de citas.
- Ablación (4 tickers): quitar cualquier rol a MSFT lleva de `BUY` a `UNCERTAIN`; en UTHR, quitar quant o supply lleva de `WEAK_SELL` a `SELL`; TWLO y EXEL son estables. La muestra es demasiado pequeña para concluir causalidad.

**Decisión:** v3 es un candidato de medición, no una estrategia validada. No se descongela capital. La señal de compra sigue apagada hasta que exista cohorte v3 con alpha medido y coste dentro del cap.

---

## 2 · Qué se construyó

| Pieza | Archivo | Efecto |
|---|---|---|
| Prompts v3 | `apps/supply_chain/services/prompts_v3.py` | Rúbrica, veto explícito, 3 ataques del Devil, `VERDICT`/`CONFIDENCE`/`RATIONALE`/`CITATIONS`, regla anti-inyección |
| Loader versionado | `apps/supply_chain/services/tribunal.py` | `load_prompts("v2"|"v3")`; v2 conserva el overlay de n8n; v3 es explícito |
| Confianza | `tribunal.py` | Parseo, clamp 0–1, default 0,0 + evento si v3 no declara confianza; escalado al Juez si `<0,45` o `UNCERTAIN` |
| Citaciones | `tribunal.py` | Payload estructurado del CIO normalizado; `TribunalResult.citations`; se guardan en el JSON del experimento |
| Coste | `apps/core/services/llm.py`, `pricing.py` | `collect_usage` cruza hilos; tokens reales; caché de precios; fallback solo para persistencia; cap $0,02 |
| Grounding | `apps/supply_chain/services/grounding.py` | `score = verified / (verified + unverified)`; las citas entre corchetes no cuentan como cifras |
| Persistencia | `TribunalVerdict` + migración `0016` | `confidence`, `prompt_version`, `estimated_cost`, `grounding_score`, `citations` en resultado |
| Experimento | `apps/supply_chain/management/commands/llm_experiment.py` | A/B v2/v3, routing, ablación, JSON; `source=experiment:<versión>` |
| Aislamiento | varios servicios | Los consumidores excluyen `source__startswith="experiment:"` (memoria, shadow, outcomes, alpha, monitor, informes) |

Doctrina operativa: el experimento **no emite órdenes**. `record_verdict` persiste con `source=experiment:*`; el ledger operativo y la memoria no leen esas filas.

---

## 3 · Método A/B

- **Tickers:** MSFT, UTHR, TWLO, EXEL, DUOL, DOCU, RCUS, TTC.
- **Versiones:** v2 y v3 sobre los mismos datos y el mismo día.
- **Routing:** `routing=true`; analistas en Flash (`OPENROUTER_MODEL`), CIO en Operativo (`OPENROUTER_MODEL_OPERATIVE`), Juez en Frontier (`OPENROUTER_MODEL_FRONTIER`) si hay incertidumbre o confianza v3 <0,45.
- **Memoria:** `use_memory=false` para aislar el efecto del prompt. No es el ciclo operativo, que usa memoria.
- **Temperatura:** 0. Aun así, el proveedor no es determinista; la corrida es una muestra, no una repetición controlada.
- **Artefacto:** `docs/alpha-first/fase3-experiment.json`.

---

## 4 · Resultados A/B

| Ticker | v2 | v3 | Conf. v3 | Coste v2 | Coste v3 | Grounding | Duración v3 |
|---|---|---|---:|---:|---:|---:|---:|
| MSFT | STRONG_BUY | WEAK_SELL | 0,551 | $0,0018 | $0,0740 | 0,900 | 84,7 s |
| UTHR | SPECULATIVE_BUY | WEAK_SELL | 0,580 | $0,0182 | $0,0437 | 1,000 | 941,6 s |
| TWLO | SPECULATIVE_BUY | WEAK_SELL | 0,660 | $0,0034 | $0,0187 | 1,000 | 84,0 s |
| EXEL | SELL | SELL | 0,780 | $0,0058 | $0,0458 | 1,000 | 473,0 s |
| DUOL | SPECULATIVE_BUY | WEAK_SELL | 0,500 | $0,0122 | $0,0260 | 1,000 | 105,7 s |
| DOCU | SPECULATIVE_BUY | WEAK_SELL | 0,550 | $0,0127 | $0,0121 | 1,000 | 79,8 s |
| RCUS | TOXIC | WEAK_SELL | 0,800 | $0,0055 | $0,0179 | 1,000 | 88,3 s |
| TTC | WEAK_SELL | WEAK_SELL | 0,650 | $0,0134 | $0,0157 | 1,000 | 68,7 s |

**Lectura:**

- v3 es más conservador en la compra: cinco veredictos de compra v2 pasan a `WEAK_SELL`; `TOXIC` también pasa a `WEAK_SELL` (menos extremo, no más).
- Solo EXEL y TTC mantienen veredicto. El acuerdo del 25% no es bueno ni malo por sí mismo: sin retorno futuro no se sabe qué versión acierta.
- La confianza v3 no separa ganadores de perdedores porque no hay ganadores medidos. Es una declaración del modelo, no una probabilidad calibrada.
- MSFT escaló al Juez (modelo `moonshotai/kimi-k3`), lo que explica parte de su coste y su confianza final. UTHR y EXEL usaron el Operativo pero con llamadas largas/reintentos.

---

## 5 · Coste y cap

| Métrica | v2 | v3 |
|---|---:|---:|
| Total 8 señales | $0,0730 | $0,2538 |
| Media por señal | $0,0091 | $0,0317 |
| Mediana | $0,0090 | $0,0223 |
| Máximo | $0,0182 | $0,0740 |
| Señales > $0,02 | 0/8 | 4/8 |

- v3 cuesta **3,5×** v2 en esta muestra. El cap de $0,02 de la spec **no se cumple**: MSFT ($0,0740), EXEL ($0,0458), UTHR ($0,0437) y DUOL ($0,0260).
- La ablación añade 16 llamadas al CIO: $0,2224; con las 4 corridas base ($0,0731), el experimento de ablación costó **$0,2955**.
- Los eventos de cap (`SystemEvent` con `gate=cost`) son la señal operativa. En los JSON finales hay **5 filas** por encima del cap (4 del A/B y EXEL en la ablación).
- El fallback `COST_PER_TICKER=0,025` ya no dispara el cap: solo alerta el coste medido. Si el pricing falla, se persiste el fallback pero no se presenta como coste real.
- Duración: v2 mediana 62,7 s; v3 mediana 86,5 s. Las colas (UTHR 941,6 s; EXEL 473,0 s) son un riesgo de timeout de n8n y de coste.

---

## 6 · Grounding y citas

- Fórmula: `verified / (verified + unverified)`, donde `verified` excluye las cifras no encontradas en el haystack. Un rationale sin cifras da 1,0 por diseño.
- A/B: 7/8 en 1,0; MSFT 0,9 (`112.9B` no verificada, 9 de 10 cifras). La penalización de confianza es como máximo del 50%.
- Se capturan citas (`[10-K: ...]`, `[DOC: ...]`) y viajan al JSON. **No se validan contra `FilingDocument`/`Filing10K`**: el score es cobertura numérica, no cobertura documental.
- `[DOC: quant report]` o `[DOC: MCP]` no son chunks del filing. Un 1,0 con esas citas no significa que la tesis esté anclada al 10-K.
- Limitación menor: el strip de `[...]` también oculta cifras inventadas dentro de corchetes; no se penalizan.

**Conclusión:** el grounding actual sirve para detectar cifras alucinadas en el rationale, no para certificar citas. La spec 3 (cada afirmación material anclada a un chunk) queda **parcialmente** cubierta.

---

## 7 · Ablación de roles

Muestra: MSFT, UTHR, TWLO, EXEL. Baseline v3 con `routing=true`, `use_memory=false`. Cada fila elimina un rol del contexto del CIO y vuelve a pedir veredicto (sin persistir).

| Ticker | Baseline | Sin quant | Sin supply | Sin geo | Sin devil |
|---|---|---|---|---|---|
| MSFT | BUY 0,72 | UNCERTAIN 0,45 | UNCERTAIN 0,42 | UNCERTAIN 0,35 | UNCERTAIN 0,35 |
| UTHR | WEAK_SELL 0,80 | SELL 0,74 | SELL 0,70 | WEAK_SELL 0,68 | WEAK_SELL 0,72 |
| TWLO | WEAK_SELL 0,65 | WEAK_SELL 0,62 | WEAK_SELL 0,60 | WEAK_SELL 0,70 | WEAK_SELL 0,62 |
| EXEL | SELL 0,85 | SELL 0,70 | SELL 0,83 | SELL 0,75 | SELL 0,77 |

**Lectura:**

- MSFT es el caso más dependiente: cualquier rol eliminado rompe el `BUY` y baja la confianza 0,27–0,37. El comité no sostiene la compra con un solo pilar.
- UTHR: quant y supply son los que sostienen el `WEAK_SELL`; sin ellos el CIO se va a `SELL`. Geo y devil cambian confianza, no veredicto.
- TWLO y EXEL son estables: el veredicto no depende de un rol concreto en esta muestra. En TWLO, quitar geo **sube** la confianza (+0,05), señal de ruido o de que el rol no aporta.
- La ablación no mide alpha: mide sensibilidad del veredicto y de la confianza. Sin retorno futuro no se puede decir qué rol “vale”.

**Caveats:**

- El baseline es post-grounding y, si escaló, del Juez; la ablación es cruda y del Operativo. Los deltas de confianza no son estrictamente comparables cuando hay escalado o penalización.
- Una corrida, 4 tickers, sin memoria. La varianza del proveedor es visible: MSFT fue `WEAK_SELL` 0,551 en el A/B y `BUY` 0,72 en la ablación, con el mismo prompt y routing. Es la misma clase de no determinismo que ya se ve en producción; no se debe interpretar un único veredicto como estable.

---

## 8 · Calibración

No se puede calibrar todavía:

- Los outcomes v3 a 30/63 sesiones no existen. El primer cohorte v3 empieza a medirse con estas señales de laboratorio, pero no son señales operativas (no hay blueprint ni orden).
- Los 1.523 veredictos históricos v2 no tienen `confidence`; no hay buckets históricos que comparar con alpha.
- Brier score, reliability curve y alpha por bucket de confianza quedan para la fase de medición v3 con outcomes reales.

La confianza v3 es **autodeclarada**. No se usa para sizing en vivo. Cualquier reducción de tamaño por baja confianza requiere evidencia de calibración; hoy no la hay.

---

## 9 · Limitaciones

1. **Muestra mínima:** 8 tickers, una corrida por versión. No es evidencia estadística.
2. **Sin retorno:** no hay alpha, hit rate ni drawdown de v3. El A/B mide veredictos y coste, no eficacia.
3. **No determinismo:** temperatura 0 no garantiza reproducibilidad. MSFT cambió de veredicto entre corridas.
4. **Routing de laboratorio:** el A/B usa `routing=true`; el ciclo operativo tiene `routing=false` y mantiene Operativo para analistas. Los resultados no son directamente extrapolables.
5. **Grounding numérico:** no valida citas contra chunks; un rationale sin cifras da 1,0.
6. **Ablación parcial:** 4 tickers, sin memoria, sin transcript; el baseline puede haber escalado al Juez.
7. **Coste:** v3 incumple el cap en 4/8 señales; las colas de duración pueden agotar timeouts de n8n.
8. **Prompts v3 no operativos:** `TACTICAL_STRATEGY_VERSION=v1`; v3 no genera blueprints ni órdenes.
9. **Provider warnings:** respuestas con `content=None` y reintentos; el resultado final existe, pero la fiabilidad del proveedor es parte del coste.
10. **Sin benchmark:** no se ha medido v3 contra SPY. La comparación de veredictos no es una comparación de rentabilidad.

---

## 10 · Decisión y siguiente

**Mantener congelado.** v3 es un candidato, no la estrategia. No se descongela hasta que se cumpla, como mínimo:

- 30 trades shadow v3 cerrados y ≥100 señales BUY medidas a 30 sesiones.
- Alpha mediano vs SPY > 0 con límite inferior del IC 95% > 0.
- Hit rate de compras > 50%; max drawdown shadow < 8%; profit factor > 1,2.
- Coste medio < $0,02/señal y sin colas que rompan el timeout.
- Grounding de citas validado contra chunks (no solo cifras) o métrica renombrada.
- Cero incidentes operativos en dos semanas.

Antes de capital, decidir también: routing por defecto (Flash para hechos), calibración de confianza con outcomes, y paridad de salidas entre simulación y vivo.

---

## 11 · Referencias

- Plan: `docs/superpowers/plans/2026-11-16-alpha-first-fase3.md`
- Spec: `docs/superpowers/specs/2026-11-16-alpha-first-remediacion-design.md`
- A/B: `docs/alpha-first/fase3-experiment.json`
- Ablación: `docs/alpha-first/fase3-ablation.json`
- Auditoría: `docs/alpha-first/fase3-auditoria.md`
