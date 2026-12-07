# Pruebas de Buscar Partida con Redis

Ejecutar en la computadora de defensa después de la [guía de actualización](MATCHMAKING_CACHE_SETUP.md). P2–P4 crean búsquedas, cancelaciones y partidas mediante las reglas ordinarias de la aplicación. Usar cuentas autorizadas para la demostración y acordar la ventana con el equipo. P6 requiere reiniciar el proceso API y su reconciliador de MongoDB. Guardar estados, códigos HTTP, TTL y métricas agregadas. Omitir JWT, bearers, correos, identificadores reales y capturas de cabeceras autenticadas.

## Preparación y convenciones

- **Terminal Redis**, desde la raíz y con el Compose del equipo. Para una instalación existente fuera de Compose, usar `docker exec NOMBRE_REDIS redis-cli` en vez de `docker compose exec -T redis redis-cli`. Los ejemplos leen la DB 0. Si la conexión existente usa otro índice, agregar `-n N` a las lecturas.
- **Terminal API**, con Bash, `curl` y `jq`, desde la raíz. Dejar FastAPI y Vite en otras terminales. Abrir DevTools → Network en el navegador antes de buscar partida para localizar las solicitudes del jugador conectado.
- **Datos requeridos.** Dos cuentas `PLAYER` diferentes con sesión propia vigente, paquete inicial abierto y deck válido de 12 cartas distintas que posean. Seleccionar el mismo modo, sin partidas activas que bloqueen la búsqueda. Verificar cartas y sus imágenes en la colección. Para jugadores nuevos hacen falta al menos 15 cartas distintas `COMUN` con imagen `READY`. Si faltan, usar Crear Carta con el administrador autorizado. ENV-7.1 quedó aprobado para publicación tras la auditoría y las pruebas focalizadas. Para usar el generador con `--batch`, la computadora de defensa debe recibir el commit que lo incluya. El script histórico de CI-4 apunta al flujo aislado. Usar el login y la apertura del paquete oficiales, luego crear el deck en la UI. En Ranked también aplican los requisitos de saldo y Elo configurados.
- **Ubicaciones.** Comprobar al menos tres distintas y dos jugables con el motor actual. Crear solo las que falten en el catálogo administrativo. Deben existir dos con límite de cartas mayor a cero, efecto reconocido y algún turno habilitado según el motor. El formulario administrativo describe cero como «sin límite» y el preparador excluye ese valor del conjunto jugable. La prueba histórica se desbloqueó con dos ubicaciones adicionales de límite positivo. Es un hallazgo independiente de caching. [Formulario](../../frontend/src/web_admin/modules/catalogo/components/LocationForm.tsx) · [Preparador](../src/modules/motor_juego/domain/preparador_partida.py).

El operador con acceso de lectura puede inventariar faltantes sin mostrar datos de jugadores:

```sql
BEGIN READ ONLY;
SELECT count(DISTINCT c.id) AS comunes_listas
FROM public.catalog_cards c
JOIN public.catalog_card_images i ON i.id = c.image_id
WHERE c.rarity = 'COMUN' AND i.state = 'READY'
  AND i.original_storage_key ~ '^gridfs:[0-9a-f]{24}$'
  AND i.thumbnail_storage_key ~ '^gridfs:[0-9a-f]{24}$'
  AND i.original_storage_key <> i.thumbnail_storage_key
  AND i.thumbnail_format = 'WEBP';
SELECT count(*) AS ubicaciones,
       count(*) FILTER (WHERE card_limit > 0) AS candidatas_por_limite
FROM public.locations;
COMMIT;
```

El segundo conteo solo filtra por límite. Verificar en la aplicación el efecto y los turnos de las ubicaciones candidatas. Si ya hay dos jugadores con decks aptos, el umbral de 15 comunes para un alta nueva no obliga a sembrar el catálogo.

Una vez publicado ENV-7.1, si el equipo autoriza generar cartas faltantes, el operador puede usar el siguiente comando desde la raíz con una sesión administrativa vigente en `POKEARENA_ADMIN_BEARER`. Elegir un lote propio. Para reintentar, conservar el mismo destino, cuenta administradora, parámetros, versión del generador, recursos gráficos, dependencias de imagen y catálogo de habilidades. Agregar `--verify-only` para comprobar el lote sin crearlo.

```bash
ORIGINAL_RUNTIME=api backend/.venv/bin/python -B resources/scripts/generar_cartas.py \
  --count 20 --rarity COMUN --seed 2026 --batch DEFENSA-CACHE --confirm-original
```

Preparar estas funciones en la terminal API. Copiar solo el bearer propio de la cabecera `Authorization` en DevTools, sin el prefijo `Bearer `. La lectura es silenciosa. Si se usa otro puerto aprobado para FastAPI, actualizar `MM_API`.

```bash
export MM_API=http://127.0.0.1:8000/api/v1
read -r -s -p 'Bearer propio de Poké-Arena: ' MM_TOKEN
printf '\n'
export MM_TOKEN
mm_get() {
  printf 'Authorization: Bearer %s\n' "$MM_TOKEN" |
    curl -sS --header @- "$@"
}
MM_USER_ID=$(mm_get "$MM_API/identity/me" | jq -er 'select(.role == "PLAYER") | .user_id')
```

Después del POST de búsqueda, tomar el ID en su JSON o de la solicitud de polling `/player/matchmaking/{search_id}`. No confundirlo con el ID de partida. Seleccionar el ID antes de P2–P5 y mantener el bearer de su propietario. Para verificar P4 repetir con cada cuenta.

```bash
read -r -p 'ID de búsqueda de DevTools: ' MM_SEARCH_ID
export MM_SEARCH_ID
MM_URL="$MM_API/player/matchmaking/$MM_SEARCH_ID"
MM_KEY="mm:v2:terminal:u:$MM_USER_ID:s:$MM_SEARCH_ID"
```

Para los comandos `GET`, `EXISTS` y `TTL` de la terminal Redis, usar otra pestaña si MONITOR está activo. Copiar la clave propia desde la terminal API con `printf '%s\n' "$MM_KEY"` y leerla en la terminal Redis con `read -r -p 'Clave terminal propia: ' MM_KEY`. La clave no es un bearer y sus identificadores deben ocultarse al compartir evidencias.

## P1 — Conectividad de Redis

**Objetivo y condición.** Confirmar que el servicio y FastAPI usan Redis. Redis y FastAPI deben estar arrancados. En terminal Redis y terminal API, respectivamente:

```bash
docker compose ps redis
docker compose exec -T redis redis-cli PING
curl -fsS http://127.0.0.1:8000/api/v1/health | jq '{status, databases, cache}'
```

**Aprobación y evidencia.** Guardar `PONG`, los dos motores conectados y `"cache": "redis: connected"`. La UI puede permanecer en inicio. Si responde `memory` o fail-open, revisar variable, puerto y contexto Docker antes de continuar.

## P2 — Búsqueda activa

**Objetivo y condición.** Verificar que durante el polling de una búsqueda propia en `SEARCHING` no hay escrituras terminales. Evitar rivales automáticos o un segundo jugador buscando en el mismo modo durante esta observación.

**Terminal Redis.** Iniciar MONITOR antes del clic. Usarlo brevemente y con autorización del operador del Redis local, porque observa comandos de todo el servidor. El filtro imprime solamente operación, clave terminal y TTL de escrituras. No guardar la salida sin filtrar.

```bash
docker compose exec -T redis redis-cli --raw MONITOR |
  awk -F '"' 'tolower($2)=="get" && $4 ~ /^mm:v2:terminal:/ {print "GET", $4; fflush()}
              tolower($2)=="set" && $4 ~ /^mm:v2:terminal:/ {print "SET", $4, $8, $10; fflush()}'
```

**Frontend.** Seleccionar el deck y empezar Buscar Partida. Obtener el ID y observar varios polls antes de cancelar, aceptar un bot o perder la conexión. Con `MM_KEY` en terminal Redis, comprobar:

```bash
docker compose exec -T redis redis-cli EXISTS "$MM_KEY"
```

**Aprobación y evidencia.** Confirmar `SEARCHING` en DevTools, cero escrituras `SET` para su clave durante ese intervalo y `EXISTS=0`. Puede haber `GET` si llega un validador utilizable. MONITOR no prueba heartbeat SQL. Si se requiere evidencia de heartbeat, el operador autorizado puede consultar `SELECT status, last_seen_at FROM public.match_searches WHERE id = :'search_id';` en dos sesiones SQL de solo lectura con `psql -v search_id=ID_PROPIO` y el mismo polling activo. Si aparece `MATCHED` o expira la búsqueda, delimitar el intervalo activo o repetir con otro intento. Salir de MONITOR con Ctrl+C al terminar.

## P3 — Cancelación

**Objetivo y condición.** Comprobar la publicación terminal de una búsqueda activa propia. Con MONITOR de P2 visible, cancelar en la UI. En terminal Redis, con la clave propia de esa búsqueda:

```bash
docker compose exec -T redis redis-cli --raw GET "$MM_KEY" |
  jq '{status, version, tiene_etag: (.etag | type == "string")}'
docker compose exec -T redis redis-cli TTL "$MM_KEY"
```

**Aprobación y evidencia.** Conservar `SET mm:v2:terminal:u:…:s:… EX 120` con los identificadores ocultos, JSON filtrado con `CANCELLED` y TTL mayor que 0 y como máximo 120 medido inmediatamente. Un TTL de `-2` indica que ya no existe la clave. Si caducó, aplicar P5 para repoblarla sin crear otra partida. Si el estado quedó `MATCHED`, una transición concurrente ganó en SQL. Seleccionar un intento propio cancelado para esta prueba.

## P4 — Emparejamiento humano

**Objetivo y condición.** Dos perfiles de navegador independientes, ambos con las precondiciones de datos. Iniciar Buscar Partida desde ambas ventanas con el mismo contexto, sin aceptar Bot. Confirmar que los dos entran en la arena y que DevTools muestra el mismo `match_id`. Anotar para uso local los dos ID de búsqueda y los propietarios correspondientes, y repetir la captura de `MM_KEY` descrita arriba con cada sesión.

**Terminal Redis.** Ejecutar para cada clave en los primeros 120 segundos:

```bash
docker compose exec -T redis redis-cli --raw GET "$MM_KEY" |
  jq -e '{status, version} | select(.status == "MATCHED")'
docker compose exec -T redis redis-cli TTL "$MM_KEY"
```

**Aprobación y evidencia.** Una arena compartida, dos búsquedas terminales y dos entradas `MATCHED` separadas por usuario/búsqueda, con `EX 120` observable mediante el filtro de P2 o TTL dentro del intervalo. No se exige terminar la partida. Si un jugador tiene una partida activa, resolverla por el flujo de la aplicación antes de reintentar. Revisar modo, Elo, deck y ubicaciones si quedan en espera. Si la clave caducó, recuperar la búsqueda propia mediante P5.

## P5 — ETag, HTTP 304 y cache hit

**Objetivo y condición.** Usar una búsqueda terminal propia de P3 o P4. Conservar abierta la sesión autenticada y observar Redis como en P2. En terminal API:

```bash
MM_RESPONSE=$(mm_get -D - -o /dev/null -w 'HTTP %{http_code}, cuerpo %{size_download} bytes\n' "$MM_URL")
printf '%s\n' "$MM_RESPONSE" |
  awk 'tolower($1)=="etag:" || $1=="HTTP" {sub(/\r$/, ""); print}'
MM_ETAG=$(printf '%s\n' "$MM_RESPONSE" |
  awk 'tolower($1)=="etag:" {sub(/\r$/, ""); print $2}')
unset MM_RESPONSE
test -n "$MM_ETAG"
mm_get -o /dev/null -w 'HTTP %{http_code}, cuerpo %{size_download} bytes\n' \
  -H "If-None-Match: $MM_ETAG" "$MM_URL"
```

**Frontend.** Usar únicamente DevTools para identificar el ID y el bearer propio. **Aprobación y evidencia.** Consulta normal `200` con cuerpo y ETag, seguida inmediatamente de `304` con 0 bytes. En Redis, `GET` de la clave durante la solicitud condicional y ningún nuevo `SET` para esa solicitud. El GET normal sirve para reconstruir la entrada desde SQL cuando expiró. Si aún no aparece en Redis o se observa un `SET` durante el condicional, comprobar TTL y conectividad y repetir la consulta condicional para distinguir fallback de hit. Verificar `401` renovando el bearer, o `404`/error de propiedad comprobando que el ID pertenece al usuario autenticado. La ausencia de una consulta al repositorio de negocio se comprueba con dobles de prueba. La autenticación conserva sus consultas.

## P6 — Fallback con Redis inaccesible

**Objetivo y condición.** Simular Redis inaccesible desde el arranque del proceso, con una búsqueda terminal y un token vigente. Coordinar una ventana sin actividad ajena. Conservar el ETag de P5 en la terminal API. En la terminal FastAPI, comprobar que 16379 no tiene listener, y detener solo el proceso Uvicorn de desarrollo con Ctrl+C. Mantener los contenedores y `.env`.

```bash
lsof -nP -iTCP:16379 -sTCP:LISTEN
# Continuar solo si no hay listener. Desde la raíz:
(cd backend && ORIGINAL_RUNTIME=api REDIS_URL=redis://127.0.0.1:16379/0 \
  .venv/bin/python -B -m uvicorn src.main:app --host 127.0.0.1 --port 8000 --workers 1)
```

En terminal API, con la UI sin nuevas operaciones:

```bash
curl -fsS "$MM_API/health" | jq '{status, databases, cache}'
mm_get -o /dev/null -w 'HTTP %{http_code}, cuerpo %{size_download} bytes\n' \
  -H "If-None-Match: $MM_ETAG" "$MM_URL"
mm_get -o /dev/null -w 'HTTP %{http_code}, cuerpo %{size_download} bytes\n' "$MM_URL"
```

**Aprobación y evidencia.** Salud con `redis: unavailable (fail-open)`, 304 con cero bytes y 200 con cuerpo. Los logs del backend pueden mostrar `cache_redis_fail_open`. La simulación cubre un destino inaccesible al iniciar FastAPI. Una caída en mitad de una petición es otro escenario. Al terminar o ante cualquier error, detener ese Uvicorn y restaurar el comando de arranque normal de la [guía](MATCHMAKING_CACHE_SETUP.md#5-arranque-y-diagnóstico), sin el override `REDIS_URL`. Confirmar `redis: connected` antes de reanudar operación.

## P7 — Benchmark HTTP pequeño

**Objetivo y condición.** Comparar el costo observable de leer una representación terminal con el de revalidarla. Usar una búsqueda terminal propia verificada en P5, Redis operativo, TTL vigente y terminal API. Dejar el navegador sin operaciones nuevas y desactivar MONITOR durante la medición. El [benchmark del repositorio](../tests/benchmark_matchmaking_cache.py) usa dobles del repositorio de negocio. Este comando usa HTTP real y un solo cliente keep-alive, con calentamiento y 30 peticiones secuenciales por modalidad.

```bash
backend/.venv/bin/python -B - <<'PY'
import math
import os
import statistics
from collections import Counter
from time import perf_counter_ns

import httpx

api = os.environ["MM_API"].rstrip("/")
url = f"{api}/player/matchmaking/{os.environ['MM_SEARCH_ID']}"

def measure(client, label, headers, expected):
    durations = []
    codes = Counter()
    total_bytes = 0
    for _ in range(30):
        start = perf_counter_ns()
        response = client.get(url, headers=headers)
        durations.append((perf_counter_ns() - start) / 1_000_000)
        codes[response.status_code] += 1
        total_bytes += len(response.content)
    ordered = sorted(durations)
    mean = statistics.mean(durations)
    print(f"{label}: HTTP={dict(codes)}, media={mean:.3f} ms, "
          f"mediana={statistics.median(durations):.3f} ms, "
          f"p95={ordered[math.ceil(0.95 * len(ordered)) - 1]:.3f} ms, "
          f"cuerpo acumulado={total_bytes} bytes")
    if codes != {expected: 30} or (expected == 304 and total_bytes != 0):
        raise SystemExit("Respuestas inesperadas. Revisar sesión, estado y ETag.")
    return mean

with httpx.Client(headers={"Authorization": f"Bearer {os.environ['MM_TOKEN']}"},
                  timeout=5.0, trust_env=False) as client:
    warm = client.get(url)
    warm.raise_for_status()
    if warm.status_code != 200 or warm.json().get("status") not in {"MATCHED", "CANCELLED", "EXPIRED"}:
        raise SystemExit("El calentamiento requiere una búsqueda terminal propia.")
    validator = {"If-None-Match": warm.headers["etag"]}
    probe = client.get(url, headers=validator)
    if probe.status_code != 304:
        raise SystemExit("La revalidación de calentamiento no devolvió 304.")
    normal = measure(client, "Normal", {}, 200)
    conditional = measure(client, "Condicional", validator, 304)
    print(f"Diferencia de media respecto de normal: {(normal - conditional) / normal:.2%}")
PY
```

**Aprobación y evidencia.** Registrar versiones, resultados de las 60 solicitudes medidas, distribución de códigos, media, mediana, P95 y bytes de cuerpo. El criterio es 30 respuestas 200, 30 respuestas 304 y cero bytes de cuerpo en los 304. Los tiempos son observaciones de esta corrida y pueden variar. Si hubo pausas, expiró el bearer o hubo fallos de Redis, descartar esa corrida, recuperar sesión o conectividad y repetir P5 antes del benchmark. El benchmark compara dos caminos HTTP y no mide directamente consultas SQL. Al finalizar, `unset MM_TOKEN MM_USER_ID MM_SEARCH_ID MM_KEY MM_URL MM_ETAG` y cerrar la terminal de prueba.

## Demostración rápida para defensa académica

1. Ejecutar P1 y mostrar el JSON de salud junto con `PONG`.
2. Iniciar P2 y mostrar polling activo y ausencia de `SET` terminal para esa búsqueda.
3. Cancelar y mostrar P3. Si hay dos jugadores listos y tiempo, mostrar P4 con sus dos entradas.
4. Sobre una búsqueda terminal, mostrar P5 con 200 y 304 de cuerpo vacío.
5. Si hay ventana segura, mostrar P6 y restaurar el arranque. Si no, presentar el [resultado histórico](MATCHMAKING_CACHE_VALIDATION.md). Ejecutar P7 con antelación y llevar los resultados agregados.
