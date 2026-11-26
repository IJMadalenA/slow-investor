# Etapa 06 — Validación y promoción

Objetivo: decidir si la palanca elegida se queda o se revierte, con el mismo instrumento que la eligió.

## Protocolo

1. Congelar la línea base: `tactical_report --days 90 --save` antes del cambio.
2. Aplicar la etapa elegida (03, 04 o 05) en paper.
3. Correr 30 días naturales.
4. `tactical_report --days 30 --save` y comparar contra la línea base.
5. Firmar la decisión al final de este documento.

## Tamaño de muestra

Con menos de **10 operaciones cerradas** en el periodo, el resultado no se declara: se extiende la ventana hasta alcanzar 10 o 45 días, lo que ocurra primero. Con 3 trades, una expectancy positiva es ruido.

## Tabla de comparación

| Métrica | Base | Etapa | Δ | Umbral |
|---------|------|-------|---|--------|
| `deployed_pct` medio | | | | según rama |
| `heat_peak_pct` | | | | ≤ cap nuevo |
| `fill_real` | | | | ≥ 70% si rama 04 |
| `expectancy_pct` | | | | ≥ base − 0.5 pp |
| `r_multiple` medio | | | | ≥ base |
| `max_dd_pct` | | | | ≤ base + 2 pp |
| `win_rate` | | | | informativo |
| `stop_estrecho` (autopsia) | | | | ≤ base + 10 pp |
| Incidentes de seguridad | | | | 0 |

## Incidentes de seguridad (cualquiera revierte la etapa)

- Posición FILLED sin OCO por más de un pase del Vigía.
- Re-escudo fallido o OCO huérfano no cancelado.
- Stop ejecutado con precio fuera del rango esperado sin evento registrado.
- Halt del breaker activado y no auditado.
- Cualquier operación enviada con `ALPACA_PAPER=False`.

Un incidente no se negocia con métricas de rendimiento: se revierte primero y se investiga después.

## Decisión

- **Promover**: se mantiene el cambio y se actualiza la línea base de referencia. La siguiente palanca requiere su propia etapa y su propia base.
- **Revertir**: rollback documentado en la etapa; se anota el motivo con los números.
- **Repetir**: la muestra no alcanza; se extiende la ventana sin cambiar nada.

## Registro

```
## Validación YYYY-MM-DD — etapa 0X

Operaciones cerradas: N
Periodo: desde / hasta
Resultado: PROMOVER | REVERTIR | REPETIR
Motivo: ...
Incidentes: ...
Firmado: operador
```

## Límite conocido

30 días y 10 trades no demuestran una ventaja estadística; demuestran que el cambio no rompe el sistema y no empeora la esperanza matemática de forma evidente. La ventaja real solo se juzga con la serie acumulada de validaciones, no con una sola.
