# Validación y cierre de portabilidad de Buscar Partida

La historia del sprint pide implementar una estrategia de caching apropiada para Buscar Partida. El [ADR-003](adr/ADR-003-cache-matchmaking.md) define la estrategia. El [cierre técnico](MATCHMAKING_CACHE_BACKEND.md) conserva los resultados de las etapas anteriores y su benchmark con dobles.

## CP-1 — Matriz de repositorio

Base inspeccionada: `feature/caching`, `cefd7d0`. Los cambios de ENV-7.1 en `resources/scripts/generar_cartas.py` y su prueba sin seguimiento ya estaban presentes al inicio, junto con auditorías y pruebas de otras fases. Se conservaron.

| Componente | Estado actual | Versionado | Dependencia local | Acción requerida |
|---|---|---|---|---|
| Código de caché y pruebas de Matchmaking | Correcto. Política terminal, ETag y adaptadores presentes | Sí, `30eee9f` y `25870c5` | Puerto Redis y credenciales de los sistemas existentes | Ejecutar guía en defensa |
| ADR y cierre técnico | Correcto. Arquitectura y evidencia con dobles | Sí | Ninguna | Enlazar guías y resultados manuales |
| Compose | Requiere documentación. Servicio `redis` oficial, loopback y red externa | Sí | Puerto y propiedad del contenedor, red y volúmenes preexistentes, variables Compose | Verificar recursos y arrancar solo Redis |
| Backend y frontend | Correcto. Redis declarado en `pyproject.toml`; lockfile npm existente | Sí | Entorno virtual y versión resuelta, instalación local de Node/npm | Instalar desde manifiestos, registrar versiones |
| Configuración central y plantilla | Requiere documentación. `REDIS_URL` existente; README divergía respecto de la plantilla | Sí | `.env` privado, OAuth, URLs y credenciales propios de cada máquina | Agregar solo el valor Redis y conservar el resto |
| Scripts de arranque | Requiere documentación. `manage.py dbs` puede crear recursos; `setup-dev` ejecuta aprovisionamiento legado | Sí | Nombres de servicios y recursos previos | Usar comandos explícitos para la actualización |
| Migraciones 015–018 y guarda | Requiere autorización si hay revisiones pendientes; 017 ejecuta `DROP … CASCADE` | Sí | Esquema efectivo, rol migrador y dependencias de objetos | Inventariar primero y aprobar por separado si corresponde |
| Permisos y datos | Requiere documentación y verificación externa | Reglas y operaciones versionadas; grants efectivos y datos permanecen locales | Cuenta Google, jugadores, decks, imágenes y ubicaciones | Reutilizar datos existentes; completar faltantes vía aplicación |
| Generador de cartas | ENV-7.1 aprobado para publicación en su auditoría final. 18 pruebas focalizadas aprobadas sin servicios reales | La versión histórica está en Git. El cambio ENV-7.1 y su prueba aún requieren un commit autorizado y la publicación de ese commit | Sesión `PLATFORM_ADMIN` legítima y destino permitido | Usar Crear Carta hasta que el commit autorizado esté disponible en la computadora de defensa |

## Estrategia verificada en código

`SEARCHING` pasa por PostgreSQL. El poll valida expiración, renueva `last_seen_at` y evalúa candidatos cuando corresponde. La serialización admite exclusivamente `MATCHED`, `CANCELLED` y `EXPIRED`, publicados después de cerrar la transacción SQL con éxito. La clave `mm:v2:terminal:u:{principal_id}:s:{search_id}` tiene TTL de 120 s. El valor contiene `user_id`, `search_id`, `status`, `version` y `etag`.

El controlador autentica al jugador antes de consultar. Con un `If-None-Match` concreto y coincidente, una entrada terminal válida permite devolver 304 sin consultar el repositorio de búsqueda. Una lectura sin validador, un wildcard, una entrada inválida o un fallo Redis recuperan el estado propio en SQL y evalúan el contrato HTTP. El adaptador registra fallos con nombre de operación y clase de error, y salud informa si Redis está inaccesible. La caché de partida con prefijo `match:v1:` y TTL de 300 s sigue independiente. [Servicio de búsqueda](../src/modules/partidas_emparejamiento/emparejamiento/services/emparejamiento_service.py) · [Formato de caché](../src/modules/partidas_emparejamiento/emparejamiento/services/cache_busqueda.py) · [Adaptador Redis](../src/shared/cache/redis_cache.py).

## CP-5 — Pruebas ejecutadas durante esta auditoría

Desde la raíz:

```bash
env POKEARENA_MATCHMAKING_REDIS_SMOKE=0 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  backend/.venv/bin/python -B -m pytest -p pytest_asyncio.plugin -p no:cacheprovider \
  -c backend/pyproject.toml backend/tests/test_matchmaking_cache.py -q -rs
```

**57 aprobadas, 0 fallidas, 1 omitida en 0,38 s.** Se deshabilitó explícitamente el smoke de Redis real, que escribe claves y comprueba expiración en loopback. El resto usa repositorios dobles, adaptador en memoria o cliente Redis simulado y HTTP ASGI en proceso con dependencias sustituidas. Las pruebas no utilizaron bases ni servicios reales. [Suite focalizada](../tests/test_matchmaking_cache.py).

| Cobertura | Evidencia |
|---|---|
| Búsqueda activa, heartbeat, candidatos y ausencia de publicaciones terminales | `test_activa_reutilizacion_y_current_mantienen_sql_sin_publicar` |
| Clave por usuario/búsqueda, payload exacto y defensa ante entradas inválidas | `test_clave_y_payload_minimo`, `test_rechaza_entrada_incompatible`, `test_http_cache_caliente_preserva_autorizacion_y_fallback` |
| Estados terminales, publicación después de commit y sin publicación al revertir | `test_terminal_caliente_y_publicacion_tardia`, `test_cancelar_publica_solo_despues_del_commit`, `test_expiracion_desde_poll_con_validador_activo` |
| ETag, 304, consulta normal y omisión del repo de búsqueda en hit | `test_comparacion_http`, `test_sin_validador_y_wildcard_comprueban_existencia_en_sql`, `test_http_revalidacion_y_aviso`, `test_http_cache_caliente_preserva_autorizacion_y_fallback` |
| Miss, fallo de lectura/escritura Redis y recuperación | `test_redis_falla_y_poll_continua_hasta_match`, `test_timeout_de_operacion_y_recuperacion` |
| TTL en memoria y fábrica de adaptadores | `test_ttl_memoria_y_fabrica`. El TTL con servidor real quedó fuera de esta ejecución. |

## CP-8 — Evidencia manual histórica del 6 de diciembre de 2026

Resultados reportados por el responsable en la computadora original de desarrollo, separados de la ejecución automatizada anterior. PostgreSQL **16.15**, MongoDB **7.0.45**, Redis **7.4.12**, redis-py **8.2.0**, FastAPI con Uvicorn y frontend React.

| Validación | Resultado observado |
|---|---|
| Conectividad Redis | Aprobada |
| Búsquedas activas sin escrituras terminales | Aprobada |
| Emparejamiento entre dos jugadores humanos | Aprobada |
| Almacenamiento de `CANCELLED` | Aprobada |
| Almacenamiento de `MATCHED` | Aprobada |
| TTL configurado | 120 s |
| Consulta normal | HTTP 200 |
| Consulta condicional | HTTP 304 |
| Cuerpo condicional | 0 bytes |
| Fallback con Redis inaccesible | Aprobado |
| Restauración de conexión Redis | Aprobada |

### Benchmark HTTP histórico

| Métrica | Normal | Condicional |
|---|---:|---:|
| Solicitudes | 30 | 30 |
| HTTP 200 | 30 | 0 |
| HTTP 304 | 0 | 30 |
| Media | 5,434 ms | 3,827 ms |
| Mediana | 5,313 ms | 3,699 ms |
| P95 | 6,619 ms | 4,540 ms |
| Bytes acumulados del cuerpo | 12 956 | 0 |

Las 60 solicitudes devolvieron su código esperado. La reducción media reportada fue **29,58 %**, la mediana bajó aproximadamente **30,38 %** y el P95 aproximadamente **31,41 %**. Se ahorraron **12 956 bytes de cuerpo** (100 %).

### Límites

- Las 60 mediciones fueron locales y secuenciales. Para la comparación se usaron dos caminos HTTP con semántica diferente, por lo que la diferencia de tiempo no aísla el costo de Redis frente a PostgreSQL. Los bytes corresponden al cuerpo y excluyen cabeceras y demás tráfico.
- El manual no midió consultas SQL. La autenticación puede hacerlas aun con hit. Las pruebas con dobles sustentan que se omite el repositorio de búsqueda cuando el hit es válido.
- El fallback se simuló con un destino Redis inaccesible desde el arranque de FastAPI. El escenario de caída durante una petición no formó parte del registro manual.
- `EXPIRED` está cubierto por la política y las pruebas focalizadas. No forma parte del recorrido manual histórico.
- Las ubicaciones con límite cero que se presentan como «sin límite» no cuentan como jugables en el motor actual. La prueba histórica agregó dos ubicaciones de límite positivo. Véase la [preparación de datos](MATCHMAKING_CACHE_TEST_GUIDE.md#preparación-y-convenciones).

## Comprobaciones de infraestructura y esquema durante esta auditoría

- `docker ps -a` filtrado por `pokearena-redis` mostró en la computadora original el contenedor saludable, imagen `redis:7-alpine`, etiqueta de servicio Compose `redis` y puerto publicado `127.0.0.1:6379`. La etiqueta del contenedor identifica el tag y no confirma por sí sola el parche efectivo.
- `alembic heads` confirmó una sola cabeza `018_matchmaking_and_matches`. `alembic history -r 014_identity_account_immutable:heads` confirmó la cadena 014 → 015 → 016 → 017 → 018. Esta variante de historial recorre el grafo sin conectarse a PostgreSQL.
- Git rastrea las dos plantillas públicas `.env.example` y `frontend/.env.example`. Las variantes privadas comprobadas están ignoradas. La guía usa variables y rutas de repositorio.

## Estado de portabilidad

**Nivel 1 — Reproducibilidad documentada.** Revisados infraestructura, dependencias y configuración. La [guía de actualización](MATCHMAKING_CACHE_SETUP.md) indica cómo verificar esquema, permisos y servicios existentes, y la [guía funcional](MATCHMAKING_CACHE_TEST_GUIDE.md) permite repetir la demostración sin transferir bases.

**Nivel 2 — Pendiente de validación externa.** Falta ejecutar las guías en la computadora de defensa. Su revisión Alembic, permisos, datos, autenticación y contenedor Redis deben verificarse allí.
