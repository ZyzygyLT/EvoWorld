# F7-G.1 — Revisión transaccional independiente (2026-11-29)

## CI

El run 46275916569 sobre `e90ae522b852c37fc6a3240cbcab8a3f30383618` terminó **success**: 946 pruebas funcionales pasaron, y el archivo PostgreSQL original reportó 9 passed. Sin embargo, la revisión del workflow detectó que el nuevo archivo `test_global_clock_process_restart_postgres.py` no estaba incluido en ese comando; por tanto, esa ejecución no valida aún la caída abrupta. El workflow se corrigió en `80d699568b09669a55a2affa7a5a77555fa36574` para ejecutar ambos archivos. La ejecución PostgreSQL de ese commit queda pendiente de confirmación.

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

## Hallazgo adicional: inmutabilidad no impuesta por la base

El diseño declara `simulation_clock_ticks` inmutable y `simulation_clock_changes` append-only. La implementación inspeccionada solo inserta desde `GlobalClockService`, pero el esquema no instala triggers ni otra restricción que impida `UPDATE` o `DELETE` directos sobre esas tablas. Por tanto, la inmutabilidad es actualmente una convención del servicio, no una garantía de la base de datos. Debe decidirse si el contrato exige protección frente a escrituras SQL fuera del servicio; si la exige, hacen falta controles compatibles con SQLite y PostgreSQL y pruebas de migración/limpieza de fixtures.

## Límites de la revisión

Esta es una revisión estática del código actual, no una auditoría externa independiente de aislamiento/driver. Tampoco sustituye pruebas de caída antes/durante commit, reinicio integral del coordinador, ni ensayo multi-host. No valida el futuro T2 con fencing global; eso pertenece a G.2. G.1 permanece pendiente. DEC19 permanece intacta y su máximo de 10 ms no está demostrado.
