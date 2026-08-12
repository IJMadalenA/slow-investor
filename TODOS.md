# TODOS — slow-investor

Deferred items de la review de arquitectura (fase 1). Formato: What / Why / Pros / Cons / Context / Depends.

## 1. Precios de mercado (openbb-yfinance)

- **What:** Endpoint de precios históricos/actuales vía openbb-yfinance (gratis, sin key).
- **Why:** SEC XBRL no trae precios; múltiplos de valuación y backtesting los necesitan.
- **Pros:** Desbloquea análisis de valuación completo; provider gratis; mismo patrón fetch_cached.
- **Cons:** Un provider más; yfinance no es fuente "oficial" (ok para referencia).
- **Context:** Añadir openbb-yfinance a deps; app `prices` o extensión de fundamentals; caché DB.
- **Depends:** Nada.

## 2. Empaquetado MCP server

- **What:** Servidor MCP (fastmcp) que expone cada service como tool para agentes LLM (Claude/Cursor).
- **Why:** Misión del proyecto: data engine consumible por agentes locales.
- **Pros:** Reusa services 1:1 (diseño actual lo hace mecánico); OpenAPI ninja da los schemas.
- **Cons:** Proceso entrypoint extra; dep fastmcp; tests de tools.
- **Context:** Cada service puro + SchemaOut ninja = tool MCP. Entrypoint `mcp_server.py`.
- **Depends:** Nada (services listos).

## 3. Capa normalizada FMP/Polygon

- **What:** openbb-fmp como segunda fuente para métricas cross-company estandarizadas.
- **Why:** XBRL SEC es crudo (tal como reporta la empresa); comparables entre empresas requieren normalización.
- **Pros:** Ratios y métricas listos; proveedor barato.
- **Cons:** API key + rate limits; vendor lock-in parcial.
- **Context:** Patrón provider en ingestion ya soporta fetcher inyectable.
- **Depends:** Decisión de proveedor (FMP vs Polygon) cuando se necesite.

## 4. Redis cache

- **What:** Reemplazar cache DB-file/LocMem por Redis.
- **Why:** QPS alto o múltiples workers/instancias compartiendo caché.
- **Pros:** Invalida TTL reales compartidos; rendimiento.
- **Cons:** Un servicio más en compose; mantenimiento.
- **Context:** `fetch_cached` usa cache framework de Django — cambio de backend, no de código (`ponytail:` ceiling en client.py).
- **Depends:** Solo si el QPS lo exige.

## 5. Supply-chain mapping

- **What:** App de relaciones empresa↔empresa (clientes/proveedores) extraídas de textos 10-K.
- **Why:** Misión original del proyecto: mapeo de cadenas de suministro para Deep Value.
- **Pros:** Núcleo del valor del producto.
- **Cons:** Requiere extracción de texto + LLM (dependencia no definida en stack); modelo de datos sin diseñar.
- **Context:** Necesita: endpoint document (item 6), decisión de LLM (local vs API), diseño de modelo Relationship.
- **Depends:** Items 6 y 7.

## 6. Endpoint document (texto completo de filing)

- **What:** GET del texto completo 10-K/10-Q (modelo FilingDocument ya existe, sin endpoint).
- **Why:** Base para extracción de texto (supply-chain, análisis cualitativo).
- **Pros:** Modelo ya migrado; solo falta cablear `obb.regulators.sec.htm_file`.
- **Cons:** Respuestas grandes (MBs); paginación/streaming a decidir.
- **Context:** `htm_file` de openbb-sec solo recibe kwargs (URL) — verificar firma exacta con red antes de implementar.
- **Depends:** Verificación de API de openbb (sin red no se pudo).

## 7. Metadatos de Company (symbol_map)

- **What:** Llenar cik/name/sic/exchange de Company.
- **Why:** Hoy quedan en blanco: la respuesta de filings de SEC no incluye metadata del emisor.
- **Pros:** Entradas más ricas; cik habilita consultas directas EDGAR por entidad.
- **Cons:** Fuente a decidir (company_tickers.json de SEC vs openbb equity profile).
- **Context:** Descargar company_tickers.json de SEC (gratis, completo) y mapear en ingestión.
- **Depends:** Nada.
