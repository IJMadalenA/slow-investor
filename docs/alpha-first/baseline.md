# Baseline Alpha First — 2026-11-16

Benchmark oficial: **SPY** con cierre ajustado (`adj_close`, fallback `close`).
Alpha = retorno del ticker − retorno de SPY en la misma ventana de sesiones.
El precio base es point-in-time: el último cierre **anterior o igual** al
veredicto, sin mirar al futuro. Intervalo de confianza: bootstrap de la
mediana, 2.000 remuestreos, 95%.

## KPI oficial: 63 sesiones

No medible todavía. El historial de veredictos empieza el **2026-08-23** y la
última sesión con precio SPY es **2026-11-13**: hay 59 sesiones transcurridas.
Faltan 4 sesiones para el primer KPI de 63 (previsible **2026-11-19**). Por
eso `n = 0` (`baseline-63.json`).

## Baseline preliminar: 30 sesiones

| Grupo | n | Media (pp) | Mediana (pp) | IC 95% mediana |
|---|---:|---:|---:|---|
| Todos los BUY | 280 | -2,69 | **-3,10** | [-4,39; -1,73] |
| BUY | 168 | -2,35 | -2,97 | [-4,44; -1,61] |
| SPECULATIVE_BUY | 103 | -3,31 | -3,13 | [-6,52; -0,49] |
| STRONG_BUY | 9 | -1,87 | -4,39 | [-7,69; +5,49] |

Por cohorte mensual:

| Cohorte | n | Mediana (pp) | IC 95% |
|---|---:|---:|---|
| 2026-08 | 24 | +3,18 | [-7,47; +5,57] |
| 2026-09 | 232 | -3,41 | [-5,25; -2,40] |
| 2026-10 | 24 | +3,82 | [-5,38; +9,26] |

## Baseline preliminar: 15 sesiones

| Grupo | n | Media (pp) | Mediana (pp) | IC 95% mediana |
|---|---:|---:|---:|---|
| Todos los BUY | 363 | -1,43 | **-2,32** | [-3,09; -0,90] |
| BUY | 203 | -1,49 | -2,54 | [-3,67; -1,10] |
| SPECULATIVE_BUY | 151 | -1,35 | -1,25 | [-3,39; +0,59] |
| STRONG_BUY | 9 | -1,52 | -4,24 | [-5,18; +3,67] |

## Lectura

- El sistema **no bate a SPY** en ninguna ventana medible. La mediana de alpha
  es negativa y el IC 95% excluye cero en 15 y 30 sesiones.
- Agosto (+3,18 pp, n=24) y octubre (+3,82 pp, n=24) son positivos, pero sus
  intervalos cruzan cero y son muestras pequeñas; septiembre concentra el
  daño (-3,41 pp, n=232). No son evidencia de una ventaja estable.
- El scorecard interno anterior (+0,29 pp) usaba el equal-weight del universo
  local, no SPY. Ese sesgo está registrado como issue #0002 y explicaba la
  diferencia de casi 3 pp.
- 63 sesiones es el horizonte de decisión. Hasta que madure, estos resultados
  son señal de alarma, no veredicto final.
- Desde **2026-11-16** las compras nuevas están congeladas
  (`TACTICAL_BUY_PAUSED=true`); salidas, trailing, sync y la OCO de TTC siguen
  operativas.

## Reproducir

```bash
uv run python manage.py evaluate_alpha --horizon 30 --output docs/alpha-first/baseline-30.json
uv run python manage.py evaluate_alpha --horizon 15 --output docs/alpha-first/baseline-15.json
uv run python manage.py evaluate_alpha --horizon 63 --output docs/alpha-first/baseline-63.json
```

## Limitaciones

- Sesgo de supervivencia: solo se miden empresas que siguen en la base.
- Cobertura de precios: si falta el cierre del ticker en la fecha exacta, la
  base usa el último cierre anterior (≤7 días) y el final el más cercano
  dentro de ±7 días.
- Muestra pequeña y régimen único (ago-nov 2026); no extrapolar.
- El baseline mide señales BUY, no el P&L real de la cartera. El P&L de los 43
  trades cerrados está en el informe de rendimiento (mediana -4,68%).
