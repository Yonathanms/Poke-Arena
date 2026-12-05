# ADR-003 — Caché de búsquedas terminales de matchmaking

**Estado** Implementado en backend. Validado con dobles de repositorio y Redis real. Integración con PostgreSQL 018 pendiente.

## Contexto

El sprint pide implementar una estrategia de caching apropiada para Buscar Partida. La implementación previa publicaba estados activos y terminales. Una consulta SEARCHING todavía necesitaba SQL para heartbeat, caducidad y emparejamiento. Una publicación SEARCHING tardía podía tapar temporalmente una entrada terminal. La base auditada es `e8d929987adb81e5184ecd3d4a05ed03dae930bc`. El código preexistente citaba ADR-003. La búsqueda de documentos del repositorio no encontró un ADR formal con ese número.

## Alternativas

| Alternativa | Consecuencia |
|---|---|
| Conservar el comportamiento anterior | Conserva el ahorro terminal y la publicación innecesaria de SEARCHING. |
| Fortalecer el consumidor de CachePort | Preserva el SQL transaccional y el atajo terminal. Resuelve validación, orden de publicación y semántica del ETag con cambios locales. |
| Trasladar cola a Redis o añadir coordinación de versiones | Aumenta el costo de coordinación con SQL. La máquina de estados ya proporciona terminales definitivos para el flujo actual. |

## Decisión

Adaptar el consumidor de matchmaking con Cache-Aside y publicación postcommit de `MATCHED`, `CANCELLED` y `EXPIRED`. CachePort conserva `get` y `set`, con Redis o memoria seleccionados por Settings. PostgreSQL mantiene búsqueda, heartbeat, locks, candidatos, Elo, vigencia, partida y cancelación.

La clave es `mm:v2:terminal:u:{principal_id}:s:{search_id}`. Contiene dueño y búsqueda, y el valor JSON contiene únicamente `user_id`, `search_id`, `status`, `version` y `etag`. TTL de 120 s desde cada SET. Las claves antiguas caducan naturalmente. Para varios ambientes, cada Redis debe pertenecer al ambiente que lo usa o tener una separación de claves y ACL acordada antes de compartir la instancia.

Con If-None-Match explícito, la lectura valida forma, dueño, ID, estado, versión entera positiva y ETag reconstruido. Un hit útil devuelve 304 y evita la consulta de negocio a la búsqueda. Un miss, entrada inválida o condición distinta revalida la fila SQL por dueño. Las solicitudes sin condición buscan el DTO en SQL. El wildcard se comprueba desde SQL porque pregunta por existencia. El guard de la ruta corre antes de consultar caché.

El ETag débil `mm2` identifica búsqueda, estado, versión SQL, disponibilidad de Bot y presencia/contenido del aviso. El vínculo con una partida se establece en la transición que incrementa la versión. El DTO informa tiempos instantáneos en 200. React interpola el reloj y conserva el DTO si recibe 304. El contrato de UI actual interpola 60 s para Bot. Con otro umbral, el backend incorpora los segundos restantes al ETag para refrescar el DTO y el ajuste visual sigue pendiente en React. La comparación débil admite listas de etiquetas válidas y wildcard independiente. [Semántica HTTP](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.2).

Los errores previstos del adaptador retornan miss o descartan la escritura. La caché se reconstruye desde SQL, y la autorización general permanece en el guard. El costo del GET Redis en cada poll condicional activo se mide por separado. El microbenchmark demuestra la eliminación de SET activos, con beneficio de latencia activo por confirmar usando SQL real.

## Diagramas de la implementación

### Arquitectura

```mermaid
flowchart LR
  React["React y cliente HTTP"] --> HTTP["FastAPI y guard de jugador"]
  HTTP --> Servicio["EmparejamientoService"]
  Servicio --> Repo["Repositorio de emparejamiento"]
  Repo --> SQL[("PostgreSQL")]
  Servicio --> Puerto["CachePort"]
  Puerto --> Redis["Redis si REDIS_URL está configurado"]
  Puerto --> Memoria["Memoria en otro caso"]
```

### Poll activo

```mermaid
sequenceDiagram
  participant H as HTTP autorizado
  participant E as EmparejamientoService
  participant C as CachePort
  participant P as PostgreSQL
  H->>E: GET con ETag de búsqueda activa
  E->>C: Buscar metadato terminal
  C-->>E: Miss o ETag distinto
  E->>P: Lock y verificar vencimiento
  E->>P: Renovar heartbeat e intentar match si vigente
  P-->>E: Commit
  E-->>H: 304 si equivalente o 200 con cambios
```

### Hit terminal

```mermaid
flowchart LR
  A["Guard autoriza al jugador"] --> B["GET terminal por dueño e ID"]
  B --> C["Validar identidad, versión, estado y ETag"]
  C --> D["Condición coincide"]
  D --> E["304 sin consulta SQL de búsqueda"]
```

### Miss

```mermaid
flowchart LR
  A["Entrada ausente, inválida o ETag distinto"] --> B["Consultar fila propia SQL"]
  B --> C["Aplicar reglas de estado"]
  C --> D["Commit"]
  D --> E["Publicar si es terminal"]
  E --> F["200 o 304 según la condición"]
```

### Redis indisponible

```mermaid
flowchart LR
  A["GET Redis"] --> B["Error previsto o timeout"]
  B --> C["Adaptador devuelve miss"]
  C --> D["Decisión en PostgreSQL"]
  D --> E["Respuesta con semántica normal"]
```

### Publicación postcommit

```mermaid
sequenceDiagram
  participant E as EmparejamientoService
  participant P as PostgreSQL
  participant C as CachePort
  E->>P: Abrir transacción y resolver búsqueda
  alt Commit exitoso y estado terminal
    P-->>E: Estado definitivo
    E->>C: SET metadato con TTL de 120 s
  else Commit exitoso y SEARCHING
    P-->>E: Estado activo
    Note over E,C: Publicador descarta la entrada activa
  else Rollback
    P-->>E: Fallo de persistencia
    Note over E,C: Sin publicación de transición
  end
```

## Consecuencias y evidencia

- El terminal conserva el atajo 304 y se elimina el reemplazo por publicaciones activas tardías. Los clientes siguen usando los endpoints y DTOs existentes.
- Las publicaciones terminales se apoyan en la inmutabilidad de la máquina de estados. Borrados administrativos, restauración o cambios de esa máquina podrían requerir invalidación exacta de claves, otro namespace o comprobación SQL previa.
- El aislamiento real entre instancias presupone que comparten el Redis del ambiente. El adaptador en memoria ofrece aislamiento por proceso/event loop.
- Las pruebas verificaron Redis real, TTL observado, expiración de una clave de prueba de un segundo, reconstrucción tras decodificación inválida y lectura desde otro cliente Redis. Con PostgreSQL 014, la prueba funcional con dos API y SQL real queda pendiente. [Evidencia, pruebas y benchmark](../MATCHMAKING_CACHE_BACKEND.md).
