# F7-G.1 — Informe de implementación inicial

**Fecha:** 2026-11-28  
**Rama:** `work/solo-world-reliability-2026-11-28`  
**Estado:** implementación inicial publicada; revisión y aceptación pendientes.  
**Diseño:** `F7-G.1-TECHNICAL-DESIGN.md`

## 1. Cambios publicados

### 1.1 Esquema durable
En `src/worldsim/server/db.py`:
- `SimulationClock`: singleton con época, intervalo vigente, frontera siguiente, intervalo que originó esa frontera, secuencia global, lease y fencing token.
- `SimulationClockTick`: registro de fronteras emitidas con secuencia contigua y timestamp programado único.
- `SimulationClockChange`: historial administrativo con actor, intervalo anterior/nuevo y frontera efectiva.
- `ensure_schema()` crea las tablas e inicializa el singleton una sola vez. Las ejecuciones posteriores no reinician la época, cadencia, secuencia ni fencing.
- La cadencia inicial persistida es 60 segundos y la primera frontera se fija a +60 segundos de la inicialización.

### 1.2 Servicio
En `src/worldsim/server/global_clock.py`:
- Hora UTC obtenida desde la base de datos, no desde el reloj local de cada proceso.
- Adquisición, renovación y liberación de lease con token de fencing monotónico.
- Exclusión SQLite mediante `BEGIN IMMEDIATE` y PostgreSQL mediante `SELECT ... FOR UPDATE`.
- Emisión transaccional de lotes acotados de ticks vencidos, sin saltar secuencias ni mover las fronteras originales.
- Cambio de cadencia solo después de materializar las fronteras vencidas; conserva la próxima frontera programada y aplica el nuevo intervalo después de ella.
- Verificación de `is_admin` en base de datos para cambios de cadencia; historial insertado en la misma transacción.

### 1.3 Pruebas añadidas
En `tests/test_global_clock.py`:
- Inicialización singleton e idempotencia de migración.
- Exclusión de lease, expiración, renovación y fencing monotónico.
- Emisión contigua y por lotes de ticks vencidos.
- Cambio de cadencia conservando la próxima frontera.
- Rechazo de cambios con fronteras vencidas sin materializar.
- Autorización administrativa y validación estricta de entradas.
- Rechazo de tokens de fencing inválidos/obsoletos.

## 2. Límites que siguen abiertos

Esta entrega no activa todavía la evolución autónoma de los mundos:
- El servicio de reloj aún no se integra en el startup/shutdown de `RecoveryCoordinator`.
- No existe todavía un scheduler que adquiera el lease automáticamente y ejecute `issue_due_ticks()`.
- No existe aún cursor/frontera de incorporación por mundo (G.2).
- El identificador global y fencing del coordinador todavía no forman parte de T1/T2; G.2 debe integrarlos sin sustituir `recovery_generation` de F7-C.
- No se ejecutó todavía la matriz de pruebas PostgreSQL ni la concurrencia multi-proceso real.
- No se creó aún endpoint/UI administrativa; el servicio valida el administrador y deja preparado el contrato para la ruta posterior.

Por tanto, el código actual crea y conserva el reloj durable, pero **no cambia todavía el comportamiento visible del juego ni inicia ticks globales**.

## 3. Verificación

- CI de la rama: ejecución `46204456881` sobre HEAD `53a26b0b40c29b8bb3699c451a609a64e7cbb816`.
- Estado observado al redactar: suite funcional en ejecución; resultado aún no confirmado.
- No se afirma ejecución de pruebas locales ni PostgreSQL desde esta sesión.
- La aceptación de G.1 requiere cerrar los límites de la sección 2 y todos los criterios de `F7-G.1-TECHNICAL-DESIGN.md`.

## 4. Próximo bloque

1. Obtener y corregir el resultado de CI SQLite.
2. Añadir cobertura PostgreSQL y prueba de adquisición concurrente de lease.
3. Revisar migración/idempotencia y casos de rollback.
4. Integrar el fencing global en el contrato T1/T2 solo cuando el modelo de operación global de G.2 esté definido.
5. Mantener scheduler y activación autónoma fuera hasta completar la frontera de incorporación por mundo.



## 5. Actualización de verificación — 2026-11-29

La implementación y los tests posteriores ampliaron la cobertura descrita arriba. En HEAD `48e9952318b4ac4908867bc61e28090c82217f40`, GitHub Actions run [46209755492](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46209755492) terminó con job `success`:
- Suite funcional: **938 passed, 15 skipped, 1 deselected, 1 warning** (148.38 s).
- Integración PostgreSQL 16: **1 passed** (0.60 s).

Cobertura nueva confirmada: lease revalidado justo antes de COMMIT con rollback al expirar; rollback atómico al fallar COMMIT; backlog de 501 ticks en dos lotes sin saltos; y emisores concurrentes PostgreSQL sin duplicar fronteras.

DEC19 se ejecutó por separado y falló su aserción de máximo: mediana **2.897 ms**, P95 **2.973 ms**, máximo **10.615 ms**, coincidente con GC Gen2 de **8.038 ms**. El workflow conserva el diagnóstico como no bloqueante. No se debilitó el test ni se modificó el contrato.

**G.1 continúa parcialmente implementada y probada; no aceptada.** Pendiente: migración sobre bases preexistentes con datos en ambos dialectos; retroceso/salto de reloj; reinicio con backlog y fase; revisión independiente de transacciones/leases; ensayo multi-proceso/multi-host; y, en G.2, fencing global verificado dentro de T2 mientras el motor calcula. Scheduler y G.2 permanecen bloqueados hasta el cierre explícito de G.1.



### Precisión de cobertura de migración y reloj

La inspección directa de la suite confirma que ya existen y pasan:
- `test_legacy_sqlite_world_rows_survive_clock_and_additive_migration` (SQLite): fila legacy de usuario/mundo preservada durante migración aditiva.
- `test_postgresql_legacy_world_rows_survive_additive_migration` (PostgreSQL 16): fila legacy preservada y singleton inicializado.
- `test_backward_then_forward_database_clock_preserves_and_drains_boundaries` (SQLite): simula retroceso y salto de hora DB; no rebobina la fase y drena las fronteras vencidas.

No se debe describir migración legacy en ambos dialectos ni el comportamiento básico de salto/retroceso como pruebas ausentes. Aún falta cubrir reinicio del proceso con backlog y fase, ampliar variantes de migración representativas de producción, repetir la matriz de saltos de reloj en PostgreSQL y realizar revisión independiente/multi-host. La integración de fencing global en T2 sigue siendo G.2.
