# Observabilidad, Logging Estructurado y Manejo de Errores — Poké-Arena

Esta guía documenta la capa transversal de **observabilidad** del backend de **Poké-Arena**, compuesta por dos pilares integrados:

1. **Logging estructurado + Manejo de errores RFC 7807:** registra eventos HTTP, errores controlados y excepciones inesperadas en formato JSON, correlacionados mediante `X-Correlation-ID` y configurables para salir por **consola**, a **archivos rotativos en un directorio dedicado** (formato NDJSON listo para herramientas externas), o **ambos**.
2. **Métricas en tiempo real (Prometheus + Grafana):** expone RPS, latencia (`p50`/`p95`/`p99`), distribución de códigos HTTP, solicitudes concurrentes y eficiencia del caché (`ADR-003`) en `GET /metrics`.

---

## 1. Arquitectura y Componentes

Toda la observabilidad vive en la capa transversal `backend/src/shared/` y se conecta en `backend/src/main.py`, sin contaminar el dominio ni repetir código en los controladores.

| Componente | Archivo | Responsabilidad |
| :--- | :--- | :--- |
| Configuración de entorno | `backend/src/shared/config.py` | Define y valida `LOG_OUTPUT`, `LOG_LEVEL`, `LOG_DIR`, `LOG_FILE_NAME`, `LOG_MAX_BYTES`, `LOG_BACKUP_COUNT`, `LOG_CONSOLE_PRETTY` y `METRICS_ENABLED`. |
| Motor de logging y formato | `backend/src/shared/observabilidad/logging_app.py` | Configura el namespace padre `pokearena`, el formateador `JsonConsoleFormatter`, el `ContextVar` de `correlation_id`, `RotatingFileHandler` y el filtro de `GET /metrics 200` en `uvicorn.access`. |
| Middleware HTTP de logging | `backend/src/shared/observabilidad/logging_http.py` | Middleware ASGI puro que asigna/propaga `X-Correlation-ID` y registra cada petición HTTP (`event: "http_request"`) con `method`, `path` parametrizado, `status_code`, `status_class` y `duration_ms`. |
| Manejo global de errores | `backend/src/shared/errores_rfc7807/respuestas.py` | Traduce `StarletteHTTPException`, `RequestValidationError` y `Exception` a `application/problem+json` (RFC 7807) y emite logs estructurados (`http_error`, `validation_error`, `unhandled_exception`) usando el mismo `correlation_id`. |
| Métricas Prometheus | `backend/src/shared/observabilidad/metricas.py` | Middleware ASGI de métricas (`ObservabilidadHttpMiddleware`), colector de caché y endpoint `GET /metrics` con alerta `ERROR` (`metrics_export_error`) si falla la exportación. |
| Composición de la API | `backend/src/main.py` | Inicializa `registrar_errores(app)`, `configurar_logging(...)`, `registrar_logging_http(app)` y `registrar_observabilidad(app)`, además del logging de dependencias en `GET /api/v1/health`. |

### Jerarquía de loggers (`pokearena.*`)
Todos los módulos del backend usan `obtener_logger(...)` bajo el namespace `pokearena.*` (`pokearena.http`, `pokearena.http.errores`, `pokearena.health`, `pokearena.metricas`, `pokearena.identidad.*`, `pokearena.jugadores.*`, `pokearena.catalogo.*`, `pokearena.partidas_emparejamiento.*`, `pokearena.cache.redis`, `pokearena.reconciliador`). Al heredar del padre `pokearena` (`propagate = False`), cualquier cambio de nivel o destino (`console` / `file` / `both`) aplica automáticamente a toda la aplicación sin duplicar líneas con Uvicorn.

---

## 2. Flujo de una Petición y Correlación (`X-Correlation-ID`)

```mermaid
sequenceDiagram
    participant C as Cliente / Gateway
    participant M as LoggingHttpMiddleware
    participant R as Controlador / Servicio
    participant E as respuestas.py (RFC 7807)
    participant L as Logger pokearena.* (Consola / Archivo)

    C->>M: Request HTTP (opcional X-Correlation-ID)
    M->>M: Genera o valida correlation_id y lo guarda en ContextVar
    M->>R: Procesa solicitud
    opt Log interno (servicio, caché, health)
        R->>L: Emite log (incluye correlation_id del ContextVar)
    end
    alt Error controlado (4xx/5xx) o excepción (500)
        R-->>E: Excepción / problema(...)
        E->>L: Log http_error / validation_error / unhandled_exception
        E-->>M: application/problem+json + X-Correlation-ID
    else Respuesta exitosa (2xx/3xx)
        R-->>M: Respuesta HTTP
        M->>M: Agrega header X-Correlation-ID si no existe
    end
    M->>L: Log resumen http_request (method, path, status_code, duration_ms, correlation_id)
    M->>M: Restaura ContextVar
    M-->>C: Respuesta HTTP con X-Correlation-ID
```

### Paso a paso
1. **Entrada (`logging_http.py`):** si llega un `X-Correlation-ID` válido lo reutiliza; si no, genera un UUID nuevo y lo aísla para esa petición en un `ContextVar`.
2. **Ejecución:** cualquier log emitido en controladores, servicios, caché o `/health` toma automáticamente ese `correlation_id` al formatearse.
3. **Si hay error (`respuestas.py`):** reutiliza el mismo `correlation_id`, lo devuelve en el cuerpo RFC 7807 y en el header `X-Correlation-ID`, y registra el error con su `error_code` (y `exception` con traceback si fue `500`).
4. **Salida (`logging_http.py`):** asegura que toda respuesta (incluso `200`/`201`) incluya `X-Correlation-ID`.
5. **Cierre (`finally`):** emite el log resumen `http_request` y limpia el `ContextVar`.

### Relación entre Grafana (Métricas) y Logs
Ambos pilares comparten los mismos nombres de campos clave:
* `method`, `path` (plantilla parametrizada, ej. `/api/v1/player/matches/{match_id}`), `status_code`, `status_class` (`2xx`/`3xx`/`4xx`/`5xx`) y duración (`duration_ms`).
* **Grafana** muestra el comportamiento agregado (*"hubo un pico de `503` en `GET /api/v1/player/matchmaking/current`"*).
* **Los logs** muestran la causa exacta filtrando por `path`, `status_code` o `correlation_id` (*"`error_code: emparejamiento_no_disponible`"* o el traceback de un `500`).

---

## 3. Política de Niveles y Seguridad

| Nivel | Cuándo se usa | Ejemplos en Poké-Arena |
| :--- | :--- | :--- |
| `INFO` | Flujo normal exitoso | `http_request` (`2xx`/`3xx`), `health_check_ok`, reconciliación SQL → MongoDB. |
| `WARNING` | Degradación o error controlado de cliente/negocio | `http_request` (`4xx`), `http_error` (`401`, `403`, `404`, `409`), `validation_error` (`422`), `health_check_degraded`, `cache_redis_fail_open`. |
| `ERROR` | Fallo de servidor, dependencia caída o excepción inesperada | `http_request` (`5xx`), `http_error` (`503`), `unhandled_exception` (`500` con traceback), `health_dependency_error`, `metrics_export_error`. |
| `CRITICAL` | Fallo irrecuperable de arranque/proceso (`FATAL` en Python) | Reservado solo para fallos que impiden ejecutar el proceso. |

**Reglas de seguridad y ruido:**
* Nunca se registran tokens Bearer, encabezados `Authorization`, contraseñas ni credenciales de `DATABASE_URL` / `MONGO_URL` / `REDIS_URL`.
* Los scrapes exitosos `GET /metrics 200` de Prometheus se filtran en `uvicorn.access` y se excluyen de `LoggingHttpMiddleware` para no ensuciar la consola; si `/metrics` falla, se emite una alerta `ERROR` (`metrics_export_error`) y el acceso con error sí se muestra.

---

## 4. Configuración por Entorno

Variables soportadas en `.env` o en el entorno del proceso (`backend/src/shared/config.py`):

| Variable | Por defecto | Valores / Rango | Descripción |
| :--- | :--- | :--- | :--- |
| `LOG_OUTPUT` | `console` | `console`, `file`, `both` | Destino de los logs de aplicación. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | Nivel mínimo a registrar. |
| `LOG_DIR` | `./logs` | Ruta relativa a la raíz o absoluta | Directorio dedicado separado del código (ignorado por Git). |
| `LOG_FILE_NAME` | `pokearena.jsonl` | Nombre simple de archivo | Archivo principal dentro de `LOG_DIR`. |
| `LOG_MAX_BYTES` | `10485760` (10 MB) | `1024` – `104857600` | Tamaño máximo antes de rotar. |
| `LOG_BACKUP_COUNT` | `5` | `1` – `50` | Archivos históricos rotados (`pokearena.jsonl.1` … `.5`). |
| `LOG_CONSOLE_PRETTY` | `true` | `true` / `false` | Encabezado visual + JSON indentado en consola. |
| `METRICS_ENABLED` | `true` | `true` / `false` | Habilita `GET /metrics` y el middleware Prometheus. |

### Ejemplo de salida en consola (`LOG_OUTPUT=console`, `LOG_CONSOLE_PRETTY=true`)
```text
====[LOG | INFO | http_request]====
{
  "timestamp": "2026-12-05T22:51:58.553Z",
  "level": "INFO",
  "service": "pokearena-api",
  "logger": "pokearena.http",
  "message": "Solicitud HTTP completada",
  "event": "http_request",
  "method": "GET",
  "path": "/api/v1/health",
  "status_code": 200,
  "status_class": "2xx",
  "duration_ms": 12.41,
  "correlation_id": "48baf791-28b3-4b7e-a3a2-82819de7787c"
}
```

### Ejemplo de salida en archivo dedicado (`LOG_OUTPUT=file` o `both`)
En archivo se escribe siempre **una línea JSON compacta por evento (NDJSON)** en `<LOG_DIR>/<LOG_FILE_NAME>`, lista para ser recolectada por Promtail/Loki, Filebeat/ELK o Azure Monitor Agent:
```json
{"timestamp": "2026-12-05T22:51:58.553Z", "level": "ERROR", "service": "pokearena-api", "logger": "pokearena.http.errores", "message": "Error HTTP controlado de servidor", "event": "http_error", "error_code": "emparejamiento_no_disponible", "method": "GET", "path": "/api/v1/player/matchmaking/current", "status_code": 503, "status_class": "5xx", "correlation_id": "48baf791-28b3-4b7e-a3a2-82819de7787c"}
```

---

## 5. Comandos Útiles

Todos los comandos se ejecutan desde la **raíz del repositorio (`Poke-Arena/`)**.

### A. Levantar la API y probar destinos de logging

**1. Modo consola (por defecto):**
```powershell
python manage.py dev-backend
```

**2. Modo archivo dedicado (sin imprimir logs `pokearena.*` en consola):**
```powershell
$env:LOG_OUTPUT="file"
$env:LOG_DIR="./logs"
python manage.py dev-backend
```
Para inspeccionar el archivo en vivo en otra terminal:
```powershell
Get-Content -Path ".\logs\pokearena.jsonl" -Wait -Tail 20
```

**3. Modo dual (consola legible + archivo NDJSON simultáneo):**
```powershell
$env:LOG_OUTPUT="both"
$env:LOG_DIR="./logs"
python manage.py dev-backend
```

**4. Disparar una petición rápida de prueba:**
```powershell
Invoke-WebRequest http://127.0.0.1:8000/api/v1/health
```

### B. Stack de métricas (Prometheus + Grafana)
```powershell
# Levantar Prometheus (:9090) y Grafana (:3001)
python manage.py obs-up

# Verificar contenedores activos
python manage.py obs-status

# Generar tráfico de prueba contra la API
python manage.py obs-traffic --duration 30 --concurrency 5 --delay-ms 100

# Detener el stack conservando datos históricos
python manage.py obs-down
```
* Prometheus targets: `http://localhost:9090/targets`
* Grafana dashboard: `http://localhost:3001` (usuario local por defecto `admin` / `pokearena_obs`)

### C. Pruebas automatizadas y calidad de código (sin bases de datos)
```powershell
# Pruebas unitarias de logging, métricas y configuración
backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml `
  backend/tests/test_observabilidad_logging.py `
  backend/tests/test_observabilidad_metricas.py `
  backend/tests/test_infrastructure_config.py -v

# Linter (Ruff)
backend\.venv\Scripts\python.exe -m ruff check --config backend/pyproject.toml `
  backend/src/shared/observabilidad `
  backend/src/shared/errores_rfc7807 `
  backend/src/shared/config.py `
  backend/src/main.py `
  backend/tests/test_observabilidad_logging.py

# Tipado estático estricto (Mypy)
backend\.venv\Scripts\python.exe -m mypy --config-file backend/pyproject.toml `
  backend/src/shared/observabilidad `
  backend/src/shared/errores_rfc7807 `
  backend/src/shared/config.py
```

---

## 6. Referencia para los Diagramas del Proyecto

Para reflejar correctamente esta arquitectura en los diagramas de **Arquitectura** y **Despliegue**:

* **Capa Transversal en Backend (`FastAPI`):** mostrar el bloque **Manejo de Errores (RFC 7807) + Logging Estructurado (`X-Correlation-ID`)** y el bloque **Instrumentación de Métricas (`/metrics`)**.
* **Destino dual configurable de Logs:**
  * Salida a **Consola (`stdout`)** para desarrollo/contenedores.
  * Salida a **Almacenamiento Dedicado de Logs** (`LOG_DIR` / volumen o storage separado de la aplicación y de las bases de datos) en formato **NDJSON rotativo**, con una flecha punteada hacia un **Recolector / Herramienta futura** (p. ej. Promtail + Loki / ELK / Azure Monitor).
* **Separación de Métricas:** Prometheus hace *scrape* interno a `/metrics` y alimenta a Grafana; los logs estructurados comparten `method`, `path`, `status_code`, `status_class` y `duration_ms` para correlación futura.
