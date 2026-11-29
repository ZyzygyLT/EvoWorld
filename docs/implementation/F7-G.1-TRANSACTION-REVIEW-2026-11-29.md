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

## Inmutabilidad del historial

El diseño exige ticks inmutables e historial de cambios append-only. Se implementaron triggers en `ensure_schema()` para ambos dialectos:

- SQLite: triggers `BEFORE UPDATE` y `BEFORE DELETE` con `RAISE(ABORT, ...)`.
- PostgreSQL: función trigger común y triggers `BEFORE UPDATE OR DELETE` en ambas tablas.
- Las pruebas SQLite y PostgreSQL intentan actualizar y eliminar filas de ambos historiales y esperan rechazo.
- Los fixtures PostgreSQL usan `TRUNCATE` para aislar los tests; la limpieza requiere privilegios de mantenimiento y no forma parte del servicio.

Esta protección evita mutaciones SQL ordinarias. Un superusuario con permisos suficientes aún puede deshabilitar/eliminar triggers o ejecutar DDL; esas intervenciones son break-glass y deben auditarse. La nueva ejecución CI debe validar los triggers y las pruebas de caída abrupta antes de contar ambas coberturas como aprobadas.

## Límites de la revisión

Esta es una revisión estática del código actual, no una auditoría externa independiente de aislamiento/driver. Tampoco sustituye pruebas de caída antes/durante commit, reinicio integral del coordinador, ni ensayo multi-host. No valida el futuro T2 con fencing global; eso pertenece a G.2. G.1 permanece pendiente. DEC19 permanece intacta y su máximo de 10 ms no está demostrado.


## Validación de fallo diferido durante COMMIT — HEAD `4b0e01252dd51c3e9fddc46a769afd8f9f43ca0e`

La prueba `test_postgresql_deferred_constraint_failure_at_commit_rolls_back_tick_batch` fue corregida para usar un UUID como lease owner dentro del límite contractual de longitud. No se modificó el servicio ni se relajó su validación.

En GitHub Actions runs [46280101144](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280101144) y [46280096047](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280096047), PostgreSQL 16 terminó con **12 passed**. Los logs del servidor confirman que `injected deferred commit failure` fue lanzado por el constraint trigger diferido al ejecutar `COMMIT`, no durante el INSERT. El test verificó después que `last_issued_sequence == 0`, `next_tick_at_us` conservó su valor anterior y `simulation_clock_ticks` permaneció vacío.

Esto aporta evidencia conductual de rollback ante un error real diferido de PostgreSQL al confirmar la transacción. No sustituye pruebas de desconexión de red/servidor durante COMMIT, incertidumbre del resultado vista por el cliente ni ensayo multi-host. G.1 permanece pendiente de cerrar el resto de brechas.


## Validación CI adicional — HEAD `e56098f25d2cff502c825b5ec8221e13e4b8392d`

Los runs [46280726025](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280726025) (push) y [46280730746](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280730746) (PR) terminaron **success**. La suite funcional reportó **947 passed, 27 skipped, 1 deselected**; PostgreSQL 16 reportó **13 passed**.

La nueva prueba `test_postgresql_process_crash_after_flush_before_commit_rolls_back` se ejecutó y pasó: un worker OS muere tras flush y antes de COMMIT; PostgreSQL revierte el INSERT y el cursor, y un nuevo owner obtiene fencing incrementado y emite sequence 1. Combinada con la prueba de fallo diferido de COMMIT y la caída post-COMMIT, cubre las tres ventanas transaccionales ensayadas. No cubre pérdida de ACK durante COMMIT, caída de host ni multi-host.

DEC19 continuó como diagnóstico no bloqueante: mediana 3.426 ms, P95 3.497 ms y máximo 11.108 ms por outlier GC Gen2. El máximo de 10 ms no se declara satisfecho y DEC19 permanece intacta. La cobertura adicional no cierra las brechas operativas ni formaliza aceptación de G.1.


## Pérdida simulada de ACK después de COMMIT — HEAD `7dbcd1f40b1820622fc4e9caf646b3826e979f3d`

El run [46282259927](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46282259927) terminó success; PostgreSQL 16 reportó **14 passed** y la suite funcional **947 passed, 28 skipped, 1 deselected**.

La prueba `test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick` usa el evento SQLAlchemy `after_commit` para lanzar una excepción después de que la transacción se confirmó. El cliente observa un error, pero una lectura independiente confirma que tick y cursor son durables; al reintentar, el servicio no emite otra secuencia. Es una simulación determinista de pérdida de confirmación post-COMMIT, no una partición de red real durante el protocolo COMMIT/ACK.

El caso descubrió que el manejo genérico de excepciones llamaba `rollback()` incluso cuando SQLAlchemy ya había cerrado la transacción tras COMMIT; ese error secundario podía enmascarar el resultado original. Se añadió `_rollback_after_error` como cleanup best-effort y se sustituyeron los cinco handlers transaccionales para preservar la excepción original. CI verde confirma la regresión cubierta por la prueba; una revisión independiente de driver/aislamiento y una prueba con desconexión real siguen pendientes.
