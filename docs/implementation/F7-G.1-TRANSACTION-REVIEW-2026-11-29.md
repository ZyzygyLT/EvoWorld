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

## Semántica de liberación de leases

Se fija el contrato: `release_lease(owner, fencing_token)` puede limpiar una lease expirada si la fila todavía conserva exactamente ese owner/token. La expiración impide renovar o emitir ticks, pero no convierte la fila en propiedad de otro proceso por sí sola; por eso permitir la limpieza es una operación idempotente y segura. Cuando otro coordinador adquiere la lease, el fencing token aumenta y cualquier liberación tardía del par anterior devuelve `False` sin modificar al sucesor.

La semántica queda cubierta por pruebas SQLite y PostgreSQL: liberación del par coincidente después de expirar, takeover con token incrementado y rechazo de liberación obsoleta tras el takeover.

## Límites de la revisión

La inspección estática no sustituye pruebas de caída entre escrituras/commit, procesos independientes ni ensayo multi-host. Tampoco valida el futuro T2 con fencing global; eso pertenece a G.2. G.1 permanece pendiente. DEC19 permanece intacta y su máximo de 10 ms no está demostrado.
