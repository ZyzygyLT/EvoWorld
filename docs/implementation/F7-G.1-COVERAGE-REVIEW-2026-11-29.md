# F7-G.1 — Revisión de cobertura y brechas (2026-11-29)

## CI más reciente confirmado

HEAD de prueba: `e90ae522b852c37fc6a3240cbcab8a3f30383618`.

GitHub Actions [run 46275916569](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46275916569), job `141387050534`: **success**.

- Suite funcional: **946 passed, 24 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL 16: **9 passed** desde `tests/test_global_clock_postgres.py`.
- DEC19: diagnóstico no bloqueante; la aserción del máximo falló. Mediana **1.939 ms**, P95 **2.044 ms**, máximo **14.762 ms**. La muestra máxima coincidió con GC Gen2 de **13.049 ms**. El límite de máximo de 10 ms no está demostrado.

**Corrección de cobertura:** el workflow anterior no ejecutaba `tests/test_global_clock_process_restart_postgres.py`; la suite funcional lo omitía porque no tenía `WORLDSIM_TEST_POSTGRES_URL`. Se corrigió el comando PostgreSQL en commit `80d699568b09669a55a2affa7a5a77555fa36574` para ejecutar explícitamente ambos archivos. Hasta que ese commit tenga un run PostgreSQL exitoso, la prueba de caída abrupta no se cuenta como validada por CI.

## Caída abrupta de worker y recuperación durable

`test_postgresql_real_process_crash_and_restart_preserve_committed_backlog` ejecuta un worker mediante `spawn`. El worker adquiere la lease, confirma la primera frontera y termina mediante `os._exit(0)`, sin `finally`, `engine.dispose()` ni apagado graceful. El proceso de pruebas confirma que el tick 1 persiste, simula la expiración de la lease tras downtime, crea un servicio nuevo y emite el tick 2 con fencing token 2. El handoff del resultado usa un `Pipe` síncrono para evitar pérdida de datos por el feeder thread de `multiprocessing.Queue`.

El diseño de la prueba cubre caída abrupta después de un commit y recuperación de estado durable desde un proceso superviviente; sin embargo, aún no se cuenta como evidencia CI porque el workflow previo no ejecutaba ese archivo. No prueba reinicio integral del coordinador como proceso nuevo, caída antes/durante COMMIT, caída de host ni recuperación multi-host.

## Cobertura de coordinación multiproceso añadida

`test_postgresql_independent_processes_contend_for_one_durable_lease` usa cuatro procesos `spawn`, cada uno con engine, sesiones y servicio propios. Compiten mediante barrera por una lease en PostgreSQL.

Aprobó en el run anterior: los cuatro procesos terminan sin error y exactamente uno obtiene lease/token; el singleton conserva el owner ganador y fencing token 1. Esto cubre contención de adquisición entre procesos OS independientes en un servidor PostgreSQL. No equivale a multi-host, partición de red ni recuperación de operaciones en curso.

## Cobertura ya existente inspeccionada

- backlog de 501 fronteras dividido en lotes 500 + 1, secuencias y timestamps contiguos;
- rollback completo de emisión ante fallo inyectado de COMMIT;
- rollback del cambio de cadencia y su historial ante fallo de COMMIT;
- concurrencia de emisores PostgreSQL sobre fronteras vencidas sin duplicados;
- lease expirada durante emisión, con rollback;
- migraciones focalizadas SQLite/PostgreSQL con usuario y mundo legacy;
- salto/retroceso simulado de hora DB y preservación de fronteras (la matriz no es simétrica en todos los dialectos);
- reconstrucción de un nuevo objeto de servicio sobre la misma DB y drenaje de backlog;
- liberación idempotente de lease expirada cuando owner/token siguen coincidiendo;
- protección del sucesor: el par antiguo no puede liberar la lease nueva tras takeover;
- adquisición concurrente multiproceso PostgreSQL, recién validada en el run anterior.

La prueba `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` solo reconstruye el objeto de servicio en el mismo proceso; la nueva prueba separada sí termina abruptamente un worker OS independiente después del commit.

## Revisión técnica del servicio

Inspección de `global_clock.py`:
- SQLite inicia escrituras con `BEGIN IMMEDIATE`; PostgreSQL serializa el singleton con `SELECT ... FOR UPDATE`.
- adquisición, renovación, liberación, emisión y cambio de cadencia bloquean la fila singleton dentro de la transacción;
- emisión revalida owner, fencing token y expiración inmediatamente antes del commit y revierte la tanda si el lease expiró o la hora DB retrocedió durante esa transacción;
- la cadencia rechaza fronteras vencidas no materializadas y conserva la próxima frontera ya programada;
- los ticks se insertan en la misma transacción que avanza el cursor singleton;
- la liberación exige coincidencia exacta de owner/token; puede limpiar una fila expirada si aún es el par actual, pero no puede borrar el lease de un sucesor.

La revisión estática no sustituye una auditoría independiente de aislamiento/driver, pruebas de caída y operación real.

## Brechas restantes antes de aceptar G.1

1. Auditoría externa/independiente de transacciones, aislamiento, bloqueos y semántica de commit/rollback para SQLite y PostgreSQL; la revisión estática actual no sustituye ese control.
2. Validar en CI los triggers append-only y sus pruebas SQLite/PostgreSQL; inspeccionar compatibilidad con migraciones y restauración.
3. Ejecutar CI con el archivo de caída abrupta incluido (workflow corregido, pendiente de run), luego ensayos de caída antes/durante COMMIT y en otros puntos de adquisición/emisión/liberación; reinicio integral del coordinador como proceso nuevo con su ciclo de startup/supervisión.
4. Prueba de operación multi-host PostgreSQL, incluyendo pérdida de conectividad y recuperación; la prueba actual solo demuestra cuatro procesos en un mismo runner CI.
5. Matriz completa de saltos/retrocesos de hora y variantes de migración legacy en ambos dialectos.
6. Documentación operacional: topología soportada, backups, recuperación, métricas, duración/renovación de lease y límites de SQLite/PostgreSQL.
7. La validación del fencing global dentro de T2 mientras el motor calcula corresponde a G.2; no se declara cubierta por G.1.

DEC19 sigue intacta y su máximo de 10 ms no está demostrado. La CI funcional y PostgreSQL está verde para el HEAD indicado, pero **G.1 no se acepta todavía**. No activar scheduler ni iniciar G.2 antes de cerrar las brechas de G.1.


## CI posterior y cobertura confirmada — HEAD `4b0e01252dd51c3e9fddc46a769afd8f9f43ca0e`

Runs [46280101144](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280101144) y [46280096047](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280096047) finalizaron **success**:
- Suite funcional: **947 passed, 26 skipped, 1 deselected, 1 warning**.
- PostgreSQL 16: **12 passed**, incluidos ambos archivos de integración.
- La prueba de caída abrupta posterior a un commit quedó validada en CI: worker OS independiente termina con `os._exit(0)`; proceso superviviente observa el tick durable y emite el siguiente con fencing token 2.
- La prueba de fallo diferido de COMMIT quedó validada: trigger constraint `DEFERRABLE INITIALLY DEFERRED` falla durante COMMIT y el batch/cursor se revierten.
- Triggers append-only de ticks e historial también pasan en PostgreSQL.

DEC19: mediana **2.226 ms**, P95 **2.273 ms**, máximo **13.014 ms**, con GC Gen2 de **10.996 ms** en la muestra máxima. Diagnóstico no bloqueante; no se modifica DEC19.

## Brechas que siguen abiertas

La CI nueva cierra las brechas de ejecución de los triggers y de la prueba de caída abrupta señaladas en las secciones anteriores. También acredita rollback ante una excepción diferida real al COMMIT. No acredita todavía: caída por pérdida de conexión durante COMMIT y resultado incierto para el cliente; fallos inyectados en todos los puntos de adquisición/renovación/liberación; reinicio integral del coordinador y supervisión como proceso nuevo; multi-host/partición de red; matriz completa de saltos y retrocesos de reloj y migraciones históricas; backups/restauración y observabilidad operacional; auditoría externa del aislamiento/driver. El fencing global dentro de T2 sigue reservado a G.2.

Por tanto, G.1 sigue **no aceptada**; scheduler desactivado y G.2 no iniciado.


## Confirmación de caída pre-COMMIT en CI — HEAD `e56098f25d2cff502c825b5ec8221e13e4b8392d`

Ambos workflows de GitHub Actions (push run 46280726025 y PR run 46280730746) terminaron **success**. La suite funcional reportó **947 passed, 27 skipped, 1 deselected** y PostgreSQL 16 **13 passed**. La nueva prueba `test_postgresql_process_crash_after_flush_before_commit_rolls_back` ya está incluida en ese conteo y pasó. Verifica que la muerte del proceso tras flush y antes de COMMIT revierte tick y cursor; un owner sucesor incrementa fencing y emite la primera secuencia pendiente.

La matriz de evidencia ahora cubre fallo diferido durante COMMIT, muerte pre-COMMIT y muerte post-COMMIT. No cubre resultado ambiguo por pérdida del ACK de COMMIT, caída del host ni multi-host. DEC19 sigue con máximo fuera del umbral en su paso no bloqueante (11.108 ms, con GC Gen2); no se toca ni se considera aprobado. G.1 no queda aceptada por esta validación aislada.


## Estado consolidado de cobertura — HEAD de evidencia `e56098f25d2cff502c825b5ec8221e13e4b8392d`

Esta sección prevalece sobre listas de pendientes anteriores cuando existe evidencia posterior:

- Migración aditiva con filas legacy: hay pruebas focalizadas SQLite y PostgreSQL que preservan usuario/mundo y columnas históricas; no es una copia completa de producción ni una matriz de todas las versiones.
- Salto/retroceso de hora DB simulada: cubierto en SQLite y PostgreSQL por `test_backward_then_forward_database_clock_preserves_and_drains_boundaries` y su equivalente PostgreSQL. No simula un cambio real del reloj del host o del servidor PostgreSQL.
- Reinicio lógico del servicio sobre DB persistente y drenaje del backlog: cubierto en ambos dialectos; además PostgreSQL tiene pruebas de procesos OS que mueren abruptamente después del commit y después del flush/pre-COMMIT.
- Fallo de COMMIT diferido en PostgreSQL: cubierto con constraint trigger diferido; tick y cursor revierten.
- Append-only: triggers y pruebas SQLite/PostgreSQL ejecutados en CI anterior confirmado.
- Coordinación multiproceso: cuatro procesos independientes compiten por una lease en un PostgreSQL del runner CI; esto no certifica multi-host ni particiones de red.

Quedan abiertas: ensayo de pérdida de ACK durante COMMIT (resultado incierto para el cliente), reinicio integral del coordinador con startup/supervisión, multi-host y pérdida de conectividad/failover, restauración probada de backup, métricas/alertas operativas, revisión independiente de aislamiento/driver y las variantes históricas no cubiertas. La integración de fencing dentro de T2 pertenece a G.2. DEC19 no se toca y no se declara satisfecho su máximo. G.1 sigue pendiente de aceptación.


## Estado consolidado posterior a pérdida simulada de ACK — HEAD `7dbcd1f40b1820622fc4e9caf646b3826e979f3d`

CI [run 46282259927](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46282259927) terminó success: **947 passed, 28 skipped, 1 deselected, 1 warning** en la suite funcional y **14 passed** en PostgreSQL 16.

Nueva cobertura: `test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick` confirma el caso de COMMIT durable cuyo ACK se pierde para el cliente mediante excepción inyectada en `after_commit`; verifica persistencia de tick/cursor y reintento sin duplicación. No debe describirse ya como ausencia total de prueba de ACK. La prueba no simula caída de red real en mitad del protocolo COMMIT/ACK.

La matriz transaccional automatizada ahora incluye: (1) fallo diferido durante COMMIT con rollback; (2) proceso muerto después de flush y antes de COMMIT con rollback; (3) proceso muerto después de COMMIT con datos durables; (4) excepción post-COMMIT que representa ACK perdido, con retry idempotente. Estos son escenarios distintos y no equivalen a ensayo de host/partición.

Brechas restantes: reinicio integral del coordinador con startup y supervisión; multi-host con pérdida de conectividad/partición/failover; backup y restauración ensayados; métricas/alertas operativas; revisión externa independiente de aislamiento y driver; matriz histórica completa de migraciones/clock-skew. La integración del fencing global en T2 pertenece a G.2. DEC19 continúa intacta: en este run mediana 3.475 ms, P95 3.567 ms, máximo 15.222 ms por GC Gen2; no se satisface el máximo contractual de 10 ms.

**G.1 continúa no aceptada formalmente**; scheduler desactivado y G.2 no iniciado.
