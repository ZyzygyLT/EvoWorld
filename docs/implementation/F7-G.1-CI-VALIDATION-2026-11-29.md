# F7-G.1 — Validación CI (2026-11-29)

## Ejecución del HEAD `a02d9623eaf4efb2049947dbb4377868f1b864d7`

GitHub Actions: [Run 46214482965](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46214482965), job `141195396364`, conclusión **success**.

- Suite funcional: **946 passed, 23 skipped, 1 deselected, 1 warning** (120.01 s).
- Integración PostgreSQL 16: **9 passed** (1.54 s).
- DEC19: **1 failed**, permitido por `continue-on-error: true`. Mediana **2.462 ms**, P95 **2.635 ms**, máximo **11.423 ms** frente al umbral de 10 ms. La muestra máxima coincidió con GC Gen2 de **8.435 ms**. No se declara satisfecho el máximo.

## Prueba nueva de coordinación entre procesos

`test_postgresql_independent_processes_contend_for_one_durable_lease` ejecuta cuatro procesos del sistema operativo mediante el contexto multiprocessing `spawn`. Cada proceso crea su propio engine SQLAlchemy, session factory y GlobalClockService, y compite mediante una barrera por el singleton PostgreSQL.

Resultado: pasó en CI. Los cuatro procesos finalizaron correctamente, no reportaron errores, exactamente uno adquirió la lease y el fencing token persistido fue 1, coincidente con el owner ganador. Esto acredita contención entre procesos independientes sobre el mismo servidor PostgreSQL en CI; no equivale a una prueba multi-host ni a una caída/reinicio abrupto del proceso líder.

## Evidencia histórica

El run [46213983248](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46213983248), sobre HEAD anterior `49550293360f5c3033e970644585315af9716239`, obtuvo 946 passed, 22 skipped, 1 deselected; PostgreSQL 8 passed; DEC19 máximo 11.918 ms. Se conserva como evidencia anterior, no como validación de la prueba multiproceso nueva.

## Alcance y límites

Las pruebas PostgreSQL se ejecutaron contra un servicio PostgreSQL 16 efímero de CI. La prueba denominada `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` reconstruye un nuevo objeto de servicio sobre la misma DB; no reinicia un proceso real. La cobertura de migración legacy usa esquemas focalizados con datos, no una copia completa de producción ni todas las variantes históricas.

La prueba multiproceso cubre adquisición concurrente y fencing inicial en procesos separados. No demuestra tolerancia a caída abrupta en cada punto transaccional, particiones de red, procesos en hosts diferentes ni fencing global dentro de T2 durante el cálculo; esta última integración corresponde a G.2.

## Estado

La suite funcional y PostgreSQL del HEAD indicado están verdes. DEC19 continúa sin demostrar su máximo de 10 ms y permanece intacta. **G.1 sigue pendiente de aceptación formal** hasta terminar la revisión independiente de transacciones/locks/aislamiento y cerrar los escenarios operativos restantes. No activar scheduler ni iniciar G.2 antes de esa aceptación. PR #5 permanece abierto, en borrador y sin fusionar.


## Validación posterior — HEAD `4b0e01252dd51c3e9fddc46a769afd8f9f43ca0e`

GitHub Actions:
- [Push run 46280101144](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280101144): **success**.
- [Pull request run 46280096047](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280096047): **success**.

Resultados del job:
- Suite funcional: **947 passed, 26 skipped, 1 deselected, 1 warning**.
- PostgreSQL 16: **12 passed**; se ejecutaron explícitamente `tests/test_global_clock_postgres.py` y `tests/test_global_clock_process_restart_postgres.py`.
- La nueva `test_postgresql_deferred_constraint_failure_at_commit_rolls_back_tick_batch` provocó la excepción diferida durante el propio `COMMIT`; las aserciones posteriores confirmaron que el cursor y la frontera programada no avanzaron y que el conteo de ticks quedó en cero.
- La prueba de proceso confirmó caída abrupta después del primer commit y recuperación del tick siguiente con fencing token incrementado.

DEC19 se ejecutó como paso no bloqueante y falló su aserción de máximo: mediana **2.226 ms**, P95 **2.273 ms**, máximo **13.014 ms**, coincidente con GC Gen2 de **10.996 ms**. No se altera DEC19 ni se declara satisfecho el máximo de 10 ms.

Esta ejecución valida CI funcional y PostgreSQL para el HEAD indicado; no cierra por sí sola las brechas operativas restantes ni implica aceptación formal de G.1.


## Validación posterior — HEAD `e56098f25d2cff502c825b5ec8221e13e4b8392d`

GitHub Actions:
- [Push run 46280726025](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280726025): **success**.
- [Pull request run 46280730746](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280730746): **success**.

Resultados:
- Suite funcional: **947 passed, 27 skipped, 1 deselected, 1 warning** (156.70 s).
- Integración PostgreSQL 16: **13 passed** (3.32 s), incluyendo `test_postgresql_process_crash_after_flush_before_commit_rolls_back`.
- La prueba nueva termina abruptamente un proceso OS después de que SQLAlchemy ejecuta el flush que envía el INSERT del tick y el UPDATE del singleton, pero antes de COMMIT. El proceso padre confirma que PostgreSQL revierte ambas escrituras, conserva `last_issued_sequence == 0` y la frontera `next_tick_at_us`; después de expirar la lease, un propietario nuevo incrementa fencing y emite sequence 1.
- Junto con el fallo diferido inyectado durante COMMIT y la caída después de un commit confirmado, CI cubre ahora tres resultados transaccionales distintos: rollback por fallo al confirmar, rollback por muerte antes de confirmar y durabilidad/recuperación después de confirmar.

DEC19 volvió a fallar únicamente su diagnóstico no bloqueante de máximo: mediana **3.426 ms**, P95 **3.497 ms**, máximo **11.108 ms**. El log atribuye el outlier a GC Gen2. La etapa está configurada como no bloqueante; el job global terminó success. No se modifica DEC19 ni se afirma que el máximo de 10 ms esté satisfecho.

La ejecución valida los tests indicados en CI; no cierra por sí sola las brechas de operación continua, supervisión, backup/restore, multi-host o integración T2. G.1 sigue pendiente de aceptación formal.


## Validación de pérdida de ACK post-COMMIT — HEAD `7dbcd1f40b1820622fc4e9caf646b3826e979f3d`

GitHub Actions [push run 46282259927](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46282259927): **success**.

- Suite funcional: **947 passed, 28 skipped, 1 deselected, 1 warning** (149.19 s).
- PostgreSQL 16: **14 passed** (3.63 s).
- `test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick` simula que el servidor confirma COMMIT y el cliente pierde el ACK mediante un listener `after_commit` que lanza una excepción. Comprueba que el tick y el cursor ya son durables y que el reintento no emite una secuencia duplicada.
- El primer intento de esta prueba había fallado por interceptar `Session.commit` después de que SQLAlchemy vaciara `session.new`; se corrigió la inyección para observar `before_flush` y lanzar después de COMMIT.
- La prueba reveló además que el cleanup podía intentar rollback sobre una sesión cuyo COMMIT ya terminó y ocultar la excepción original. El servicio ahora hace cleanup best-effort en los cinco handlers transaccionales, preservando el error original.

**Límite de interpretación:** esto prueba el resultado ambiguo a nivel de cliente mediante inyección determinista después de COMMIT confirmado. No reproduce una desconexión TCP/DB real en mitad del intercambio COMMIT/ACK, una caída de host ni un failover. DEC19 en este run: mediana **3.475 ms**, P95 **3.567 ms**, máximo **15.222 ms**; la muestra máxima coincidió con GC Gen2 de **12.176 ms**. El paso sigue no bloqueante y el máximo de 10 ms no está demostrado. DEC19 no se modificó.

La validación de código y CI es verde para este HEAD; G.1 permanece pendiente de aceptación formal por las brechas operativas y de revisión independiente indicadas en los demás informes.
