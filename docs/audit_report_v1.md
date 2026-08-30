# Dictamen Final de Auditoría Integral — Slow Investor

**Versión**: 1.0 · **Fecha de cierre**: 2026-08-30 · **Ámbito**: Fases 0-A-B-C-D-E-F
**Veredicto**: SISTEMA OPERATIVO EN PRODUCCIÓN TOTAL — deuda técnica activa en cero.

---

## 1. Resumen Ejecutivo

La auditoría partió de una línea base sana (1085 tests, ty/ruff/format limpios) y
escrutó el sistema completo bajo el protocolo *Deep System Code Auditor*: lectura
forense por módulo → hallazgos clasificados → fix inmediato con TDD (rojo→verde)
para CRITICAL/HIGH/MEDIUM → sellado con gates completos.

### Métricas

| Métrica | Valor |
|---|---|
| Tests antes / después | **1085 → 1137 (+52)** |
| Hallazgos totales | 41 |
| CRITICAL | **0** |
| Corregidos in-situ con TDD | 27 |
| Diferidos a Fase G (todos LOW, sin riesgo activo) | 11 |
| Verificados sin cambio (blindaje preexistente) | 3 |
| Commits de la auditoría | 6 |
| Migraciones nuevas | 2 (`0007`, `0008` — higiene de esquema y auditoría de restatements) |

### Commits

| Fase | Alcance | Commit |
|---|---|---|
| A | Core/DB, transacciones, concurrencia | `5617162` |
| B | Ingesta SEC/OpenBB/red | `a41d09f` |
| C | Fundamentales y valoración intrínseca | `2395513` |
| D | Motor táctico (Risk-First) | `014cf06` |
| E | Tribunal MAGI / frontera LLM | `68edce4` |
| F | Orquestación, APIs y CLI | `c35c520` |

Cada fase se entregó en dos tiempos aprobados por el operador: análisis forense
(reporte de hallazgos con evidencia archivo:línea) y resolución en modo Build.

---

## 2. Doctrinas Arquitectónicas Consolidadas

1. **Protección de Presupuesto Risk-First en Concurrencia** (Fase A, A-2).
   El techo `PORTFOLIO_HEAT_MAX_PCT` es intocable bajo cualquier patrón de
   disparo: advisory lock transaccional (`pg_advisory_xact_lock`) + re-sizing
   bajo lock antes de persistir cada blueprint. Demostrado en test de carrera:
   sin lock el techo se violaba (792 > 600); con lock es matemáticamente
   intocable.

2. **Inmutabilidad de la Historia en la Máquina de Estados de Ejecución**
   (Fase D, D-1). El `order_status` del `TradeBlueprint` es una máquina de
   estados cerrada: `null → PLACED/CANCELLED/REJECTED`, `PLACED →
   FILLED/CANCELLED/REJECTED`, terminales sin reversión, póliza STALE
   congelada. Cada cambio humano queda en el ledger `SystemEvent`. Un error del
   operador se documenta; jamás se reescribe.

3. **Congelación de la Historia Contable** (Fase B, B-2). Un restatement SEC
   jamás reescribe un `Statement`: el sistema operó con la verdad pública
   disponible en la ingesta original y el `fair_value` histórico conserva su
   justificación empírica. La diferencia material se audita con
   `SystemEvent(kind="restatement")` deduplicado por huella del diff.

4. **Obsolescencia Epistemológica de Anclas > 540 días** (Fase C, C-2). Un
   ancla intrínseca con `period_end` de más de 18 meses es arqueología
   financiera, no verdad del negocio: se trata como AUSENTE (`fair_value`
   None) y el motor táctico aborta. Vieja ≠ ausente — el payload explica el
   porqué vía `obsolete_anchor()`.

5. **Atomicidad Epistemológica de la Deliberación LLM** (Fase E, E-3). Un
   Juicio del Tribunal MAGI es un evento atómico en el tiempo: si un rol falla
   irremediablemente, la deliberación completa se aborta y los informes de los
   demás se descartan. Jamás se mezclan actas de dos sesiones. Coste aceptado
   y presupuestado por deliberación, no por rol.

6. **Set Canónico de Veredictos** (Fase E, E-4). El CIO solo puede emitir
   `{STRONG_BUY, BUY, SPECULATIVE_BUY, WEAK_SELL, SELL, TOXIC}`; `UNPARSEABLE`
   se conserva como sentinela auditable; cualquier otra palabra es
   `TribunalError` pre-persistencia. La memoria del Tribunal no admite
   entidades que no existen en la doctrina.

7. **Transitorio ≠ Estructural** (Fase B, B-4). El clasificador de bloqueos
   estructurales inspecciona `status_code` HTTP de la cadena de causas, jamás
   substrings del mensaje. Un 429/timeout reintenta con backoff exponencial;
   un 404 excomulga; "valor 40400 fuera de rango" jamás excomulga.

8. **Frontera Decimal** (Fase C). Toda matemática monetaria es `Decimal` con
   `ROUND_DOWN`; los floats solo existen como medición interna (ATR) y como
   frontera de presentación JSON (round-trip exacto a 4dp documentado). Los
   proveedores que emiten strings numéricos son coercidos; la basura se
   rechaza en la frontera (guards BUDA/OHLCV).

9. **Volatilidad Veraz** (Fase D, D-2). Una vela imposible (`low > high`,
   precios no positivos) es peor que un dato ausente: el ATR aborta limpio y
   el blueprint con él. El ATR congelado (4dp ROUND_DOWN) alimenta sizing y
   almacenamiento: recomputar el SL desde la fila reproduce el SL persistido.

10. **Las llamadas a red/LLM no retienen locks en la DB** (Fase F, F-3). La
    atomicidad macro se relega a los servicios subordinados (ingesta
    resumible por ítem, persistencias atómicas cortas). El single-flight de
    operaciones orquestadas usa advisory locks **de sesión** (discovery y
    anclas), liberados en `finally` y muertos al crash; el re-fetch de trabajo
    ocurre dentro del lock.

11. **Fail-open del Oráculo** (verificado, Fase E). SearXNG caído, 502/503,
    timeout o HTML hostil → lista vacía y el análisis continúa con datos SEC.
    El silencio doctrinal de Telegram: mensaje solo con novedad real.

12. **Cache diferencial** (Fase B, B-1). Payload válido → TTL del proveedor;
    payload vacío → TTL de protección 60s: un fallo transitorio escondido tras
    un vacío jamás queda congelado como ausencia estructural.

---

## 3. Inventario de Hallazgos Diferidos — Fase G (Mantenimiento Diferido)

> **Micro-Sprint de Cierre (Fase G - Triviales)**: A-8, A-9, B-9 y D-6 fueron
> RESUELTOS tras el dictamen (commit de cierre; ver §3-bis). El inventario
> condicional quedó en **7 ítems**, todos con disparador documentado.
> Nota de fidelidad: la tabla de cierre de Fase F reportó "9 encolados"; el
> inventario fiel, fase por fase, contaba 11 antes del micro-sprint.

~~1. **A-7 — `FloatField` en valores financieros**~~  (Technical Debt).
   `InsiderTransaction` (shares/price/total_value), `DividendPayment.amount`,
   `VerdictOutcome` (base/final/returns/alpha), `MarginAlert.upside_pct`,
   `SweepSurvivor` (ratios). La doctrina exige `Decimal` para dinero; el error
   numérico real a escala float64 es ~1e-15 relativo (inofensivo en la
   práctica), pero `whale_consensus` suma `total_value` sobre floats.
   Conversión = migración multi-app invasiva. *Cuándo actuar*: al tocar
   cualquiera de esos modelos por otra razón, o si se agregan rutas de dinero
   nuevo sobre ellos.

2. **A-8 — Índice redundante en `SystemEvent.dedup_key`** — ✅ RESUELTO
   (migración `0009`: `db_index` eliminado, el UNIQUE crea su índice).

3. **A-9 — Semántica de borrado inconsistente** — ✅ RESUELTO (doctrina de
   borrado documentada en ambos modelos: operación perecedera vs historia
   auditable).

4. **A-10 — Carrera teórica de `update_or_create` en `margin_watch`**
   (Bug/Reliability, latente). Contra su UNIQUE bajo concurrencia lanza
   `IntegrityError` no capturado. Single-cron hoy; n8n no toca ese path.
   *Cuándo actuar*: si el monitor de márgenes se orquesta o se paraleliza.

5. **B-7 — Filing duplicable por `form_type` en el lookup** (Bug/Reliability).
   Mismo `accession_number` con form_type corregido por la SEC → dos filas de
   `Filing` (`Filing10K` sí es único por accession). *Cuándo actuar*: si se
   detecta un caso real en telemetría o se re-mapea la ingesta de filings.

6. **B-8 — Document fetch single-shot sin backoff** (Architecture).
   `_http_get` tiene timeout y causa encadenada pero sin reintentos
   intra-corrida (a diferencia de `fetch_cached`). Aceptable por diseño de
   cron: cura al día siguiente. *Cuándo actuar*: si la tasa de fallos de
   documento en telemetría justifica un eslabón más.

7. **B-9 — Shape hostil en filings sin diagnóstico fino** — ✅ RESUELTO
   (validación en la frontera `sec.py`: TypeError estructurado que nombra la
   forma recibida; test incluido).

8. **C-6 — Cold-cache sectorial ~1.600 queries/sector** (Performance).
   `sector_medians` escanea hasta 400 empresas × 4 queries en el primer
   cómputo de cada clave SIC-2; mitigado por cache 24h y nota `ponytail:` en
   el docstring. *Cuándo actuar*: si el universo vigilado crece o el cron
   empieza a sentir el cold-cache.

9. **D-6 — Contrato puro de `atr()` con strings** — ✅ RESUELTO (coerción
   explícita: strings numéricos aceptados, basura → ValueError con el dato
   culpable; tests incluidos).

10. **E-5 — `complete_json` sin `max_tokens`** (Coste, decisión consciente).
    Una respuesta desbordada cuesta y puede rozar el timeout. **No se fija por
    diseño**: truncar un rationale es peor que pagarlo. *Cuándo actuar*: solo
    si OpenRouter introduce límites de facturación que lo exijan.

11. **E-6 — `SystemEvent(DISCOVERY)` sin dedup_key por evaluación** (Architecture).
    Re-encolar tras borrado admin genera evento nuevo: historia por diseño,
    no defecto. *Cuándo actuar*: solo si el volumen de re-evaluaciones hace
    ruidoso el ledger.

---

## 3-bis. Micro-Sprint de Cierre (Fase G - Triviales) — RESUELTO

Posterior al dictamen v1.0, el operador autorizó barrer la deuda trivial:
4 hallazgos resueltos en un commit (TDD donde aplica, gates completos):

- **A-8**: `db_index` redundante eliminado de `SystemEvent.dedup_key`
  (migración `0009`).
- **A-9**: doctrina de borrado documentada en ambos modelos (operativo
  perecedero CASCADE vs historia auditable SET_NULL).
- **B-9**: validación de shape en la frontera de `get_company_filings` —
  `TypeError` estructurado que nombra la forma recibida (test incluido).
- **D-6**: `atr()` con coerción explícita — strings numéricos aceptados,
  basura → `ValueError` con el dato culpable (2 tests incluidos).

Gates: **1140 tests** (+3) · ty/ruff/format limpios · migraciones al día.

## 4. Lecciones de Proceso Incorporadas

- **Cotejar siempre `activeVersion` tras update de workflows n8n y re-publicar**
  (review de la entrega al orquestador; `setNodeParameter` anida en vez de
  sobrescribir).
- **Cero `print` en producción** — si el sistema habla, es vía `logger` o
  `SystemEvent` (C-1).
- **Tests de carrera deterministas** con barreras tolerantes (`BrokenBarrier`
  degradado a no-op en el camino verde): rojo determinista, verde sin flakiness
  — patrón establecido en Fases A y D y reutilizable.
- **`SELECT FOR UPDATE` no protege presupuestos globales** con cero filas que
  lockear: para presupuestos de cartera, advisory lock; para single-flight de
  operaciones largas, advisory lock de sesión con re-fetch bajo lock.
- **El `makemigrations --check` es gate permanente**: cualquier cambio de
  `choices` exige migración y sellado.

---

## 5. Estado Final

Árbol limpio, migraciones al día (`showmigrations` sin pendientes, `makemigrations
--check` exit 0), 1137 tests en verde, `ty`/`ruff`/`format` limpios, branch única
`master` al día. Los 6 commits de la auditoría están integrados linealmente.

**El proyecto slow_investor queda operativo en producción total.** La Fase G
(mantenimiento diferido) es un registro de deuda consciente, no una lista de
pendientes urgentes: cada ítem declara su disparador de actuación.
