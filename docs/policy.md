# Policy soportada

Contrato vigente para `backupkit precheck`, `backupkit backup`, `backupkit verify-artifact` y `backupkit restore-test`.

## Principios

- cada concepto tiene un único nombre;
- no existen aliases de configuración;
- los campos requeridos dependen del comando y del adapter;
- las rutas relativas de artefactos se resuelven respecto de `artifact.output_dir`;
- los paths registrados por artefactos nuevos son absolutos.

## Ejemplo válido para backup

```yaml
project:
  name: mysql-basic

resource:
  name: mysql-main
  type: mysql
  connection:
    host: 127.0.0.1
    port: 3306
    database: app
    username: root

artifact:
  output_dir: ./var/output

runtime:
  lock_dir: ./var/locks

prechecks:
  require_free_space_mb: 256
  warn_free_space_below_mb: 512
  connectivity_timeout_sec: 3
  require_tools:
    - mysql_query_client
    - mysql_dump_client
    - gzip_provider
    - hash_provider

notifications:
  telegram:
    enabled: true
    notify_on:
      - WARN
      - ERROR
```

## Ejemplo válido para verify-artifact

Las rutas se expresan como nombres relativos a `artifact.output_dir`:

```yaml
project:
  name: mysql-basic

resource:
  name: mysql-main
  type: mysql

artifact:
  output_dir: ./var/output
  path: mysql-basic__mysql-main__20260330T120000Z.sql.gz
  metadata_path: mysql-basic__mysql-main__20260330T120000Z.sql.gz.metadata.json

runtime:
  lock_dir: ./var/locks

prechecks:
  require_free_space_mb: 64
  require_tools:
    - gzip_provider
    - hash_provider

notifications:
  telegram:
    enabled: true
    notify_on:
      - WARN
      - ERROR
```

También se pueden usar paths absolutos:

```yaml
artifact:
  output_dir: /srv/backupkit/output
  path: /srv/backupkit/output/mysql-basic__mysql-main__20260330T120000Z.sql.gz
  metadata_path: /srv/backupkit/output/mysql-basic__mysql-main__20260330T120000Z.sql.gz.metadata.json
```

## Ejemplo válido para restore-test

```yaml
project:
  name: mysql-basic

resource:
  name: mysql-main
  type: mysql
  connection:
    host: 127.0.0.1
    port: 3306
    username: root

artifact:
  output_dir: ./var/output
  path: mysql-basic__mysql-main__20260330T120000Z.sql.gz
  metadata_path: mysql-basic__mysql-main__20260330T120000Z.sql.gz.metadata.json

restore_test:
  database_prefix: bkrt
  critical_tables:
    - users
    - orders
  smoke_queries:
    - SELECT 1;
    - SELECT COUNT(*) FROM users;
  validators:
    - id: users_non_zero
      description: debe existir al menos un usuario
      sql: SELECT COUNT(*) FROM users;
      expected:
        rule: non_zero
      severity: error
    - id: orders_below_100000
      sql: SELECT COUNT(*) FROM orders;
      expected:
        rule: less_than
        value: 100000
      severity: warning

runtime:
  lock_dir: ./var/locks

prechecks:
  require_free_space_mb: 64
  require_tools:
    - mysql_query_client
    - gzip_provider
    - hash_provider

notifications:
  telegram:
    enabled: true
    notify_on:
      - WARN
      - ERROR
```

## Secciones soportadas

### `project`

- `name`: requerido.

### `resource`

- `name`: requerido;
- `type`: requerido;
- `connection.host`: requerido para `precheck`, `backup` y `restore-test` con MySQL;
- `connection.port`: requerido para `precheck`, `backup` y `restore-test` con MySQL;
- `connection.database`: requerido para `precheck` y `backup` con MySQL;
- `connection.username`: requerido para `precheck`, `backup` y `restore-test` con MySQL.
- `connection.client_family`: opcional, `mysql` (default) o `mariadb`. Selecciona explícitamente los clientes SQL sin fallback entre familias. El adapter y el engine del artefacto siguen siendo `mysql`.

### `artifact`

- `output_dir`: requerido;
- `path`: requerido para `verify-artifact` y `restore-test` cuando no se informa `metadata_path`;
- `metadata_path`: requerido para `verify-artifact` y `restore-test` cuando no se informa `path`.

Resolución de rutas:

```text
path absoluto -> se usa directamente
path relativo -> artifact.output_dir / path
```

Si solo se informa `path`, el sidecar se infiere agregando `.metadata.json`.

Si solo se informa `metadata_path`, el artefacto se resuelve desde `path` dentro del sidecar.

Campos rechazados:

```text
artifact.verify_path
artifact.verify_metadata_path
```

Su presencia produce el check bloqueante:

```text
core.config.unsupported=ERROR
```

### `restore_test`

- `database_prefix`: opcional, default `bkrt`;
- `critical_tables`: opcional, lista de tablas requeridas;
- `smoke_queries`: opcional, lista de consultas `SELECT` read-only;
- `validators`: opcional, lista de validators SQL declarativos read-only.

Cada validator requiere:

- `id` único;
- `sql` como única sentencia `SELECT` read-only;
- `expected.rule`;
- `severity`: `error` o `warning`.

Reglas soportadas:

- `equals`;
- `greater_than`;
- `less_than`;
- `zero`;
- `non_zero`.

`expected.value` es requerido para `equals`, `greater_than` y `less_than`.

### `runtime`

- `lock_dir`: opcional;
- si no existe, se crea en modo privado;
- symlinks y directorios con permisos para group/other son rechazados.

### `prechecks`

- `require_free_space_mb`: requerido;
- `warn_free_space_below_mb`: opcional;
- `connectivity_timeout_sec`: opcional;
- `require_tools`: opcional, recomendado para validar el entorno completo.

### `notifications.telegram`

- `enabled`: opcional;
- `notify_on`: opcional.

### `retention`

- `enabled`: opcional, default `false`;
- `keep_success`: opcional, default `7`;
- `keep_non_success`: opcional, default `5`;
- `minimum_age_days`: opcional, default `0`; impide borrar corridas más nuevas que esa edad;
- `delete_artifacts`: opcional, default `true`;
- `delete_reports`: opcional, default `true`;
- `require_verified_newer_backup`: opcional, default `true`; exige un backup más nuevo con size/SHA-256 válidos antes de borrar;
- `protect_last_known_valid`: opcional, default `true`;
- `dry_run`: opcional, default `true`; el borrado real requiere opt-in explícito.

El housekeeping destructivo sólo se evalúa al finalizar un `backup` exitoso con artifact publicado. `precheck`, `verify-artifact`, `restore-test` y backups fallidos no disparan borrados.

## Variables de `.env`

### Requeridas para backup y restore MySQL

- `MYSQL_PASSWORD`.

### Para verify-artifact

No requiere variables adicionales para validar un artefacto local.

### Opcionales

- `TELEGRAM_BOT_TOKEN`;
- `TELEGRAM_CHAT_ID`.

## Herramientas conocidas

- `mysql_query_client`;
- `mysql_dump_client`;
- `gzip_provider`;
- `hash_provider`.

`backup` ejecuta `mysqldump` y genera gzip/SHA-256 desde Python. `verify-artifact` valida gzip y SHA-256 desde Python. `restore-test` envía el SQL restaurado al cliente `mysql` mediante stdin.

## Fuera del contrato actual

- validators de negocio complejos;
- otros motores SQL distintos de MySQL/MariaDB;
- baseline histórico;
- cifrado;
- upload externo;
- configuración mediante nombres alternativos.


### Seguridad SQL de restore-test

`smoke_queries` y `validators[].sql` aceptan exclusivamente una sentencia `SELECT`.
Se rechazan múltiples sentencias, comentarios SQL y construcciones con efectos laterales o bloqueo como
`INTO OUTFILE`, `INTO DUMPFILE`, `FOR UPDATE`, `LOCK IN SHARE MODE`, `SLEEP()` y `BENCHMARK()`.
Las sentencias internas necesarias para crear/eliminar la base temporal siguen siendo generadas por BackupKit y no provienen de la policy.

### Clientes MariaDB

Para MariaDB, conservar `resource.type: mysql` y declarar `resource.connection.client_family: mariadb` en las policies de backup y restore. Los IDs genéricos `mysql_query_client` y `mysql_dump_client` de precheck se resuelven a `mariadb` y `mariadb-dump` respectivamente; no se utiliza el flag exclusivo de MySQL `--set-gtid-purged=OFF`. La selección de clientes no certifica compatibilidad de servidor, privilegios, consistencia ni aislamiento. Validar backup, importación y cleanup reales en un servidor descartable de la versión objetivo antes del uso operativo.

### Traslado de artefactos SQL (opt-in)

Para `verify-artifact` y `restore-test` del adapter `mysql`, un traslado conserva los bytes originales del dump y del sidecar. Por defecto siguen exigiéndose las rutas originales. Para una copia privada a otro host, indicar ambos paths locales y:

```yaml
artifact:
  output_dir: /private/lab
  path: backup.sql.gz
  metadata_path: backup.sql.gz.metadata.json
  relocation:
    source_path: /private/source/backup.sql.gz
    source_metadata_path: /private/source/backup.sql.gz.metadata.json
    metadata_sha256: "<SHA256 original del sidecar, obtenido por canal confiable>"
```

El verificador comprueba SHA256 del sidecar, rutas originales declaradas, SHA256/tamaño/gzip del dump e identidad project/resource/engine. El sidecar no se reescribe. `artifacts[]` mantiene los metadatos originales; el check `artifact.relocation` registra los paths locales y de origen y hash del sidecar. El consumidor debe exigir todos los checks OK y vincular ambos hashes al reporte original de backup, no confiar en una policy o sidecar de origen desconocido. No se permite inferir el path local a partir del sidecar remoto. Usar almacenamiento privado sin escritores concurrentes.
