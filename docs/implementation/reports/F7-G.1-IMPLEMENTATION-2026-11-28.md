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
