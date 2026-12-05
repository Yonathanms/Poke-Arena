# Cierre técnico — Caché de Buscar Partida

## A. Resumen ejecutivo

**Rama** `feature/caching` · **Base** `e8d929987adb81e5184ecd3d4a05ed03dae930bc` · **Fecha** 5 de diciembre de 2026.

El requisito del sprint pide caching apropiado para Buscar Partida. El código ahora publica únicamente búsquedas terminales, después del commit, con clave de búsqueda y propietario, JSON mínimo y TTL de 120 s. El GET condicional valida la entrada y puede responder 304. Los demás recorridos conservan SQL y la autenticación previa. El ETag débil representa estado de UI, oferta Bot y avisos. Los endpoints y DTOs existentes siguen siendo los mismos.

La implementación se probó con repositorio doble y con Redis real. El PostgreSQL local está en `014_identity_account_immutable` y carece del esquema de decks y partidas. Por ello, la aceptación integral sobre servicios reales y el benchmark de extremo a extremo quedan pendientes. [ADR-003 y diagramas](adr/ADR-003-cache-matchmaking.md) · [Auditoría de referencia](../../docs/auditorias/AUDITORIA_CACHE_MATCHMAKING_Y_PLAN.md).

## B. Estado por etapa

| Etapa | Estado | Evidencia | Pendientes |
|---|---|---|---|
| CACHE-1 | PARCIAL | Rama confirmada, contenedores y volúmenes inspeccionados, Redis declarado iniciado, PING correcto y catálogo SQL de solo lectura verificado | Revisión 018, datos de prueba de juego y API real habilitada con la guarda vigente |
| CACHE-2 | COMPLETADO | Publicador único poscommit y terminal. Clave v2, TTL y validación estricta probados | Acreditar ahorro en SQL real en CACHE-4/5 |
| CACHE-3 | COMPLETADO | ETag débil, 304 vacío, comparación de listas/wildcard, avisos, Bot y heartbeat validados con rutas ASGI y doble de repositorio | Ajuste visual cuando se despliegue un umbral Bot distinto de 60 s, documentado para Antigravity |
| CACHE-4 | PARCIAL | 57 pruebas sin motores y prueba adicional con Redis real. Dos clientes Redis, valores inválidos, fallback, TTL, concurrencia simulada y Bot con match ID | CP-01 a CP-11 con SQL real donde aplique, autenticación real, carreras SQL y dos API completas |
| CACHE-5 | PARCIAL | 32 combinaciones comparables, Redis real y dobles. Se midieron latencias, HTTP y costo de operaciones por camino | Medir con SQL y autorización reales, distribución de terminales del frontend y varias repeticiones |
| CACHE-6 | COMPLETADO | ADR, seis diagramas e informe con comandos, resultados, limitaciones y ruta de desbloqueo | Incorporar evidencia de aceptación integral cuando exista |

## C. Archivos modificados

| Archivo | Funciones y responsabilidad | Principio y reúso |
|---|---|---|
| [backend/src/modules/partidas_emparejamiento/emparejamiento/services/emparejamiento_service.py](../src/modules/partidas_emparejamiento/emparejamiento/services/emparejamiento_service.py) | `_a_resultado`, `_publicar_cache_busqueda`, `consultar_busqueda`, `consultar_busqueda_actual`. Mantienen transacción y coordinación, delegan a la política de caché y comparan ETag tras SQL para activas | SRP y DIP. Reusa CachePort, transacción, FSM y publicación postcommit común |
| [backend/src/modules/partidas_emparejamiento/emparejamiento/services/cache_busqueda.py](../src/modules/partidas_emparejamiento/emparejamiento/services/cache_busqueda.py) | `clave_cache_busqueda`, `generar_etag_busqueda`, `serializar_busqueda_terminal` y `validar_etag_terminal`. Política específica, separada de Redis y del reloj/locks SQL | SRP, OCP y DRY. Reusa estados y generador ETag compartido y comprueba el mismo formato al leer |
| [backend/src/shared/http_etag.py](../src/shared/http_etag.py) | `generar_etag` admite opción débil, `coincide_if_none_match` valida listas, comas dentro de etiquetas y wildcard | SRP y OCP. La salida fuerte sigue siendo el valor predeterminado y `respuesta_no_modificada` se reutiliza |
| [backend/src/shared/cache/redis_cache.py](../src/shared/cache/redis_cache.py) | `RedisCacheAdapter.get` convierte un error Unicode del cliente en miss y usa el registro de fallos existente | LSP e ISP. Respeta la semántica de CachePort sin cambiar el puerto ni duplicar adaptadores |
| [backend/tests/test_matchmaking_cache.py](../tests/test_matchmaking_cache.py) | Pruebas de formato, TTL, fallback, 304, autorización de ruta inyectada, poscommit y orquestación. `Arnes` y `cliente_prueba` reutilizables para medición | DIP mediante dobles y CachePort. Las pruebas con motor real Redis son opt-in |
| [backend/tests/benchmark_matchmaking_cache.py](../tests/benchmark_matchmaking_cache.py) | `medir` y `cargar_base` comparan servicio base y actual a través del router | SRP. Reusa arnés, adaptadores y contadores de los adaptadores |
| [backend/docs/adr/ADR-003-cache-matchmaking.md](adr/ADR-003-cache-matchmaking.md) y este informe | Decisión, diagramas, evidencia y límites | Documentación vinculada al código y al contrato previo |

## D. Pruebas

Los comandos se lanzan desde `backend/` con las dependencias declaradas disponibles. En esta ejecución se usó Python 3.12.16 y redis-py 8.2.0 desde un directorio temporal vía `PYTHONPATH`. La dependencia ya estaba declarada y el virtualenv del proyecto carecía de ese paquete.

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -q -ra -p no:cacheprovider tests/test_matchmaking_cache.py
POKEARENA_MATCHMAKING_REDIS_SMOKE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -q -ra -p no:cacheprovider tests/test_matchmaking_cache.py
```

| Corrida | Aprobadas | Fallidas | Omitidas | Alcance |
|---|---:|---:|---:|---|
| Suite sin motores | 57 | 0 | 1 | El caso Redis real requiere opt-in. Los endpoints se montan con ASGI y repositorio/autorización simulados. |
| Suite con Redis local | 58 | 0 | 0 | Dos clientes del Redis declarado. TTL configurado observado en la clave terminal, expiración efectiva de una clave de 1 s y fallback tras UTF-8 inválido sobre una clave de prueba. |

El primer intento de la corrida con Redis real falló por el bloqueo del sandbox sobre sockets de loopback. Se repitió con permiso de ejecución y aprobó. La prueba opt-in usa dos clientes y servicios en un proceso. La demostración de dos instancias FastAPI con SQL real sigue pendiente. Con el doble de partida, la aceptación de Bot y el match humano por polling conservaron el vínculo y publicación de versión de partida.

| Caso de integración | Evidencia disponible y límite |
|---|---|
| CP-01, CP-02, CP-03 | Simulados con router/dependencias y repo doble. Verificados heartbeat, reintento, cero SET activos, hit terminal que omite el método de repositorio y reconstrucción en miss. SQL de juego y guard real pendientes. |
| CP-04 | TTL de 120 s observado en el Redis real, expiración de 1 s verificada y expiración exacta de 120 s con reloj de memoria controlado. Pendiente seguir el recurso SQL real tras vencimiento. |
| CP-05, CP-06 | Se inyectaron error, timeout y recuperación del cliente. Poll, match y fallback verificados con repositorio doble. El Redis compartido siguió activo. |
| CP-07 | JSON incompatible con ASGI y bytes inválidos en Redis real. Fallback probado con repositorio doble. |
| CP-08 | 401 por credencial rechazada en guard doble y 404 para otro usuario con caché caliente/condición. Sesión, rol y paquete reales pendientes. |
| CP-09 | Orden postcommit/rollback y publicación activa tardía probados de forma controlada con dobles. Locks, cancelación simultánea y unicidad bajo concurrencia real pendientes. |
| CP-10 | Hit desde un segundo servicio con conexión Redis distinta. Dos procesos FastAPI con PostgreSQL 018 pendientes. |
| CP-11 | Se recuperó el `match_id` en Bot y match humano simulado. Ingreso a partida y tablero con datos reales pendientes. |

## E. Benchmark

Se comparó el servicio base cargado desde Git en un archivo temporal y el actual, con el mismo cliente ASGI, fixture sintético, semántica HTTP y repositorio doble. Se ejecutaron 10 solicitudes de calentamiento y 60 mediciones por combinación, una solicitud a la vez. Redis frío usó IDs inéditos. Redis caliente usó el mismo ID precargado y el control sin almacenamiento usó un doble de CachePort. Fallo Redis se inyectó mediante el cliente del adaptador, sin detenerlo. Los logs de fallo se omitieron dentro del microbenchmark para separar su I/O del tiempo medido. El baseline usa el mismo código compartido de comparación HTTP y adaptador para el caso de fallo previsto.

```bash
git show e8d929987adb81e5184ecd3d4a05ed03dae930bc:backend/src/modules/partidas_emparejamiento/emparejamiento/services/emparejamiento_service.py > /tmp/pokearena-emparejamiento-base.py
cd backend
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m tests.benchmark_matchmaking_cache \
  --muestras 60 --redis --servicio-base /tmp/pokearena-emparejamiento-base.py
```

Medidas en ms y conteos sobre las 60 solicitudes medidas. GET/SET cuentan llamadas al puerto y en Redis sano corresponden a operaciones del adaptador. Lecturas y heartbeat cuentan llamadas al repositorio doble. Un 304 terminal útil evita la lectura de negocio en este arnés. El guard doble ejecuta la comprobación de transición HTTP y carece de consultas SQL.

| Escenario | Corrida | p50 / p95 / p99 | req/s serial | GET / SET | Hits / útiles | Lecturas / heartbeat | HTTP y bytes de cuerpo |
|---|---|---|---:|---:|---:|---:|---|
| Activa | Redis base | 0,760 / 1,072 / 1,701 | 1.146,6 | 60 / 60 | 60 / 0 | 60 / 60 | 60×304 · 0 B |
| Activa | Redis actual | 0,764 / 1,030 / 1,456 | 1.220,7 | 60 / 0 | 0 / 0 | 60 / 60 | 60×304 · 0 B |
| Activa | Memoria actual | 0,199 / 0,224 / 0,457 | 4.902,9 | 60 / 0 | 0 / 0 | 60 / 60 | 60×304 · 0 B |
| Activa | Control sin almacenamiento actual | 0,199 / 0,225 / 0,250 | 4.955,0 | 60 / 0 | 0 / 0 | 60 / 60 | 60×304 · 0 B |
| Terminal fría con ETag | Redis actual | 0,701 / 1,075 / 1,251 | 1.334,4 | 60 / 60 | 0 / 0 | 60 / 0 | 60×304 · 0 B |
| Terminal caliente con ETag | Redis actual | 0,413 / 0,456 / 0,729 | 2.374,6 | 60 / 0 | 60 / 60 | 0 / 0 | 60×304 · 0 B |
| Terminal caliente con ETag | Control sin almacenamiento actual | 0,184 / 0,210 / 0,218 | 5.357,6 | 60 / 60 | 0 / 0 | 60 / 0 | 60×304 · 0 B |
| Terminal caliente sin ETag | Redis base | 0,683 / 0,760 / 1,040 | 1.438,1 | 60 / 60 | 60 / 0 | 60 / 0 | 60×200 · 22.620 B |
| Terminal caliente sin ETag | Redis actual | 0,447 / 0,478 / 0,537 | 2.228,7 | 0 / 60 | 0 / 0 | 60 / 0 | 60×200 · 22.620 B |
| Activa | Fallo inyectado actual | 0,209 / 0,265 / 0,531 | 4.517,5 | 60 / 0 | 0 / 0 | 60 / 60 | 60×304 · 0 B |

En Redis real no se registraron errores en estas corridas. Activa y terminal fría actuales tuvieron 60 misses cada una, y fallo inyectado registró 60 errores en activa. La publicación de SEARCHING bajó de 60 a 0. El camino terminal sin ETag eliminó 60 GET frente a la base. El caso caliente con condición evitó 60 accesos al doble. El tiempo del doble es menor que el de PostgreSQL y el transporte ASGI carece de socket HTTP. Estas latencias caracterizan la ruta en el arnés, con p99 sensible a muestras pequeñas. No hay una medición de rendimiento de producción. El frontend suele detener polling al conocer una transición terminal, y la frecuencia real de hits terminales no se midió. Se evaluó omitir GET Redis para validadores activos inequívocos y se dejó pendiente de una medición representativa con autorización y SQL reales.

## F. Seguridad del entorno real

- Contenedores originales PostgreSQL y MongoDB permanecieron saludables en puertos de loopback `5432` y `27017`. Se inspeccionaron el estado y los volúmenes y se ejecutó una consulta de esquema sobre PostgreSQL en `BEGIN READ ONLY`. Resultado `014_identity_account_immutable`. Ausentes `player_decks`, `player_deck_cards`, `match_searches`, `matches` y `match_players` y los dos índices de unicidad parcial de juego. Cabeza declarada `018_matchmaking_and_matches`. [Revisión](../src/database/postgresql/revisiones.py#L5) · [015](../alembic/versions/015_player_decks.py) · [018](../alembic/versions/018_matchmaking_and_matches.py).
- El Redis declarado se inició con `docker compose up -d --no-deps --no-recreate redis` y quedó saludable en `6379`. Se obtuvo `PONG`. La configuración privada efectiva consultada sin mostrar secretos tenía `REDIS_URL` ausente y modo original deshabilitado, por lo que la selección teórica es memoria y el arranque actual está rechazado por la guarda de destinos. Las pruebas opt-in eligieron el Redis declarado directamente. El backend FastAPI completo no se inició. [Composición](../src/shared/cache/__init__.py#L14) · [Guardas y lifespan](../src/main.py#L37).
- Se usaron filas y sesiones simuladas en memoria y claves Redis de prueba con UUID y TTL. La prueba de Redis generó una entrada terminal y una clave auxiliar de 1 s. El benchmark generó claves efímeras para las dos versiones, incluidas claves v1 únicamente en la corrida histórica. TTL de 120 s, sin barrido ni borrado. PostgreSQL y MongoDB recibieron cero escrituras de esta ejecución. No hubo cuentas, filas o commits de negocio creados ni limpieza persistente pendiente. Los datos de juego no pudieron prepararse sobre el esquema 014.
- **Desbloqueo de 018.** El tramo 015–018 agrega decks, cambia restricciones de catálogo, elimina seis tablas heredadas con `DROP TABLE IF EXISTS … CASCADE` en 017 y agrega las tablas e índices de juego. 015, 016 y 018 incluyen grants condicionados dentro de las migraciones. El punto de entrada de migración para originales apunta a la cabeza, pero `alembic/env.py` todavía comprueba origen exacto 008. Así, el entorno en 014 exige un plan específico de upgrade y una revisión de la guarda, además de autorización explícita del operador. Antes de ejecutar, verificar dependencias de los objetos que elimina 017, respaldos y recuperación, roles/ACL y datos de prueba identificados. Después validar tablas, restricciones, permisos y el impacto del reconciliador al habilitar API. No se ejecutaron migraciones, no se modificaron guardas/credenciales y no se detuvieron servicios. [Guardia de origen](../alembic/env.py#L40) · [Migración 017](../alembic/versions/017_drop_outbox_tables.py#L30).

## G. Riesgos residuales

| Clasificación | Hallazgo y límite |
|---|---|
| Defecto confirmado de entorno | La API actual necesita 018 para matchmaking y su destino original está en 014. El flujo original de Alembic verifica 008 como origen, y el paso 017 tiene impacto destructivo. |
| Riesgo inferido | Un terminal cacheado supone la inmutabilidad de la FSM. Futuras operaciones administrativas, restauración, cambio de dueño o borrados de fila requieren revisar invalidación. El wildcard consulta SQL incluso con caché caliente. |
| Limitación de evidencia | Faltan autorización real por sesión, unicidad en carreras, dos instancias FastAPI con SQL, latencias de extremo a extremo y frecuencia de hits terminales de frontend. |
| Fuera de alcance · Antigravity | `MatchmakingWaitingCard.tsx` calcula Bot con `60 - liveElapsedSeconds`. Para umbral no predeterminado, anclar con `bot_offer_in_seconds` al recibir un DTO y descontar tiempo local. La aceptación es que a umbrales 30, 60 y 90 s el reloj coincida con el servidor y un 304 no lo reinicie. El botón sigue gobernado por `bot_offer_available`. [Componente](../../frontend/src/web_player/modules/partidas/components/MatchmakingWaitingCard.tsx#L31). |
| Fuera de alcance · Antigravity | `useMatchmaking.ts` aborta polls pero carece de una generación común para poll, refresh y mutación. Si se reproduce una reversión de UI, asociar respuestas a la búsqueda y generación activas y descartar las anteriores. Aceptación con cancelación y transición MATCHED concurrentes y una respuesta demorada. [Hook](../../frontend/src/web_player/modules/partidas/hooks/useMatchmaking.ts#L151). |

## H. Guía de defensa

1. PostgreSQL decide el juego porque sus transacciones, restricciones y locks coordinan búsquedas, candidatos y partidas. La búsqueda activa requiere heartbeat, expiración y matching, por lo que el publicador descarta SEARCHING.
2. Cache-Aside consulta un metadato terminal cuando hay un validador aplicable. Un hit útil evita el repositorio de búsqueda. Un miss por entrada ausente, inválida o expirada consulta SQL y reconstruye el valor. El TTL de 120 s limita cuánto se conserva desde el último SET.
3. El ETag débil valida equivalencia de los datos que la UI usa para decidir. Un 304 conserva el DTO previo. Los GET activos realizan el trabajo SQL antes del 304. Al cambiar aviso, disponibilidad o estado, el ETag y la respuesta cambian.
4. Redis se usa como optimización. El adaptador convierte fallos previstos de lectura en miss y publica de mejor esfuerzo. La autorización general, clave por dueño y verificación de contenido preceden al atajo terminal.
5. SRP separa representación y comunicación. OCP conserva la posibilidad de sustituir adaptadores. LSP preserva miss y TTL en ambos. ISP mantiene CachePort sin operaciones nuevas. DIP conecta el servicio al puerto y DRY reutiliza transacción, publicador y ETag.
6. Mostrar `iniciar_busqueda`, `consultar_busqueda`, `consultar_busqueda_actual`, `cancelar_busqueda`, `aceptar_bot` y `_publicar_cache_busqueda`. Para la defensa, usar las pruebas de 304, postcommit, aislamiento por dueño y degradación, con la limitación de SQL simulado visible.

**Control de cambios.** Se respetaron los archivos no rastreados preexistentes. No se alteraron frontend, manifiestos, migraciones, ACL ni configuración privada. No se ejecutó commit ni push.
