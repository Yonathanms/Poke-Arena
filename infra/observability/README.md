# Observabilidad Local — Prometheus + Grafana

Stack desacoplado (`docker-compose.observability.yml`) para monitorear la API FastAPI de Poké-Arena sin modificar los contenedores ni volúmenes de bases de datos.

## Inicio rápido

1. Levanta la API FastAPI en `:8000` (`python manage.py dev-backend`).
2. Levanta Prometheus y Grafana:
   ```powershell
   python manage.py obs-up
   ```
3. Abre los paneles:
   - **Grafana:** http://localhost:3001 (`admin` / `pokearena_obs`, configurable con `GRAFANA_ADMIN_USER` y `GRAFANA_ADMIN_PASSWORD`)
   - **Prometheus:** http://localhost:9090 (targets en `/targets`)
   - **Métricas crudas de la API:** http://localhost:8000/metrics
4. Genera tráfico de demostración (opcional, solo lectura):
   ```powershell
   python manage.py obs-traffic --duration 30 --concurrency 5
   ```
5. Para detener el stack conservando historial:
   ```powershell
   python manage.py obs-down
   ```

## Métricas expuestas por `backend/src/shared/observabilidad/`

- `pokearena_http_requests_total{method, path, status_code, status_class}` — RPS y distribución de códigos (incluye `304 Not Modified`).
- `pokearena_http_request_duration_seconds` — Histograma de latencia para percentiles `p50`, `p95` y `p99`.
- `pokearena_http_requests_in_progress{method}` — Solicitudes concurrentes en curso.
- `pokearena_cache_hits_total{backend}`, `pokearena_cache_misses_total{backend}`, `pokearena_cache_errors_total{backend}` — Métricas del caché de aplicación (`ADR-003`).
