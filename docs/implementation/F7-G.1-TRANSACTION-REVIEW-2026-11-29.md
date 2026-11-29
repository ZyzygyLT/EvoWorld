# F7-G.1 — Revisión transaccional independiente (2026-11-29)

## CI

El run 46212921763 asociado al commit 9edde24c29b2c5583cec8e8e34e9c46451a4c9ec terminó **cancelled** durante la suite funcional. PostgreSQL y DEC19 quedaron skipped. No es evidencia de aprobación ni de fallo de tests. Este documento genera una nueva ejecución sobre el HEAD actualizado.

## Revisión estática del servicio

Inspección de `src/worldsim/server/global_clock.py`:

- Las mutaciones principales abren sesión propia, serializan SQLite con `BEGIN IMMEDIATE`, bloquean la fila singleton en PostgreSQL con `SELECT FOR UPDATE`, y hacen rollback ante excepción.
- Emisión inserta ticks y mueve cursor dentro de una sola transacción; el lote está limitado y valida owner/token/expiración antes de confirmar.
- Renovación valida lease vigente y vuelve a comprobar expiración/hora antes de commit.
- Cambio de cadencia bloquea la misma fila, verifica administrador y backlog, preserva la frontera ya programada y persiste historial junto con el cambio.
- No se observó un lock en memoria utilizado como autoridad.

## Observación a resolver antes de aceptación

`release_lease` verifica owner y fencing token, pero no exige que el lease siga vigente según la hora de DB. Un dueño cuyo lease ya expiró, y cuyo token todavía no fue reemplazado, puede limpiar ese lease expirado. Esto no permite emitir ticks ni renovar el lease; aun así, conviene decidir y probar explícitamente la semántica de liberación expirada para evitar ambigüedad de contrato. La revisión recomienda que release sea idempotente para el par owner/token vigente incluso expirado, o que rechace lease expirado; la elección debe quedar documentada y testeada.

## Límites de la revisión

La inspección estática no sustituye pruebas de caída entre escrituras/commit, procesos independientes ni ensayo multi-host. Tampoco valida el futuro T2 con fencing global; eso pertenece a G.2. G.1 permanece pendiente. DEC19 permanece intacta y su máximo de 10 ms no está demostrado.
