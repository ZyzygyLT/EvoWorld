# F7-G-R0 — Reloj durable y continuidad temporal de mundos

**Estado:** contrato técnico propuesto para implementación en la rama `feature/f7-g-durable-world-clock`  
**Base funcional:** F7-C (T1/T2 + fencing), DEC01 (recovery), DEC06 (runner), DEC09 (un único camino ordinario de ticks), DEC14 (pausa/reanudación), DEC19 (snapshot), F7-E.2 (eliminación lógica).  
**Objetivo de producto:** un mundo activo continúa evolucionando aunque su propietario cierre el navegador o el servidor se reinicie. La reconexión no debe ser necesaria para que el reloj del mundo avance.

## 1. Decisión de producto

1. El tiempo de simulación es tiempo real durable, no tiempo de conexión WebSocket.
2. La unidad de simulación es un mes.
3. En velocidad 1, un mes vence cada `PUSH_INTERVAL` actual (500.000 microsegundos). La velocidad seleccionada `s` (1..120) equivale a `s` meses por cada intervalo de 500 ms; por tanto, el intervalo durable por mes es `floor(500000 / s)` microsegundos.
4. La velocidad es propiedad del mundo y debe sobrevivir desconexiones y reinicios.
5. Un mundo pausado no acumula deuda temporal. Pausar y reanudar reanclan el reloj al instante de la transición confirmada.
6. Los mundos históricos que no tengan reloj durable se inicializan en el instante de migración, sin simular retroactivamente tiempo anterior a la adopción de este contrato.
7. Un mundo eliminado lógicamente nunca se recupera ni se agenda.

## 2. Estado durable

Añadir a `WorldRow`:
- `last_tick_at_us BIGINT NOT NULL`: instante UTC (Unix epoch en microsegundos) correspondiente al último mes confirmado por T2; en creación es el instante de creación.
- `tick_interval_us INTEGER NOT NULL`: duración entre meses simulados, en microsegundos; rango válido 4.166..500.000 según velocidad 120..1.

La migración es aditiva y transaccional, idempotente y compatible con SQLite/PostgreSQL. Las filas preexistentes reciben `last_tick_at_us = migration_now_us` y `tick_interval_us = 500000`; no se infiere tiempo pasado desde `created_at` ni desde `last_checkpoint_at`, porque los formatos históricos no constituyen un reloj canónico. Las filas nuevas fijan ambos valores explícitamente.

## 3. Invariante de confirmación (F7-C)

Un mes solo se considera simulado cuando T2 confirma, en UNA transacción:
- checkpoint resultante;
- delta de eventos;
- transición `executing → confirmed`;
- actualización `WorldRow.last_tick_at_us += WorldRow.tick_interval_us`;
- actualización de `WorldRow.months_simulated` al mes confirmado.

El timestamp no se adelanta en T1, antes de ejecutar el motor, ni por el mero hecho de que el proceso haya empezado un tick. Si T2 falla, reloj, checkpoint, eventos y operación quedan sin confirmar. Si el proceso cae después de T2, el timestamp durable ya representa ese mes y no se repite. Si cae entre T1 y T2, la recuperación F7-C reejecuta exactamente el mes desde el checkpoint inicial de la operación y T2 avanza el reloj una sola vez.

## 4. Cálculo de deuda temporal

Para un mundo `running`:
`due = max(0, floor((now_us - last_tick_at_us) / tick_interval_us))`.

Procesar cada mes vencido con el camino durable existente (`_tick_durable` / T1 / T2); nunca llamar `SimEngine.tick()` desde WebSocket, HTTP, un scheduler paralelo ni una segunda ruta. El orden RNG y los efectos del motor se conservan ejecutando cada mes en orden. No se sintetizan saltos de estado ni se omiten meses.

La recuperación debe procesar deuda temporal sin emitir una difusión por cada mes histórico. Los clientes reciben el estado consolidado al conectar y, durante catch-up, como máximo una actualización por lote completado. El historial de eventos sigue persistiendo por operación según F7-C.

## 5. Ejecución acotada y aislamiento

- El catch-up se divide en lotes acotados y cede el event loop entre lotes; el tamaño se fija con pruebas de latencia y throughput, no con una constante arbitraria.
- Un lote nunca cambia el orden de meses ni el protocolo T1/T2.
- Un fallo durable pausa el runner y deja la operación recuperable según F7-C; no se avanza a un segundo mes sobre una operación pendiente.
- No se fija un máximo de meses a descartar: el tiempo real vencido no se pierde. Si la deuda supera la capacidad de recuperación, el sistema debe exponer progreso/atraso y continuar drenándola de forma controlada.
- No se realiza catch-up en mundos `paused`, `legacy`, no recuperables o eliminados.
- El startup no debe bloquear la disponibilidad HTTP durante una recuperación larga de todos los mundos; la activación del runner y el drenaje de deuda deben tener un estado operativo observable y no permitir ticks duplicados.
- Cada mundo tiene un único runner/tick executor dentro del proceso (contratos existentes). La coordinación multi-proceso no se declara soportada por este contrato.

## 6. Pausa, reanudación y cambio de velocidad

Pausa y reanudación conservan DEC14: escritura durable en worker thread, lock/generación por mundo, reconciliación y aplicación al runner. La escritura debe actualizar el reloj en la misma transacción que `status`:
- al pausar: `status='paused'`, anclar `last_tick_at_us=now_us`;
- al reanudar: `status='running'`, anclar `last_tick_at_us=now_us`.

Cambiar velocidad valida 1..120, convierte a intervalo entero y actualiza `tick_interval_us` junto con `last_tick_at_us=now_us` en una escritura atómica. El cambio solo lo puede ordenar el propietario autenticado del mundo. La deuda anterior se procesa con el intervalo anterior antes de aplicar el cambio, o se define una transición equivalente que no borre tiempo ya vencido; nunca se reinterpreta deuda histórica con una velocidad nueva.

## 7. Observabilidad

Exponer datos operativos acotados para el propietario:
- `last_tick_at_us`;
- `tick_interval_us` o velocidad equivalente;
- meses pendientes calculados;
- estado `catching_up` y último error durable, si existe.

No exponer estado completo a terceros ni añadir el reloj a la allowlist pública sin una decisión de privacidad. No usar el timestamp como prueba de identidad.

## 8. Límites explícitos

- No modificar el formato de checkpoint ni RNG; DEC13/DEC19 permanecen intactos.
- No modificar el significado de T1/T2, idempotencia, fencing ni determinism verification de F7-C.
- No introducir una segunda ruta de ticks ni fast-forward desde WS (DEC09).
- No simular tiempo durante pausas.
- No eliminar datos ni alterar retención de highlights (F7-E.1/E.2).
- El límite de 2–3 mundos por propietario es una expectativa de producto, no una restricción técnica implementada aquí. Debe diseñarse y validarse aparte, con límites de recursos/colas medidos.
- El throughput real de catch-up debe medirse con mundos representativos y más de un mundo simultáneo antes de afirmar que una duración de caída concreta se recupera en tiempo aceptable.

## 9. Secuencia de implementación

1. Migración aditiva + modelo + pruebas de compatibilidad/idempotencia.
2. Reloj atómico en T2 + pruebas de crash windows/replay/fencing.
3. Anclaje en creación, pause/resume y cambio de velocidad autenticado.
4. Catch-up de runner en lotes, sin broadcasts intermedios, con deuda persistente.
5. Pruebas de integración de desconexión, reinicio, pausa, cambio de velocidad, múltiples mundos y eliminación lógica.
6. CI completa, benchmark de throughput y latencia, revisión de contratos y documentación.

**Criterio de aceptación:** después de una caída controlada de duración conocida, al recuperar un mundo running, el motor termina en el mismo mes y estado determinista que una ejecución continua equivalente; un mundo paused no avanza; no hay doble tick ni pérdida de tiempo tras crash antes/después de T2; la suite completa pasa y el catch-up no degrada de forma inaceptable el event loop.
