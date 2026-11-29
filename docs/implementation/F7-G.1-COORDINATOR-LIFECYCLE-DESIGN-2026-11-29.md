# F7-G.1 — Evaluación del ciclo de vida del coordinador global

**Estado:** dictamen técnico para cerrar la brecha de startup/supervisión; no es aceptación de G.1 ni autorización de despliegue.  
**Fecha:** 2026-11-29  
**HEAD inspeccionado:** `cc6263b0095c37b38b1f83dc11809d5ac4a06b7b`

## 1. Hallazgo confirmado

Hay dos responsabilidades distintas que no deben confundirse:

- `RecoveryCoordinator` (`recovery_coordinator.py`) recupera mundos, registra runners y activa sus tareas durante el startup de la API.
- `GlobalClockService` (`global_clock.py`) ofrece operaciones transaccionales síncronas sobre el reloj global: adquirir/renovar/liberar lease, emitir ticks y cambiar cadencia.

El `lifespan` de `app.py` ejecuta `db.ensure_schema()` y `run_startup(...)`, y al apagar drena/cierra el coordinador de recuperación. No instancia ni supervisa un coordinador del reloj global.

La prueba `test_postgresql_real_process_crash_and_restart_preserve_committed_backlog` sí utiliza un proceso OS separado que muere con `os._exit(0)` después de confirmar un tick. El proceso de pruebas crea después un nuevo `GlobalClockService`, toma la lease expirada y emite la frontera siguiente. Es evidencia válida de persistencia y takeover entre procesos; no es un reinicio completo de un daemon coordinador ni prueba su loop de renovación, política de errores, señales de apagado o supervisión externa.

## 2. Decisión arquitectónica

El coordinador del reloj global debe ser un **proceso de servicio independiente** de los workers HTTP y del `RecoveryCoordinator`.

No debe integrarse en el `lifespan` de FastAPI en G.1 por estas razones:

1. Cada worker Uvicorn ejecuta su propio lifespan; iniciar allí el bucle convertiría cada worker HTTP en candidato coordinador y acoplaría disponibilidad de API con liderazgo.
2. Reiniciar/desplegar la API no debe ser el mecanismo implícito para reiniciar el reloj global.
3. El proceso dedicado permite que la supervisión del sistema operativo/plataforma reinicie el daemon sin reiniciar la API.
4. Evita que el startup de recuperación de mundos y el liderazgo global compartan una sola máquina de estados o un único rollback.

La elección de un proceso separado no cambia la autoridad: PostgreSQL y la fila singleton siguen siendo la única autoridad de lease y fencing. El estado local del daemon solo sirve para administrar su ciclo de vida.

## 3. Responsabilidades permitidas en G.1

El daemon G.1 puede:

- Construir un identificador de propietario único por instancia de proceso.
- Adquirir la lease durable.
- Renovarla antes de su vencimiento, validando owner y fencing token.
- Materializar ticks globales vencidos mediante `issue_due_ticks()`, respetando lotes acotados.
- Reintentar errores transitorios sin asumir que una excepción de COMMIT significa rollback.
- Ante un resultado ambiguo, reconectar y consultar el snapshot/registro durable antes de volver a emitir.
- Liberar únicamente la pareja exacta owner/token durante un apagado graceful.
- Exponer logs estructurados y estado operativo local.

No puede en G.1:

- Ejecutar ticks de mundos, reconstruir motores ni llamar a `WorldRunner`.
- Mover cursores por mundo o integrar fencing global dentro de T2.
- Descartar, fusionar o reordenar ticks atrasados.
- Emitir broadcasts históricos por WebSocket.
- Convertir un fallo de DB o una pérdida de lease en liderazgo local optimista.

El procesamiento de ticks por mundo sigue perteneciendo a G.2 y etapas posteriores. El daemon no debe modificar `RecoveryCoordinator`, `RunnerRegistry` ni el ciclo de vida de runners.

## 4. Contrato de ciclo de vida que debe implementarse y probarse

Máquina local mínima recomendada:

- `NEW`: objeto construido, sin recursos ni tareas.
- `STARTING`: validación de dependencias y primer intento de adquisición.
- `FOLLOWER`: otro propietario conserva una lease viva; espera con jitter acotado y vuelve a intentar.
- `LEADER`: posee lease vigente y token actual; puede renovar y emitir ticks.
- `STOPPING`: no inicia nuevas emisiones; espera cualquier operación DB en curso y trata de liberar la lease exacta.
- `STOPPED`: cierre completo y verificado.
- `FAILED`: error fatal o cleanup incompleto; no se presenta como apagado limpio.

Invariantes:

1. Nunca emitir sin lease vigente y fencing token conocido.
2. Renovar con margen suficiente antes del vencimiento; el intervalo de renovación debe ser estrictamente menor que la duración de lease y configurable con validación.
3. Si la renovación falla o no puede confirmarse, dejar de emitir inmediatamente y volver a modo follower/reacquisición; nunca continuar con el token anterior por conveniencia.
4. Cada llamada síncrona a SQLAlchemy debe ejecutarse fuera del event loop si el daemon es async. El trabajo enviado a un thread debe retener una referencia fuerte y no considerarse cancelado solo porque se canceló quien lo esperaba.
5. Apagado: dejar de programar nuevas operaciones, esperar el trabajo DB activo con límite y evidencia, liberar solo owner/token actual, cerrar recursos propios y terminar. Si la operación DB no termina, informar cierre incompleto y dejar que la lease expire; no afirmar liberación.
6. Una excepción durante/después de COMMIT produce resultado potencialmente ambiguo. La recuperación consulta el estado durable antes de reintentar.
7. El identificador owner es nuevo por proceso. Un reinicio no reutiliza la identidad anterior ni intenta revivir su lease vencida.
8. No hay locks en memoria que pretendan coordinar hosts; la exclusión es transaccional en DB.
9. El daemon puede estar sano como proceso y ser follower; health/liveness y liderazgo son estados diferentes.
10. El supervisor externo (systemd, Kubernetes u otro) es responsable de reiniciar un proceso que termine inesperadamente. El daemon no debe auto-fabricar un supervisor interno.

## 5. Configuración y operación

La implementación deberá centralizar y validar, sin valores mágicos dispersos:

- Duración de lease.
- Frecuencia de renovación.
- Frecuencia de polling/reintento cuando follower.
- Tamaño máximo de lote.
- Backoff con jitter y límites.
- Tiempo máximo de apagado.
- Identificador de instancia (generado por proceso, no secreto).

Los valores deben respetar matemáticamente: renovación + margen de scheduling + peor latencia esperada de DB < duración de lease. Si esa condición no puede garantizarse, el proceso debe perder liderazgo y reacquirir; no extender autoridad local.

El proceso dedicado requiere una estrategia explícita para configuración y credenciales PostgreSQL. Las migraciones de esquema deben ejecutarse como tarea de despliegue controlada; el daemon no debe competir con otros procesos por migraciones simultáneas al arrancar.

Métricas mínimas antes de aceptación operacional:

- Estado local y rol (leader/follower).
- Owner y fencing token actual (sin secretos).
- Tiempo restante estimado de lease, junto con la hora DB autoritativa.
- Último éxito y error de adquisición/renovación.
- Secuencia durable emitida y frontera programada pendiente.
- Antigüedad y cantidad del backlog.
- Cantidad de ticks emitidos por lote y duración de transacción.
- Reintentos, errores ambiguos de COMMIT y pérdidas de lease.
- Duración de apagado y resultado de liberación.

Las alertas deben cubrir lease no renovada, pérdida repetida de liderazgo, backlog creciente, regresión de reloj, DB inaccesible y apagado incompleto. La disponibilidad del proceso no debe confundirse con progreso de mundos.

## 6. Pruebas de aceptación específicas

Antes de afirmar reinicio integral del coordinador, añadir pruebas que ejerciten el daemon real y no solo `GlobalClockService`:

1. Arranque desde `NEW` con DB disponible y transición a `LEADER`.
2. Arranque concurrente de dos procesos: exactamente uno lidera; el otro permanece follower sin emitir.
3. Renovación periódica mantiene la lease y el mismo fencing token.
4. DB lenta/indisponible durante renovación: el proceso deja de emitir antes de que su lease pueda considerarse vigente.
5. Vencimiento y takeover: proceso nuevo obtiene token superior; el proceso antiguo no puede renovar ni emitir.
6. Error durante COMMIT con resultado ambiguo: consulta durable y retry sin duplicación.
7. Apagado graceful libera solo su owner/token y termina todas las tareas.
8. Cancelación durante una operación DB: trabajo retenido/esperado; nunca se declara STOPPED prematuramente.
9. Reinicio OS completo: proceso A adquiere, emite y termina abruptamente; proceso B arranca desde cero, recupera lease tras vencimiento y conserva continuidad de secuencia.
10. Fallo de startup y cleanup: estado FAILED/CLOSE_INCOMPLETE visible; el supervisor externo puede reiniciar.
11. El daemon no importa ni toca runners, RecoveryCoordinator o T2.
12. Prueba de configuración inválida y límites temporales.

La prueba de dos procesos debe usar PostgreSQL real en CI. Los escenarios de pérdida TCP, partición y failover de PostgreSQL requieren un entorno de integración separado y seguirán siendo brecha hasta ejecutarse.

## 7. Orden de trabajo

1. Implementar el daemon como módulo independiente y una entrada de proceso dedicada, sin integrarlo todavía al lifespan HTTP.
2. Añadir pruebas unitarias deterministas de estados, renovación, errores, cancelación y shutdown.
3. Añadir pruebas PostgreSQL multiproceso de liderazgo, takeover y reinicio real del daemon.
4. Añadir logs/métricas y documentación de supervisión externa.
5. Revisión independiente de aislamiento, driver y semántica de transacciones.
6. Ensayos backup/restore y red/failover en entorno adecuado.
7. Solo tras cerrar los criterios G.1 y su aceptación explícita, iniciar G.2.

## 8. Estado

Este dictamen resuelve el diseño de la brecha de ciclo de vida, no su implementación. No cambia el código, no activa el daemon, no inicia el scheduler, no altera DEC19 y no autoriza G.2. G.1 continúa pendiente de implementación, pruebas operativas y aceptación formal.
