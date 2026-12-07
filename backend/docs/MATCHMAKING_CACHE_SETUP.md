# Actualizar el entorno para Buscar Partida

Guía para la computadora de defensa que ya ejecutaba Poké-Arena. Usar los datos, contenedores, cuentas y configuración privada de esa computadora. El estado efectivo del esquema y los permisos se comprueban antes de arrancar la versión nueva.

## 1. Repositorio y dependencias

Se requieren Git, Docker y Compose v2, Python 3.12 o 3.13, un entorno virtual en `backend/.venv`, Node.js y npm compatibles con el [frontend](../../frontend/package.json), y los servicios PostgreSQL 16 y MongoDB 7 ya provisionados. Para iniciar sesión en el entorno original hace falta el cliente web Google OAuth que corresponda al origen del frontend y al backend, con las cuentas autorizadas. Conservar la configuración existente y usar el mismo client ID en `GOOGLE_OAUTH_CLIENT_ID` y `VITE_GOOGLE_OAUTH_CLIENT_ID`. La API en modo original exige además al menos una lista administrativa configurada, `PLATFORM_ADMIN_GOOGLE_SUBJECTS` o `PLATFORM_ADMIN_EMAILS`.

Desde la raíz:

```bash
git branch --show-current
git status --short --branch
git log -5 --oneline
git fetch origin feature/caching
git log --left-right --oneline HEAD...origin/feature/caching
```

En la rama `feature/caching` con árbol limpio, avanzar a la referencia autorizada cuando el responsable publique los cambios. Si el árbol tiene cambios, la rama actual es otra o hay divergencia, revisar con el equipo antes de cambiar de rama o integrar.

```bash
git merge --ff-only origin/feature/caching
(cd backend && .venv/bin/python --version && .venv/bin/python -m pip install -e '.[dev]')
backend/.venv/bin/python -m pip check
backend/.venv/bin/python -m pip show redis
```

Si falta el entorno virtual, crearlo con `python3.12 -m venv backend/.venv` antes de instalar. Si es necesario reinstalar dependencias de React desde el lockfile, usar `(cd frontend && npm ci)`. Estos comandos corresponden al operador de la computadora de defensa.

El [manifiesto Python](../pyproject.toml) ya declara `redis>=5.0.0`. La validación manual registró redis-py 8.2.0 con Redis 7.4.12. La distribución de 8.2.0 requiere Python 3.11 o posterior y su matriz incluye Redis 7.4. Para repetir esa combinación se puede resolver el proyecto con `(cd backend && .venv/bin/python -m pip install -e '.[dev]' 'redis==8.2.0')`. Registrar las versiones efectivamente resueltas, pues el manifiesto usa rangos. [Ficha oficial de redis-py 8.2.0](https://pypi.org/project/redis/8.2.0/).

## 2. Inspeccionar Docker e iniciar únicamente Redis

Usar el contexto Docker local y la misma raíz y proyecto Compose que identifican los recursos existentes. La [definición oficial](../../docker-compose.yml) declara el servicio `redis`, contenedor `pokearena-redis`, imagen `redis:7-alpine` (etiqueta móvil), healthcheck `redis-cli ping`, reinicio `unless-stopped`, publicación TCP solo en loopback, límite de 256 MB con `allkeys-lru` y snapshots RDB desactivados. PostgreSQL y Mongo usan volúmenes externos y la red por defecto es externa. La prueba histórica usó 7.4.12, que puede diferir del parche efectivo bajo el tag oficial.

```bash
docker context show
docker compose ls
docker compose config --services
docker compose config --images
docker compose ps -a
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}} {{.Ports}}'
docker inspect --format '{{.Name}} {{json .NetworkSettings.Networks}} {{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}' \
  pokearena-postgres pokearena-mongo
```

Confirmar el nombre de la red activa con `docker network inspect NOMBRE_DE_RED --format '{{.Name}}'` y los volúmenes activos con `docker volume inspect NOMBRE_DEL_VOLUMEN --format '{{.Name}}'`. La interpolación de Compose puede exigir variables de los demás servicios aunque solo se arranque Redis. Revisar `MONGO_CONFIG_VOLUME_NAME` y `DOCKER_NETWORK_NAME` contra los recursos existentes. Evitar compartir la salida completa de `docker compose config` o `docker inspect`, que puede incluir credenciales.

Si el nombre y puerto corresponden al servicio oficial, o ambos están libres:

```bash
docker compose up -d --no-deps --no-recreate redis
docker compose ps redis
docker compose exec -T redis redis-cli PING
docker compose exec -T redis redis-cli INFO server | grep '^redis_version:'
```

`--no-deps` limita el arranque al servicio indicado y `--no-recreate` conserva el contenedor Compose existente aunque haya cambiado su definición. Si PostgreSQL o MongoDB aprobados están detenidos, el operador puede arrancar solo los contenedores ya validados con `docker start pokearena-postgres pokearena-mongo`. Si faltan contenedores, volúmenes o red, detener el procedimiento para verificar el inventario antes de crear recursos. [Referencia de Docker Compose](https://docs.docker.com/reference/cli/docker/compose/up/).

Si `pokearena-redis` fue creado manualmente, consultar solo imagen, puerto y etiquetas de Compose:

```bash
docker inspect --format '{{.Config.Image}} {{json .HostConfig.PortBindings}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' pokearena-redis
```

Se puede conservar temporalmente un Redis manual sano y ligado a loopback. Compose no adopta automáticamente ese contenedor. Para pasar al servicio oficial, coordinar una ventana y confirmar que el Redis manual es exclusivo de esta caché. El reemplazo pierde entradas temporales y requiere autorización del dueño del servicio. Si el conflicto es solo de puerto y el nombre está libre, elegir otro puerto de host libre, por ejemplo `REDIS_PORT=6380`, y ajustar `REDIS_URL` al mismo puerto. Un cambio de puerto en un contenedor Compose ya creado requiere una recreación planificada de ese servicio.

## 3. Configuración privada

Agregar o actualizar únicamente esta variable en el `.env` privado de la raíz para el proceso FastAPI en el host, ajustando el puerto si corresponde:

```dotenv
REDIS_URL=redis://127.0.0.1:6379/0
```

Conservar `DATABASE_URL`, `MONGO_URL`, `MONGO_DB`, variables de OAuth, el proyecto Compose y las credenciales propias de la computadora. La [plantilla](../../.env.example) documenta `REDIS_PORT` y `CACHE_TIMEOUT_SECONDS` (0,15 s por defecto). Un valor vacío selecciona memoria por proceso. Un valor Redis inaccesible conserva el adaptador Redis en fail-open. El Compose actual ejecuta los tres servicios de datos. En una futura topología Docker para FastAPI, el DNS sería `redis` desde la misma red, pero antes habría que validar las guardas de destino de PostgreSQL y MongoDB del modo original.

## 4. Esquema y privilegios

**Inspección de solo lectura.** El árbol Alembic y el estado real se comprueban por separado. Ejecutar desde la raíz y luego conectarse con un rol autorizado de inspección, usando las credenciales por un canal privado:

```bash
(cd backend && .venv/bin/python -B -m alembic heads && .venv/bin/python -B -m alembic history)
psql -X -h 127.0.0.1 -p "${POSTGRES_PORT:-5432}" -U "$PG_INSPECT_ROLE" -d "${POSTGRES_DB:-pokearena_db}" -W
```

```sql
BEGIN READ ONLY;
SELECT current_database(), current_user, inet_server_port(), pg_is_in_recovery();
SELECT version_num FROM public.alembic_version;
SELECT to_regclass('public.player_decks'), to_regclass('public.player_deck_cards'),
       to_regclass('public.matches'), to_regclass('public.match_searches'),
       to_regclass('public.match_players');
COMMIT;
```

| Revisión | Padre | Operación |
|---|---|---|
| `015_player_decks` | `014_identity_account_immutable` | Crea tablas de decks y cartas de deck. |
| `016_card_types_and_rarities` | `015_player_decks` | Crea y puebla catálogos de tipo y rareza, y vincula las cartas por FK. |
| `017_drop_outbox_tables` | `016_card_types_and_rarities` | Elimina con `CASCADE` seis tablas, incluidas las de Outbox y legado, y vincula el contador de códigos de cartas al catálogo de tipos por FK. |
| `018_matchmaking_and_matches` | `017_drop_outbox_tables` | Crea `matches`, `match_searches`, `match_players` y sus restricciones e índices. Es la revisión esperada por el modo original. |

Si la base está en 018 y el esquema corresponde, continuar con permisos. Si está antes de 018, verificar la cadena exacta y coordinar con el administrador. Para 016, verificar los códigos de tipo y rareza y las FK. Para 017, revisar dependencias y contadores cuyo tipo no exista en el catálogo, contemplar el retiro de procesos que usen Outbox y obtener autorización explícita para el `DROP ... CASCADE`. Verificar inventario, respaldo existente y plan de recuperación antes de aprobar esa operación. En revisión desconocida, múltiples filas, esquema desalineado, credenciales no identificadas o falta de autorización, detener la actualización.

**Operación de esquema, separada y sujeta a autorización.** El flujo versionado de [ENV-2](ENV_2_MIGRATION_GUARD_REPORT.md#h-comandos-manuales-posteriores) usa `ORIGINAL_MIGRATION_ENABLED=true`, `MIGRATION_DATABASE_URL` privada y `backend/migrate_original.py --revision ID_COMPLETO`, un avance por vez con verificación del padre y del resultado. El rol migrador autorizado requiere privilegios de creación en el esquema y control de los objetos concretos que modifica. La cuenta técnica de FastAPI se usa para DML. El administrador verifica propietarios y otorga únicamente los permisos necesarios. Las guardas de destino original esperan los nombres de rol `poke_api_user` para PostgreSQL y `poke_api_mongo` para MongoDB, y el migrador dedicado `pokearena_original_migrator`. La guarda comprueba roles sin privilegios globales. Si la computadora usa otra topología o rol, coordinar su compatibilidad antes de cambiar la configuración. [Guardas de destino](../src/shared/destinos_originales.py). Evitar `upgrade head`, `stamp` y grants globales como atajo.

**PostgreSQL.** Ejecutar como usuario técnico para revisar sus privilegios efectivos. La siguiente consulta cubre la parte relacional principal de Matchmaking una vez comprobado que las tablas existen:

```sql
BEGIN READ ONLY;
SELECT current_user, has_schema_privilege(current_user, 'public', 'USAGE') AS public_usage;
SELECT tabla, permiso, has_table_privilege(current_user, 'public.' || tabla, permiso) AS concedido
FROM (VALUES
  ('alembic_version','SELECT'), ('player_decks','SELECT'), ('player_deck_cards','SELECT'),
  ('identity_users','SELECT'), ('identity_sessions','SELECT'),
  ('player_profiles','SELECT'), ('player_cards','SELECT'), ('locations','SELECT'),
  ('catalog_cards','SELECT'), ('catalog_abilities','SELECT'), ('catalog_card_images','SELECT'),
  ('match_searches','SELECT'), ('match_searches','INSERT'), ('match_searches','UPDATE'),
  ('matches','SELECT'), ('matches','INSERT'), ('match_players','SELECT'), ('match_players','INSERT')
) AS p(tabla, permiso);
COMMIT;
```

Los bloqueos `SELECT ... FOR UPDATE` también requieren permiso `UPDATE` sobre al menos una columna de la tabla bloqueada. Si se usan grants por columna, comprobarlos con `has_column_privilege` y contrastarlos con el SQL del adaptador. Para preparar datos mediante la aplicación, verificar además los permisos que ya usan login, entrega inicial, decks y catálogo. Por ejemplo, login inserta sesiones, la entrega escribe inventario y saldos, y decks modifica sus dos tablas. Resolver cada falta con el permiso concreto del caso de uso y objeto, sin dar DDL al rol de aplicación. [Repositorio de emparejamiento](../src/modules/partidas_emparejamiento/emparejamiento/adapters/sql_emparejamiento.py) · [Repositorio de partidas](../src/modules/partidas_emparejamiento/partidas/adapters/sql_partidas.py).

**MongoDB.** Abrir `mongosh` contra el host y la base configurados, indicando servidor, usuario y `--authenticationDatabase` por separado para que solicite contraseña. Consultar `db.runCommand({connectionStatus: 1, showPrivileges: true})` y contrastar los privilegios efectivos con el adaptador. No publicar la salida con identidades o roles internos.

| Recurso en `MONGO_DB` | Permisos según uso |
|---|---|
| `cards_projection` | Lectura, inserción y actualización por upsert. Creación/verificación del índice único por código para quien lo aprovisiona. |
| `locations_catalog` | Lectura según funcionalidad e inserción/actualización por upsert en proyección de ubicaciones. |
| `card_assets.files`, `card_assets.chunks` | Lectura de imágenes, inserción al cargar y eliminación en compensación. Usar el nombre efectivo de `MONGO_GRIDFS_BUCKET`. |
| `location_images.files`, `location_images.chunks` | Lectura e inserción. Confirmar si la versión del driver requiere eliminar chunks al abortar una carga. |

Para inicializar buckets ausentes o vacíos, revisar con el administrador la creación de colecciones y los índices que requiere GridFS, o aprovisionarlos con el rol autorizado. El reconciliador de cartas y ubicaciones escribe proyecciones con la cuenta del backend. Los nombres de usuario, roles y base de autenticación se determinan localmente. [Composición de Catálogo](../src/modules/catalogo/catalogo_module.py) · [Adaptador de proyecciones](../src/modules/catalogo/gestion_cartas/adapters/mongo_card_projection.py) · [Proyección de ubicaciones](../src/modules/catalogo/gestion_ubicaciones/adapters/mongo_ubicacion_repository.py).

## 5. Arranque y diagnóstico

Tras confirmar destino, revisión y permisos, desde la raíz:

```bash
(cd backend && ORIGINAL_RUNTIME=api .venv/bin/python -B -m uvicorn src.main:app --host 127.0.0.1 --port 8000 --workers 1)
```

En otra terminal, `(cd frontend && npm run dev)`. Abrir el origen de Vite que ya tiene registrado el cliente Google. FastAPI inicia la reconciliación SQL → MongoDB, con posibles escrituras de proyecciones. Consultar desde una tercera terminal:

```bash
curl -fsS http://127.0.0.1:8000/api/v1/health
```

```json
{
  "status": "healthy",
  "environment": "development",
  "databases": {"postgres": "connected", "mongodb": "connected"},
  "cache": "redis: connected"
}
```

El HTTP 200 permite recibir el diagnóstico. Para certificar conectividad, comprobar los campos del JSON. `memory` indica configuración vacía y `redis: unavailable (fail-open)` indica un fallo de conexión de Redis.

| Síntoma | Comprobación |
|---|---|
| FastAPI sin puerto | Verificar salida de Uvicorn, proceso que escucha en 8000, guardas de destino, flags y OAuth. |
| Redis inaccesible o puerto ocupado | Revisar `docker compose ps redis`, `PING`, listener y coincidencia de `REDIS_PORT` con `REDIS_URL`. |
| Falta el cliente Python | Instalar el proyecto en el entorno virtual usado por Uvicorn y ejecutar `pip check`. |
| Revisión o permisos insuficientes | Volver al diagnóstico de §4 con la identidad del rol efectivo y revisar el objeto de la operación fallida. |
| Sesión expirada | Iniciar sesión nuevamente con la misma cuenta y usar el nuevo bearer en la terminal de pruebas. |
| Deck inválido o ubicaciones insuficientes | Aplicar las precondiciones y mecanismos del [procedimiento de demostración](MATCHMAKING_CACHE_TEST_GUIDE.md#preparación-y-convenciones). |

Evitar los atajos de aprovisionamiento legado de `manage.py setup-dev` para una actualización de datos existentes. Continuar con la [guía de pruebas](MATCHMAKING_CACHE_TEST_GUIDE.md) y el [registro de validación](MATCHMAKING_CACHE_VALIDATION.md).
