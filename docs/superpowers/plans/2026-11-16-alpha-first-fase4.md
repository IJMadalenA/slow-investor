# Fase 4 — Validación v3 y desbloqueo condicionado

> **Para agentes:** usar `executing-plans` para implementar este plan tarea a tarea. Los checkboxes son el estado.

**Goal:** medir v3 en shadow forward, calcular los gates de 30/63 sesiones y documentar la decisión de tamaño sin abrir órdenes.

**Architecture:** las señales v3 se generan en modo medición (`source=shadow:v3`), se aíslan de la memoria/outcomes operativos y se simulan como `ShadowTrade`. Un comando `alpha_gate` calcula los umbrales de la spec y emite GO/NO-GO; nunca descongela solo.

**Tech Stack:** Django 5.2, management commands, `apps/supply_chain/services/alpha.py`, `apps/tactics/services/shadow.py`, PostgreSQL.

---

## Restricciones

- `TACTICAL_BUY_PAUSED=true` durante toda la fase. Ninguna tarea emite órdenes.
- No se añaden proveedores de datos.
- Prompt v3 congelado durante la cohorte; cualquier cambio invalida la muestra.
- Presupuesto: máximo 100 señales v3 (~$3,20 a $0,032/señal). Si el coste medido supera $0,02, se registra y se reduce el lote; no se oculta.
- La cohorte es forward-only. No se re-ejecuta el LLM sobre señales históricas para “fabricar” 30 sesiones.
- Si no se alcanzan 30 trades shadow, se extiende la fase; no se baja el listón.

---

## Mapa de archivos

| Archivo | Responsabilidad |
|---|---|
| `apps/supply_chain/services/measurement.py` (nuevo) | Prefijos `experiment:`/`shadow:` y helper `is_measurement_source` |
| `apps/tactics/services/shadow.py` | Crear shadows desde veredictos; reporte por prefijo |
| `apps/supply_chain/management/commands/v3_shadow_scan.py` (nuevo) | Ejecutar v3 sobre candidatos BUY y persistir `shadow:v3` |
| `apps/supply_chain/management/commands/alpha_gate.py` (nuevo) | Calcular gates 30/63 y emitir GO/NO-GO |
| `apps/supply_chain/services/lessons.py` y consumidores | Excluir `shadow:` del ciclo operativo |
| `tests/test_measurement_sources.py` (nuevo) | Aislamiento de fuentes |
| `tests/test_v3_shadow_scan.py` (nuevo) | Escaneo sin órdenes, coste y creación de shadow |
| `tests/test_alpha_gate.py` (nuevo) | Umbrales y GO/NO-GO |
| `docs/alpha-first/fase4-validacion.md` (nuevo) | Informe interino/final |

---

## Task 1: Aislar las fuentes de medición

**Files:**
- Create: `apps/supply_chain/services/measurement.py`
- Modify: `apps/supply_chain/services/lessons.py`, `outcomes.py`, `weekly_report.py`, `margin_watch.py`, `stress.py`, `inflections.py`, `sweep.py`, `discovery.py`, `intrinsic.py`, `blueprint.py`
- Test: `tests/test_measurement_sources.py`

- [ ] **Step 1: Crear el helper**

```python
# apps/supply_chain/services/measurement.py
from django.db.models import Q

MEASUREMENT_PREFIXES = ("experiment:", "shadow:")


def is_measurement_source(source: str) -> bool:
    return source.startswith(MEASUREMENT_PREFIXES)


def exclude_measurement(qs):
    """Excluye experimentos y cohortes shadow del ciclo operativo."""
    return qs.exclude(
        Q(source__startswith="experiment:") | Q(source__startswith="shadow:")
    )
```

- [ ] **Step 2: Sustituir los filtros duplicados**

En cada consulta que hoy hace `.exclude(source__startswith="experiment:")`, usar:

```python
from apps.supply_chain.services.measurement import exclude_measurement

qs = exclude_measurement(qs)
```

Mantener `experiment:` excluido y añadir `shadow:`.

- [ ] **Step 3: Test de aislamiento**

```python
def test_measurement_source_covers_experiment_and_shadow() -> None:
    assert is_measurement_source("experiment:v3")
    assert is_measurement_source("shadow:v3")
    assert not is_measurement_source("n8n")
```

- [ ] **Step 4: Verificar**

```bash
uv run pytest -q --no-cov tests/test_measurement_sources.py tests/test_lessons.py tests/test_shadow_ledger.py
```

Expected: verde. Los consumidores operativos ya no leen `shadow:v3`.

---

## Task 2: Crear shadows v3 desde candidatos BUY

**Files:**
- Modify: `apps/tactics/services/shadow.py`
- Create: `apps/supply_chain/management/commands/v3_shadow_scan.py`
- Test: `tests/test_v3_shadow_scan.py`

- [ ] **Step 1: Extraer la creación de un shadow**

Añadir en `shadow.py`:

```python
def create_shadow_for_verdict(
    verdict,
    *,
    strategy_version: str,
    signal_version: str,
    mode: str = ShadowTrade.Mode.LIVE,
) -> ShadowTrade | None:
    """Crea un shadow para un veredicto concreto; no crea órdenes."""
```

Debe reutilizar la lógica de `create_retro_shadows` (entrada en la sesión siguiente, ATR, gate, sizing) sin duplicarla. `create_retro_shadows` pasa a llamar a esta función.

- [ ] **Step 2: Comando de escaneo**

```python
class Command(BaseCommand):
    help = "Ejecuta v3 sobre candidatos BUY y crea shadows; no opera."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)
        parser.add_argument("--date", help="YYYY-MM-DD; por defecto hoy")
        parser.add_argument("--dry-run", action="store_true")
```

Flujo:

1. Seleccionar `TribunalVerdict` BUY de `source` operativo (`n8n`, `evaluate`) de la fecha, sin shadow v3.
2. Para cada ticker: `run_tribunal(ticker, prompt_version="v3", routing=True, use_memory=False)`.
3. Persistir con `record_verdict(..., source="shadow:v3")`.
4. Crear `ShadowTrade` con `strategy_version="v3"`, `signal_version="v3"`, `mode=LIVE`.
5. Registrar coste; si `estimated_cost > 0.02`, crear `SystemEvent` y seguir con el lote reducido.
6. `--dry-run` no persiste nada.

- [ ] **Step 3: Test**

- Un veredicto BUY genera un `ShadowTrade` v3 y **ningún** `TradeBlueprint`/`Position`.
- El comando no instancia `AlpacaService`.
- Dos ejecuciones no duplican el shadow (unique `verdict/strategy_version/mode`).
- `--dry-run` deja la DB intacta.

- [ ] **Step 4: Verificar**

```bash
uv run pytest -q --no-cov tests/test_v3_shadow_scan.py tests/test_shadow_ledger.py
```

Expected: verde; `TradeBlueprint.objects.filter(order_status="PLACED").count() == 0`.

---

## Task 3: Comando de gates

**Files:**
- Create: `apps/supply_chain/management/commands/alpha_gate.py`
- Test: `tests/test_alpha_gate.py`

- [ ] **Step 1: Contrato**

```bash
uv run python manage.py alpha_gate --version v3 --mode shadow --horizon 30
uv run python manage.py alpha_gate --version v3 --mode shadow --horizon 63
```

Salida JSON + tabla:

```json
{
  "version": "v3",
  "horizon": 30,
  "n_trades": 0,
  "n_buy_signals": 0,
  "median_alpha": null,
  "ci_low": null,
  "ci_high": null,
  "hit_rate": null,
  "max_drawdown": null,
  "profit_factor": null,
  "mean_cost": null,
  "gates": {"trades": false, "signals": false, "alpha": false, "hit": false, "dd": false, "pf": false, "cost": false},
  "decision": "NO-GO"
}
```

- [ ] **Step 2: Cálculo**

- Trades: `ShadowTrade` cerrados de `strategy_version="v3"`.
- Señales: `VerdictOutcome`/`ShadowTrade` con señal BUY medida al horizonte.
- Alpha: `bootstrap_ci` de `alpha_pct` (ya existe en `alpha.py`).
- DD: curva de equity de los shadows; PF monetario.
- Coste: media de `TribunalVerdict.estimated_cost` de `source=shadow:v3`.
- Incidencias: `SystemEvent` de error en la ventana de 2 semanas.

- [ ] **Step 3: Nunca descongelar**

El comando **no** modifica `TACTICAL_BUY_PAUSED` ni `TACTICAL_STRATEGY_VERSION`. Solo escribe el JSON y un `SystemEvent` con `gate=phase4` y la decisión.

- [ ] **Step 4: Test**

- Con 29 trades -> `NO-GO` por trades.
- Con 30 trades y alpha negativo -> `NO-GO` por alpha.
- Con todos los umbrales -> `GO` pero el flag sigue `true`.
- IC inferior <= 0 -> `NO-GO`.

- [ ] **Step 5: Verificar**

```bash
uv run pytest -q --no-cov tests/test_alpha_gate.py
```

Expected: verde.

---

## Task 4: Operativa de la cohorte

**Files:**
- Create: `docs/alpha-first/fase4-validacion.md`
- Modify (si se aprueba): workflow n8n de escaneo diario, sin órdenes

- [ ] **Step 1: Ejecución manual inicial**

Durante la primera semana, ejecutar a mano tras el cierre:

```bash
uv run python manage.py v3_shadow_scan --limit 20
uv run python manage.py alpha_gate --version v3 --mode shadow --horizon 30
```

Registrar en `fase4-validacion.md`: fecha, señales, coste, errores y estado de la cohorte.

- [ ] **Step 2: Programación**

Solo si la ejecución manual es estable dos semanas: crear un workflow n8n que llame al comando una vez al día, después del cierre, con `--limit 20`. No debe generar blueprints ni órdenes.

- [ ] **Step 3: Parada**

Si el coste medio supera $0,02 o hay dos fallos consecutivos del proveedor, parar el escaneo y registrar el incidente. No se baja el umbral.

---

## Task 5: Informe y decisión

**Files:**
- Create: `docs/alpha-first/fase4-validacion.md`
- Modify: `docs/alpha-first/fase2-auditoria.md` solo si cambian cifras

- [ ] **Step 1: Informe interino (30 sesiones)**

Incluir:

- n de trades cerrados y señales BUY medidas.
- Alpha mediano vs SPY con IC 95%.
- Hit rate, max DD, PF, coste medio.
- Incidencias operativas.
- Tabla de gates y decisión.

- [ ] **Step 2: Informe final (63 sesiones)**

Mismo formato, más alpha objetivo > +2 pp. No se puede saltar el interino.

- [ ] **Step 3: Decisión documentada**

- Gate interino -> 25% del tamaño durante 4 semanas.
- Gate final -> 50% durante 4 semanas.
- 100% solo con alpha positivo sostenido y DD < 5%.
- Si falla: extender shadow, no bajar el listón.

- [ ] **Step 4: Verificación final**

```bash
uv run pytest -q --no-cov
uv run ruff check .
uv run ty check
```

Expected: suite verde, ruff/ty limpios.

---

## Criterios de aceptación

- [ ] `shadow:v3` está aislado de memoria, outcomes, monitor y blueprints.
- [ ] `v3_shadow_scan` no crea `TradeBlueprint` ni `Position` ni órdenes.
- [ ] `alpha_gate` calcula 30/63 y nunca cambia flags.
- [ ] La cohorte tiene 30 trades cerrados y ≥100 señales BUY medidas a 30 sesiones.
- [ ] El informe interino existe y la decisión está registrada.
- [ ] El coste medio está dentro del cap o la fase se detiene.

---

## Fuera de alcance

- Descongelar compras.
- Cambiar el prompt v3 durante la cohorte.
- Añadir proveedores de datos.
- Implementar el gate final antes de que maduren 63 sesiones.
- Sustituir el benchmark SPY por equal-weight o sector-neutral.
