# Motor de Descubrimiento — Puntuación, Jerarquía y Techo (Fase 57-Bis)

Documento de referencia del Bloque C endurecido. Si en el futuro hay que
retocar umbrales, destilar la fórmula o escalar el motor, empezar por aquí.

## Pipeline completo

```
SupplierMention (grafo proveedor→cliente de los 10-Ks)
  │  1 query plana, agrupación local por nombre normalizado
  ▼
centrality_candidates()          apps/supply_chain/services/discovery.py
  │  RESUELVE PRIMERO (exacto O(1) vía dict, luego fuzzy contains
  │  bidireccional), fusiona variantes del mismo proveedor en un solo
  │  nodo y SOLO DESPUÉS filtra in-degree ≥ MIN_IN_DEGREE (2).
  │  - clave ambigua (≥2 empresas)     → rejected (no unívoca)
  │  - clave sin cotización en EE.UU.  → unresolvable (no es rechazo)
  ▼
run_discovery_scanner()
  ├── higiene: veredicto < VERDICT_FRESH_DAYS (180d) o IngestionBlock → descarte
  ├── sustancia: passes_substance() — FCF yield > 8% · D/E < 1 · mcap ≤ $50B ·
  │   SIC financiero excluido (reusa _db_metrics del screener; puede tocar
  │   SEC vía dei_shares_outstanding si el statement no trae shares)
  ├── ruido: get_company_news (SearXNG) — ≥ NOISE_MAX (4) titulares = "de moda" → descarte
  └── discovery_score + enqueue (OneToOne por empresa: idempotente)
  ▼
DiscoveryQueue (PENDING)
  ▼
process_discovery_queue(limit=5)  comando: python manage.py process_discovery_queue
  │  cap por CORRIDA: effective = max(1, min(limit, DISCOVERY_RUN_CAP=5))
  │  orden: -discovery_score, -centrality_score, -created_at
  │  evaluate_and_record(ticker, source="discovery")  ← vía única del Tribunal
  │  veredicto emitido (incluso TOXIC) → EVALUATED + SystemEvent(DISCOVERY)
  │  fallo técnico → REJECTED (terminal; remedio: borrar fila en admin → re-encola)
  ▼
Telegram:  ⭐ top-5 semanal   •  resto   ⛔ fallos técnicos
```

## La puntuación (`discovery_score`)

**Filosofía**: jerarquía, jamás veredicto ni filtro. Un score bajo significa
"después", no "no". No existe techo semanal: si hay 10 candidatos
extraordinarios, se informan 10 — el cap de 5 es SOLO protección por corrida
contra una quiebra de la API de OpenRouter.

```
score = min(centralidad, 10) × 10          → hasta 100   (clientes distintos)
      + min(max((fcf_yield − 0.08) × 500, 0), 30)  → hasta 30   (exceso de FCF)
      + min(max((1 − D/E) × 30, 0), 20)          → hasta 20   (colchón deuda)
      + max((4 − ruido) × 3, 0)                  → hasta 12   (silencio mediático)
```

Ejemplos calibrados:
- Fabrinet ideal: 3 clientes, FCF 10%, D/E 0.4, 0 titulares → `30 + 10 + 18 + 12 = 70`
- Cuello extremo: 10+ clientes, FCF 50% (satura), sin deuda, silencio total → `100 + 30 + 20 + 12 = 162` (máximo teórico)
- Aprobado justo: 1×10 + 0 + 0 + 3 = 13

## El top-5 semanal (`weekly_top_ids`)

- Consulta **viva**: las EVALUADAS con `processed_at ≥ now−7d`, ordenadas por
  `-discovery_score, -centrality_score, -processed_at, -created_at` (el último
  tie-break garantiza determinismo total), top `WEEKLY_TOP_N = 5`.
- El tier se congela en el `SystemEvent` del momento de evaluación
  (`payload.tier ∈ {top, secondary}`); el score queda registrado para
  re-ranking posterior. La historia no se reescribe: si el top de hoy desplaza
  al del lunes, el evento del lunes conserva su tier original y el top actual
  siempre se recalcula on-demand.

## Guía de retoque — qué constante tocar para qué

| Síntoma / intención | Constante | Valor actual | Efecto |
|---|---|---|---|
| El radar se salta proveedores con 2 clientes justos | `MIN_IN_DEGREE` | 2 | Bajar a 1 = ruido masivo; no recomendado |
| Empresas "de moda" colando | `NOISE_MAX` | 4 | Bajar a 3 exige más silencio |
| Demasiados descartes por FCF | `FCF_YIELD_MIN` | 0.08 | Bajar relaja la sustancia |
| Quieres ver mega-caps | `MAX_MARKET_CAP` | 50e9 | Subir; cuidado: anula "ocultas" |
| Cooldown de re-descubrimiento | `VERDICT_FRESH_DAYS` | 180 | Subir = más paciencia con conocidas |
| Protección de corrida | `DISCOVERY_RUN_CAP` | 5 | Subir solo si OpenRouter aguanta |
| Tamaño del top destacado | `WEEKLY_TOP_N` | 5 | Cosmético: cuántos ⭐ por semana |
| Fórmula del score | `SCORE_*` en discovery.py | ver tabla arriba | Los caps evitan que un componente domine |

## Techos conocidos y vías de escala (ponytail)

1. **Resolución difusa O(nombres × empresas)** sobre strings precomputados.
   A ~100x del corpus actual: columna normalizada materializada en Postgres
   + GROUP BY nativo, o `pg_trgm` + índice GIN para el fallback difuso.
2. **Colisiones del normalizador**: sufijos legales ("Co", "Ltd") se purgan;
   dos empresas distintas que colapsen al mismo nombre → descartadas como
   ambiguas (comportamiento seguro, jamás evalúa la equivocada).
3. **`_db_metrics` puede tocar SEC** (fallback `dei_shares_outstanding`,
   cacheado, timeout defensivo) por candidato sin shares declarados.
4. **SearXNG sin rate-limit propio** entre supervivientes — interno y
   defensivo; si el corpus crece, añadir `time.sleep` cortesía.
