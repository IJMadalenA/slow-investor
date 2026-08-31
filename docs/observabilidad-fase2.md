# Ecosistema de Observabilidad — Fase 2: GlitchTip (Autopsia de Código) + Panel de Mando

Autopsia de código: cada excepción no capturada de Django llega a GlitchTip
(compatible Sentry) con su traceback completo. GlitchTip corre aislado en la
red de observabilidad; Django le envía eventos por la red interna de Docker
(jamás por el host). Mínima superficie de ataque: solo `glitchtip-web` expone
`8604` al host; su DB y Redis son internos sin puertos.

Panel de Mando: el índice del admin de Django (`/admin/`) ahora abre con
enlaces directos a los 4 centinelas (Kuma, GlitchTip, n8n, Teable).

---

## 1. Despliegue de los nuevos servicios

```bash
# Levantar el stack GlitchTip (aislado, junto a Kuma)
docker compose -f docker-compose.observability.yml up -d

# Verificar (4 contenedores nuevos, healthy)
docker ps --filter name=glitchtip
```

Servicios añadidos:

| Contenedor | Rol | Puertos al host |
|---|---|---|
| `glitchtip-db` | Postgres 15 (eventos, proyectos) | **ninguno** |
| `glitchtip-redis` | Broker Celery (transitorio) | **ninguno** |
| `glitchtip-web` | UI + API (recepción de eventos) | `8604:8000` |
| `glitchtip-worker` | Celery worker + beat (procesado/alertas) | **ninguno** |

---

## 2. Usuario inicial y proyecto Django

1. Abrir `http://localhost:8604`.
2. **Create your account** (usuario/password locales de GlitchTip).
3. Crear la **organización** (p. ej. `slow-investor`).
4. Crear el **proyecto**: nombre `django`, plataforma **Django**.
5. Anotar el **ID del proyecto** y la **clave pública (DSN key)** de la
   pantalla de configuración del proyecto.

---

## 3. Doctrina del DSN (CLAVE) — `localhost` NO funciona desde Django

La UI de GlitchTip genera un DSN apuntando a `localhost`:

```
http://<clave_publica>@localhost:8000/<id_proyecto>
```

Ese DSN es válido **solo desde el host**. Dentro de Docker, Django no conoce
`localhost:8000` de GlitchTip: debe usar el DNS interno del contenedor.
**Traducción** en el `.env` del proyecto (raíz):

```bash
SENTRY_DSN=http://<clave_publica>@glitchtip-web:8000/<id_proyecto>
```

- Host: `glitchtip-web` (resolución DNS por la red compartida
  `slow_investor_default`) — el evento viaja por la red interna, jamás por el
  host.
- El **puerto interno es 8000** (no 8604: ese es el mapeo del host).
- Tras escribir el `.env`: `docker compose restart web`.

Doctrina del SDK (ya implementada en `config/settings/base.py`): **si
`SENTRY_DSN` no existe o está vacío, Django arranca idéntico y no reporta a
nadie**. El SDK solo se inicializa si hay DSN; `traces_sample_rate=0` (solo
excepciones, cero overhead de tracing).

Verificación de integración:

```bash
# La web debe arrancar limpio (sin DSN o con DSN)
docker compose logs web --tail 5
# Con DSN activo: cualquier excepción 500 real aparecerá en GlitchTip → Issues
```

---

## 4. Alertas de GlitchTip por Telegram (vía Webhook)

GlitchTip no tiene integración nativa de Telegram: la ruta doctrinal es
**Webhook → n8n → Telegram** (n8n ya tiene el bot configurado del WF 03).

### 4.1 Workflow receptor en n8n (Webhook → Telegram)

1. Crear un workflow nuevo en n8n (`http://localhost:5681`):
   - Nodo **Webhook**: método `POST`, path `glitchtip-alert`.
   - Nodo **Telegram** (reutilizar las credenciales del bot existente):
     chat id destino, texto:
     `🩸 GLITCHTIP [{{ $json.project_name }}]: {{ $json.event.title }}`
2. **Activar** el workflow y anotar la URL de producción:
   `http://localhost:5681/webhook/glitchtip-alert`.
3. Exportarlo a `infrastructure/n8n/` (convención del repo) y guardarlo como
   handler compartido.

### 4.2 Alerta en GlitchTip

1. En GlitchTip: proyecto `django` → **Settings → Alerts** → habilitar.
2. **Alert mechanism**: `Webhook`.
3. **URL**: la URL de producción del webhook n8n.
   (Desde GlitchTip-contenedor a n8n-contenedor también existe DNS interno:
   `http://n8n:5678/webhook/glitchtip-alert` — recomendado, red interna.)
4. Guardar → cualquier issue nuevo dispara el Telegram.

---

## 5. Prueba de fuego (autopsia end-to-end) — verificador VALIDADO

1. Con `SENTRY_DSN` traducido y el contenedor recreado
   (`docker compose up -d --force-recreate web` — un `restart` NO recarga el
   `env_file`).
2. Disparar una señal real dentro del proceso de Django:
   ```bash
   docker compose exec web python manage.py shell -c \
     "import sentry_sdk; sentry_sdk.capture_message('prueba de autopsia — Fase 2')"
   ```
   (sin salida es normal: el envío es asíncrono y silencioso).
3. Verificar: GlitchTip (`http://localhost:8604`) → proyecto → **Issues** →
   `prueba de autopsia — Fase 2`.
4. Con las Alertas configuradas (§4): verificar el Telegram.

Nota: los endpoints de la API responden las caídas con errores MANEJADOS
(404 estructurado) — jamás generan 500, así que el `capture_message` es el
único verificador determinista. Los 500 reales llegarán solos cuando ocurran.

---

## 6. Configuración final de Alertas (UI de GlitchTip, 2 min)

Con el proyecto creado y el evento de prueba visible:

1. GlitchTip → proyecto `slow-investor` → pestaña **Alerts** → botón
   **Enable alerts**.
2. **Create project alert** (o editar la existente):
   - **Environment**: All environments (o `slow-investor`, el tag que ya envía
     el SDK).
   - **Timespan**: 1 minute.
   - **Quantity**: 1 (alertar con el primer evento — doctrina: cualquier
     excepción no capturada es crítica).
   - **Interval**: 1 minute.
   - **Alert mechanism**: **Webhook**.
   - **Service URL**: `http://n8n:5678/webhook/glitchtip-alert` (DNS interno
     de Docker — GlitchTip y n8n comparten la red de observabilidad y n8n
     está en ella... ver nota de redes abajo).
3. **Create project alert**. Desde ese momento, cada issue NUEVO dispara el
   POST al workflow 13 y el Telegram sale solo.

> **Nota de redes (verificada en vivo)**: el webhook n8n de producción vive
> en el puerto interno `5678` (`http://n8n:5678/webhook/...`). CRÍTICO: el
> **glitchtip-worker** es quien EMITE los webhooks de alerta — debe estar
> conectado a `slow_investor_default` además de `observability_network` (el
> compose ya lo define así). Sin esa red: `Name or service not known` y el
> Telegram jamás sale, aunque la alerta se dispare correctamente en el worker.
> La interna es la doctrina correcta (mínima superficie, sin salir de Docker).

### ⚠️ Requisito: `GLITCHTIP_ALLOW_PRIVATE_IPS` (ya aplicado en el compose)

GlitchTip v6 valida los webhooks contra SSRF: **rechaza URLs que resuelven a
IPs privadas** con un 422 que la UI muestra como `[object Object]`. Nuestro
webhook apunta a `n8n` (IP interna de Docker) — un falso positivo en una red
local cerrada de operador único. El compose ya define
`GLITCHTIP_ALLOW_PRIVATE_IPS: "true"` en `glitchtip-web` (validator del
formulario) y `glitchtip-worker` (emisor real). Sin esta variable, la creación
de la alerta webhook falla en silencio.

### Estado al cierre de esta fase

| Verificación | Comando/Comprobación | Esperado |
|---|---|---|
| Recepción de eventos | `capture_message` (§5) | Issue en GlitchTip |
| Relay a Telegram | mismo comando tras configurar §6 | `🩸 GLITCHTIP [django] ...` en Telegram |
| Cadena de fallos de workflows | WF 99 → POST `/alerts/error` | SystemEvent + Telegram |
| Supervivencia | `docker compose stop web` → Kuma | Alerta Down + recuperación |

---

## Arquitectura

---

## Notas de la implementación (Fase 2)

- **Puerto host 8604** (no 8080): el esquema 86xx del proyecto evita colisiones
  con otros stacks Docker de la máquina (8080 estaba ocupado por otro proyecto).
- **`SECRET_KEY`**: GlitchTip v6 lee la variable `SECRET_KEY` estándar — el
  compose define `SECRET_KEY: "${GLITCHTIP_SECRET_KEY:-...}"` (el override del
  `.env` del host sigue llamándose `GLITCHTIP_SECRET_KEY`).
- **Project name `slow-investor-observability`**: separa este stack del compose
  principal y elimina el warning de orphans. Los volúmenes están anclados a sus
  nombres reales (`slow_investor_uptime-kuma-data`,
  `slow_investor_glitchtip_db_data`) — recrear el stack jamás pierde la config
  de Kuma ni la DB de GlitchTip.

---

## Arquitectura

```
┌────────────────────────────────────────────────────┐
│ slow_investor_default                              │
│   web ──(SENTRY_DSN: glitchtip-web:8000)──► glitchtip-web │
│   db · n8n · mcp · teable · searxng                │
└──────────────────────▲─────────────────────────────┘
                       │
┌──────────────────────┴─────────────────────────────┐
│ observability_network                              │
│   glitchtip-db ─ glitchtip-web (host:8604)         │
│   glitchtip-redis ─ glitchtip-worker               │
│   uptime-kuma (host:3001)                          │
└────────────────────────────────────────────────────┘
```

Superficie expuesta al host: solo `3001` (Kuma) y `8604` (GlitchTip). Todo lo
demás — dos Postgres, dos Redis, el worker — vive sin puertos, interno.
