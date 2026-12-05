# ENV-2 — Guarda de migraciones PostgreSQL

## A. Resumen ejecutivo

**Implementado y validado con dobles.** La guarda anterior exigía la revisión 008 como origen mientras el punto de entrada pedía 018. El CLI requiere ahora `--revision ID_COMPLETO` y autoriza un solo avance por invocación. Comprueba la arista contra el DAG de Alembic y, durante la transacción, comprueba identidad, toma un advisory lock, verifica el padre efectivo en `public.alembic_version` y deja que Alembic ejecute la revisión y actualice su propia versión.

Se ejecutaron 88 pruebas unitarias y estáticas sin motores. La ejecución y la verificación del DDL real quedan para el operador en una ventana autorizada. Los requisitos de respaldo, permisos temporales y aprobación de la revisión destructiva 017 siguen vigentes. [Auditoría 014–018](../../docs/auditorias/AUDITORIA_MIGRACIONES_POSTGRESQL_014_018.md).

## B. Estado Git

- Rama `feature/caching`, commit base `25870c57a350d1b63329ea9dbc97c606911144b7`. La referencia local de seguimiento estaba un commit atrás. El HEAD incorpora `cache_busqueda.py`, sus pruebas y su documentación, a diferencia del corte usado por la auditoría de migraciones.
- El estado inicial carecía de modificaciones rastreadas. Se conservaron ocho pruebas backend locales sin rastrear, `docs/` y `frontend/tests/`. Entre ellas estaba la prueba histórica de originales que usa la interfaz sin argumento y prueba el corte anterior.
- Cambios de ENV-2 en cuatro archivos rastreados de infraestructura y dos archivos nuevos descritos en D y J. Sin cambios de rama, índice, migraciones históricas, caching ni configuración privada.

## C. Arquitectura y flujo

1. **CLI.** `argparse` exige una aparición de `--revision` con el ID completo. La CLI invoca el servicio de infraestructura y muestra diagnósticos sanitizados.
2. **Política.** `MigrationSettings` valida el opt-in y la URL dedicada. La lista aprobada se define una sola vez con 014 como origen y 018 como límite. `ScriptDirectory` verifica los padres, rechaza bifurcaciones del tramo, múltiples padres, dependencias adicionales y ciclos. Los IDs fuera del tramo quedan fuera aunque existan en el DAG.
3. **Autorización.** Un plan inmutable vincula la instancia de `Config`, el origen y el destino exactos. El `ContextVar` lo expone solo durante la llamada oficial a Alembic. El `finally` invalida el plan y restaura el contexto anterior. Las copias asíncronas tampoco pueden reutilizar la autorización vencida.
4. **Transacción.** `env.py` compara la identidad del objeto `Config` y el destino literal antes de conectar y antes del DDL. En originales configura `public` como esquema de versionado y usa una única transacción DDL con `READ COMMITTED` para leer el origen después de adquirir el lock. El rol autenticado, la sesión TCP y la existencia del rol separado de API se comprueban dentro de esa transacción. El lock usa `pg_try_advisory_xact_lock` y `lock_timeout` local de 3 s. Solo con una fila que coincide con el padre autorizado se llama a `context.run_migrations()`.
5. **Aislamiento.** El camino no original conserva su validación de destino, conexiones inyectadas permitidas y configuración transaccional anterior. Rechazos de CLI directa sobre originales, pytest, inyección protegida, offline y autogeneración se mantienen.

## D. Archivos y funciones

| Ruta | Función o clase | Responsabilidad y cambio | Reúso |
|---|---|---|---|
| [backend/migrate_original.py](../migrate_original.py) | `main` | Exige destino, rechaza argumentos ambiguos y controla qué diagnósticos salen a terminal. | `argparse` y punto de entrada existente. |
| [backend/src/database/postgresql/revisiones.py](../src/database/postgresql/revisiones.py) | `REVISION_IDENTIDAD_INMUTABLE`, `REVISIONES_CORTE_ORIGINAL` | Define los límites explícitos de autorización. Los identificadores se reutilizan en las revisiones compatibles. | `REVISION_TIPO_CUENTA` y conjuntos existentes. |
| [backend/src/database/postgresql/migracion_original.py](../src/database/postgresql/migracion_original.py) | `PlanMigracionOriginal`, `_derivar_transiciones`, `ejecutar_upgrade_original`, `obtener_plan_original` | Valida el recorrido, construye el plan y limita su vigencia a la invocación. | `MigrationSettings`, `ScriptDirectory`, `ContextVar` y `command.upgrade`. |
| [backend/src/database/postgresql/migracion_original.py](../src/database/postgresql/migracion_original.py#L116) | `verificar_origen_original` | Comprueba la sesión y permisos globales, toma el lock y valida exactamente una fila de versión. | `IDENTIDAD_SQL`, `identidad_original_valida` y roles existentes. |
| [backend/alembic/env.py](../alembic/env.py) | `_exigir_plan_original`, `run_migrations_online`, `do_run_migrations` | Verifica identidad de Config/destino e integra la guarda con el contexto transaccional de Alembic. | Motor AsyncEngine existente, guardas de entorno y rama aislada. |
| [backend/tests/test_env2_migration_guard.py](../tests/test_env2_migration_guard.py) | Pruebas de CLI, DAG, autorización y transacción | Monta `env.py` real con contexto Alembic local y sustituye motor, conexión, DDL y comando oficial. | Convenciones de fixtures y pruebas de configuración del repositorio. |

## E. SOLID, Clean Code y DRY

SRP separa entrada CLI, política del DAG, contexto temporal y comprobaciones SQL. Para OCP, extender el corte requiere revisar sus límites explícitos y volver a comprobar el grafo, sin reescribir la validación de destino. LSP conserva el comportamiento de las migraciones aisladas y la interfaz de `MigrationSettings`. ISP mantiene las operaciones SQL en la interfaz de conexión existente. DIP mantiene `env.py` como coordinador y permite probarlo con un doble de conexión.

La política declara los IDs una sola vez y contrasta los padres del DAG. Se reutilizan las comprobaciones de identidad PostgreSQL y la configuración de Alembic. Los fallos previstos tienen salidas explícitas. En el límite del CLI se sanitiza también una excepción inesperada, sin exponer URLs o SQL. Los docstrings explican por qué se exige un padre real, cuándo se libera el lock y cómo se invalida la autorización temporal.

## F. Seguridad

| Origen aplicado | Único destino permitido |
|---|---|
| `014_identity_account_immutable` | `015_player_decks` |
| `015_player_decks` | `016_card_types_and_rarities` |
| `016_card_types_and_rarities` | `017_drop_outbox_tables` |
| `017_drop_outbox_tables` | `018_matchmaking_and_matches` |

- **Protecciones conservadas.** URL original exacta y separada de la API, driver `postgresql+asyncpg`, modo `development`, migrador `pokearena_original_migrator` y opt-in `ORIGINAL_MIGRATION_ENABLED=true`. Se preservan los rechazos de privilegios globales, conexiones originales inyectadas, operación directa de Alembic sobre originales, pytest, autogeneración y modo offline. La CLI oficial llama a upgrade. Downgrade y stamp carecen de un plan autorizado.
- **Protecciones nuevas.** El ID literal debe coincidir con el plan y estar en el tramo exacto. Se rechazan abreviaturas, alias, destinos posteriores, saltos, repeticiones y retrocesos. Ausencia de tabla o cardinalidad distinta de uno impiden migrar. La sesión debe usar TCP con el mismo usuario de sesión y efectivo. La cuenta de aplicación debe existir separadamente. Un fallo de revisión exige diagnóstico y no se corrige con stamp ni DML sobre la tabla de versionado.
- **Coordinación.** Un lock ocupado produce rechazo inmediato. El advisory lock se libera con el commit o rollback y solo coordina migradores que siguen el mismo protocolo. El timeout limita la espera de locks PostgreSQL de esa transacción. La ventana de mantenimiento debe controlar a los demás escritores. La autorización del CLI no sustituye la aprobación de la operación destructiva 017.

## G. Pruebas y evidencia

Comando ejecutado desde `backend/`. La prueba histórica seleccionada compara bytes de las revisiones recuperadas con su manifiesto.

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -q -ra -p no:cacheprovider \
  tests/test_env2_migration_guard.py tests/test_infrastructure_config.py \
  tests/test_alembic_recovery.py::test_recovered_files_match_historical_bytes
```

| Resultado final | Casos |
|---|---:|
| ENV-2 | 72 aprobados |
| Configuración de infraestructura | 8 aprobados |
| Integridad de archivos históricos | 8 aprobados |
| Total | **88 aprobados, 0 fallidos, 0 omitidos en la selección** |

Se ejercitaron las cuatro aristas aprobadas, bloqueos de configuración, DAG y plan, identidad y roles, tabla de versión y cardinalidad, orden lock→lectura, timeout local, rechazo sin DDL, rollback simulado y limpieza después de éxito, error y copia de contexto. También se verificaron caminos aislados con conexión simulada inyectada y con fábrica simulada. Se ejecutaron `git diff --check`, comprobación AST de archivos Python modificados y nuevos, y `git diff --exit-code HEAD -- backend/alembic/versions`. Las tres comprobaciones aprobaron. Se excluyeron las suites de reconstrucción y las pruebas que conectan a SQL, Redis o MongoDB. El archivo local histórico que aún modela 008 se conservó fuera de la selección. Los dobles no demuestran la ejecución real de DDL, los locks del servidor ni el estado de permisos del futuro operador.

## H. Comandos manuales posteriores

**Documentación para una ventana posterior. Estos comandos no se ejecutaron en ENV-2.** Desde `backend/`, cargar `MIGRATION_DATABASE_URL` por canal privado y validar destino, rol y revisión antes de cada comando. Requiere respaldo PostgreSQL y MongoDB verificado, ausencia coordinada de escritores, permisos temporales y aprobación explícita de 017. Consultar [respaldo y recuperación](../../docs/auditorias/AUDITORIA_MIGRACIONES_POSTGRESQL_014_018.md#L163) y [validación posterior](../../docs/auditorias/AUDITORIA_MIGRACIONES_POSTGRESQL_014_018.md#L417).

```bash
ORIGINAL_MIGRATION_ENABLED=true .venv/bin/python -B migrate_original.py --revision 015_player_decks
# Verificar padre de la próxima operación: 015_player_decks.

ORIGINAL_MIGRATION_ENABLED=true .venv/bin/python -B migrate_original.py --revision 016_card_types_and_rarities
# Verificar 016_card_types_and_rarities y volver a revisar respaldos y dependencias de 017.

ORIGINAL_MIGRATION_ENABLED=true .venv/bin/python -B migrate_original.py --revision 017_drop_outbox_tables
# Solo con aprobación explícita de 017. Verificar 017_drop_outbox_tables al terminar.

ORIGINAL_MIGRATION_ENABLED=true .venv/bin/python -B migrate_original.py --revision 018_matchmaking_and_matches
# Verificar 018_matchmaking_and_matches, restricciones, índices y grants.
```

Ejecutar un comando por vez. Continuar solo después de verificar el estado resultante de la revisión precedente en PostgreSQL. Detener ante código de salida distinto de cero, lock ocupado, permisos insuficientes, diferencia de versión o dependencia inesperada. Confirmar el resultado real en solo lectura antes de decidir un reintento. Desactivar los permisos temporales conforme al plan operativo después de la última verificación.

## I. Riesgos pendientes

| Clasificación | Hallazgo |
|---|---|
| Defecto confirmado de entorno | La auditoría registró el original en 014 y el migrador en NOLOGIN sin las ACL temporales que requiere el corte. No se volvieron a consultar ni a cambiar en ENV-2. |
| Riesgo inferido | Dos procedimientos cooperantes se excluyen por advisory lock. Otros clientes pueden mantener locks o escribir fuera de ese protocolo, de ahí la necesidad de una ventana. |
| Limitación de evidencia | Falta ejecución sobre el PostgreSQL real. Las pruebas históricas locales de originales conservan supuestos del corte anterior y algunas tienen escenarios que conectan a motores. |
| Fuera de alcance | Destrucción 017, recuperación, preparación de datos, ACL de aplicación y Mongo, adaptación del seed y validación posterior integral de caché. |

## J. Resumen del diff

`git status --short` muestra los cuatro archivos modificados de D, más los dos de esta etapa sin rastrear. `git diff --stat` informa **206 inserciones y 56 eliminaciones en cuatro archivos rastreados**. Esta cifra excluye los archivos nuevos que siguen sin preparar para commit. `git diff --check` terminó correctamente.

Archivos nuevos de ENV-2 que deben acompañar a los cuatro archivos modificados cuando se autorice versionarlos:

- `backend/tests/test_env2_migration_guard.py`
- `backend/docs/ENV_2_MIGRATION_GUARD_REPORT.md`

No se abrieron conexiones a motores, no se ejecutaron migraciones ni semillas y no se modificaron PostgreSQL, MongoDB, Redis, permisos, credenciales ni datos. No se iniciaron servicios ni se crearon ambientes o respaldos. No se ejecutó commit ni push.
