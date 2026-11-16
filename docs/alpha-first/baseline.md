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
| Todos los BUY | 245 | -3,41 | **-3,04** | [-4,39; -2,41] |
| BUY | 137 | -3,19 | -3,25 | [-5,10; -2,41] |
| SPECULATIVE_BUY | 99 | -3,85 | -2,86 | [-5,47; +0,44] |
| STRONG_BUY | 9 | -2,05 | -5,05 | [-8,06; +5,49] |

Por cohorte mensual:

| Cohorte | n | Mediana (pp) | IC 95% |
|---|---:|---:|---|
| 2026-08 | 24 | +1,03 | [-6,03; +5,52] |
| 2026-09 | 212 | -3,41 | [-5,21; -2,82] |
| 2026-10 | 9 | +0,39 | [-3,33; +18,53] |

## Baseline preliminar: 15 sesiones

| Grupo | n | Media (pp) | Mediana (pp) | IC 95% mediana |
|---|---:|---:|---:|---|
| Todos los BUY | 346 | -1,53 | **-2,58** | [-3,76; -1,27] |
| BUY | 187 | -1,50 | -2,62 | [-3,92; -1,22] |
| SPECULATIVE_BUY | 150 | -1,56 | -1,52 | [-4,89; -0,16] |
| STRONG_BUY | 9 | -1,62 | -2,66 | [-5,66; +3,67] |

## Lectura

- El sistema **no bate a SPY** en ninguna ventana medible. La mediana de alpha
  es negativa y el IC 95% excluye cero en 15 y 30 sesiones.
- La única cohorte positiva es agosto 2026 (n=24), demasiado pequeña para
  concluir; septiembre concentra el daño (-3,41 pp, n=212). Octubre solo
  tiene 9 señales medidas a 30 sesiones: no es evidencia.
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
