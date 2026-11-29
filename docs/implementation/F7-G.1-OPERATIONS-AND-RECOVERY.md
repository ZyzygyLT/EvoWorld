# F7-G.1 — Límites operativos y recuperación

**Estado:** guía de límites para revisión; no constituye autorización de despliegue ni aceptación de G.1.  
**Fecha:** 2026-11-29

## Alcance comprobado

G.1 implementa almacenamiento durable del reloj, emisión transaccional de ticks, cambio auditable de cadencia y lease con fencing. Los registros de ticks y cambios administrativos son append-only y la migración instala triggers de base de datos que rechazan UPDATE/DELETE tanto en SQLite como en PostgreSQL.

La evidencia automatizada vigente en PostgreSQL 16 cubre:
- caída abrupta del coordinador y recuperación por un proceso daemon nuevo;
- apagado graceful por SIGTERM y terminación abrupta sin liberación por SIGKILL;
- fallo antes de COMMIT, fallo diferido durante COMMIT y pérdida TCP real del ACK posterior a COMMIT, con reintento sin duplicación;
- competencia de dos coordinadores reales en procesos separados;
- partición TCP local, expiración de lease, takeover y rechazo del fencing token antiguo;
- backup lógico custom-format con pg_dump/pg_restore y preservación del singleton, historial append-only y fencing;
- rol SQL de privilegios mínimos en una base temporal de CI, incluida emisión efectiva de un tick.

La regresión funcional y la integración PostgreSQL del HEAD documental `901c1bdbf275e7952d155069fdd4f4aa20dcf0b1` terminaron correctamente en push y PR: **959 passed, 36 skipped, 1 deselected, 1 warning** y **22 pruebas PostgreSQL aprobadas**. El diagnóstico DEC19 no bloqueante no acredita el máximo de 10 ms; véase la nota de validación correspondiente.

Estas pruebas se ejecutan en CI y no equivalen a una certificación del entorno productivo. La competencia y la partición TCP usan procesos/proxy en un mismo host; no son un ensayo multi-host.

## Restricciones para despliegue

- La autoridad de liderazgo es la fila durable `simulation_clock` y su fencing token; no un lock de memoria.
- PostgreSQL es el backend de referencia para coordinación distribuida. La partición TCP local y el takeover están probados, pero no se ha validado un despliegue multi-host ni el failover del propio servidor PostgreSQL.
- SQLite serializa escritores mediante `BEGIN IMMEDIATE`; no se valida SQLite distribuido ni almacenamiento de red.
- El servicio de reloj usa 15 segundos como valor predeterminado de lease; el entrypoint del coordinador configura 30 segundos y renueva cada 8 segundos. Ninguno de esos valores es una configuración productiva aprobada.
- El daemon ejecutable existe como módulo independiente, pero todavía no está integrado al lifespan HTTP ni dispone de supervisor externo, política de reinicio configurada, exporter o probes operativos.
- El backlog se conserva en `simulation_clock` y `simulation_clock_ticks`. Una restauración debe preservar coherentemente ambas tablas y el singleton; no reconstruir la secuencia desde la hora actual.
- Un salto hacia delante de la hora de DB materializa backlog en lotes de hasta 500; el resto permanece pendiente para llamadas posteriores. Un retroceso de reloj puede retrasar ticks, pero no debe rebobinar la frontera durable.

## Recuperación manual / incidentes

1. Detener o aislar el coordinador anterior antes de iniciar una intervención. No borrar ni reinicializar `simulation_clock` para resolver una lease vencida.
2. Verificar la hora UTC de la base y revisar `lease_owner`, `lease_until_us`, `fencing_token`, `last_issued_sequence` y `next_tick_at_us`.
3. Confirmar que `simulation_clock_ticks.sequence` es contigua hasta `last_issued_sequence` y que sus `scheduled_at_us` corresponden a las fronteras esperadas.
4. Permitir que un coordinador legítimo adquiera una lease vencida; el fencing token debe aumentar cuando cambia el propietario.
5. No declarar el mundo recuperado solo porque se emitieron ticks: el procesamiento por mundo/cursor y la integración del fencing global son G.2 y posteriores.
6. Registrar incidente, causa, cambios manuales y evidencia antes de cualquier reparación de datos. No editar ni eliminar filas históricas de ticks para “corregir” el atraso.

## Observabilidad pendiente

El contrato de señales, logs estructurados, health/readiness, alertas y pruebas se define en `F7-G.1-OBSERVABILITY-CONTRACT-2026-11-29.md`. Ese documento es una especificación, no evidencia de instrumentación: el daemon actual aún no expone métricas ni probes operativos.

Antes de aceptar G.1 para operación continua deben implementarse y probarse, al menos:

- antigüedad de la frontera pendiente y tamaño del backlog;
- propietario, vencimiento y cambios del fencing token;
- errores de adquisición/renovación y pérdida de lease;
- ticks emitidos por lote y duración transaccional;
- alertas ante regresión de reloj o backlog creciente;
- liveness/readiness sin tratar un follower sano como proceso caído;
- procedimiento de backup/restore y prueba de restauración.

La selección de exporter, health endpoint, colector y alertas queda condicionada al entorno de despliegue, que aún debe definirse. No introducir un puerto ni supervisor por suposición.

## No cubierto / no afirmar

- Ensayo multi-host real, con hosts separados y fallos de red asimétricos.
- Failover/replicación y recuperación del servidor PostgreSQL, incluidos PITR/WAL y backup físico; solo está probado backup/restauración lógica custom-format en CI.
- Validación de permisos efectivos, membresías heredadas y gestión de credenciales del rol SQL en el entorno de destino; la prueba actual usa un rol temporal de CI.
- Instrumentación operativa implementada: métricas/exporter, logs estructurados completos, liveness/readiness y alertas. El contrato está documentado, pero aún no implementado.
- Supervisor y política de reinicio/monitorización configurados para el destino real de despliegue.
- Integración del fencing global dentro de la transacción T2 del motor por mundo, cursor por mundo, scheduler, catch-up y compatibilidad de pausa/velocidad; corresponden a G.2–G.6, no deben anticiparse dentro de G.1.
- Prueba de recuperación/restauración de una instalación productiva y ensayo de operación prolongada bajo carga real.

La cobertura de fallos pre-COMMIT, resultado incierto de COMMIT, ACK TCP perdido, SIGTERM, SIGKILL, reinicio del daemon, competencia entre coordinadores y partición TCP local sí existe y está documentada en las secciones posteriores. No volver a describir esas pruebas como ausentes. Las limitaciones anteriores siguen abiertas y G.1 no tiene aceptación formal.

## Validación de caída antes de COMMIT — HEAD `e56098f25d2cff502c825b5ec8221e13e4b8392d`

La prueba `test_postgresql_process_crash_after_flush_before_commit_rolls_back` pasó en ambos workflows de GitHub Actions (runs [46280726025](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280726025) y [46280730746](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46280730746)); la integración PostgreSQL reportó **13 passed**.

Un proceso OS separado muere con `os._exit(0)` desde `Session.after_flush`, después de que SQLAlchemy ha enviado el INSERT del tick y el UPDATE del cursor, pero antes del COMMIT. El proceso padre observa que ambas escrituras desaparecen al cerrarse la conexión, que la secuencia continúa en cero y que la frontera programada no avanza. Tras invalidar la lease abandonada, un nuevo owner adquiere fencing token incrementado y emite la secuencia 1. Esto prueba el rollback del lado de PostgreSQL ante la pérdida abrupta del cliente pre-COMMIT; no prueba una partición de red ni el resultado ambiguo de un COMMIT cuyo ACK se pierde.

La evidencia de G.1 ahora incluye fallo diferido durante COMMIT, muerte del proceso antes de COMMIT y muerte después de un COMMIT confirmado. Siguen pendientes las brechas operativas descritas en esta guía; no implica aceptación formal de G.1.


## Resultado incierto del COMMIT y reintento — HEAD `7dbcd1f40b1820622fc4e9caf646b3826e979f3d`

La prueba PostgreSQL `test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick` pasó en GitHub Actions [run 46282259927](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46282259927), dentro de **14 pruebas PostgreSQL aprobadas**. Simula un ACK perdido lanzando una excepción desde `after_commit`, después de que el servidor confirmó la transacción. El estado durable contiene tick y cursor; el reintento no duplica el tick.

En un incidente real, si el cliente pierde conexión durante COMMIT, no debe inferir rollback solo por recibir una excepción. Debe reconectar y consultar el singleton y el registro durable de ticks antes de reintentar; la secuencia y la frontera persistidas son la autoridad. La prueba actual valida el principio de idempotencia bajo resultado ambiguo simulado, pero no reproduce pérdida TCP real, failover ni indisponibilidad de PostgreSQL.

La CI del HEAD reportó **947 passed, 28 skipped, 1 deselected, 1 warning** y PostgreSQL **14 passed**. DEC19 registró mediana **3.475 ms**, P95 **3.567 ms** y máximo **15.222 ms** por GC Gen2 de **12.176 ms**; diagnóstico no bloqueante, sin cambio a DEC19.


## Validación de reinicio integral del daemon — HEAD `11375dc1264dc514a024bdbe9a5ca274925846df`

La prueba `test_postgresql_real_coordinator_process_crash_and_fresh_daemon_restart` pasó en ambos workflows de GitHub Actions (runs [46285785137](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46285785137) y [46285791788](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46285791788)). La regresión funcional reportó **957 passed, 29 skipped, 1 deselected, 1 warning**; la suite PostgreSQL del reloj global reportó **15 passed**.

A diferencia de las pruebas anteriores que reconstruían un servicio dentro del proceso de pruebas, esta prueba inicia el módulo ejecutable `python -m worldsim.server.global_clock_coordinator` como proceso OS independiente. El proceso A adquiere liderazgo y confirma el tick 1; el test lo termina mediante `Popen.kill()`, sin apagado graceful ni liberación de lease. Después del vencimiento natural de la lease, el test hace debida la siguiente frontera y arranca un proceso B nuevo. B emite el tick 2; se verifican secuencias exactamente `[1, 2]`, propietario distinto y fencing token incrementado. Esto demuestra el ciclo de arranque real del daemon y la recuperación de liderazgo tras la muerte abrupta del proceso anterior, bajo PostgreSQL en el mismo host de CI.

Esta evidencia sustituye la limitación anterior que decía que no se había probado un reinicio del coordinador como proceso nuevo. No demuestra todavía supervisión externa (systemd, contenedor u orquestador), reinicio automático configurado, host distinto, partición de red, failover/restore de PostgreSQL ni pérdida TCP real del ACK de COMMIT. Tampoco habilita el despliegue o activación del daemon: el consumo de ticks por mundo, cursor/fencing T2, scheduler y catch-up pertenecen a G.2 y posteriores. G.1 permanece pendiente de aceptación formal.

## Decisión de despliegue

La inspección del árbol del repositorio en este HEAD encontró workflow de CI, pero no Dockerfile, Compose, manifiesto de plataforma, Procfile ni unidad de servicio/supervisor. Por tanto, no se incorpora una configuración de systemd o de un proveedor específico sin conocer el destino operativo. Antes de producir un artefacto de supervisión debe elegirse y documentarse el entorno de despliegue; mientras tanto, el daemon sigue siendo invocable manualmente por módulo y no debe activarse en producción.


## Validación de apagado graceful por SIGTERM — HEAD `a51b0162ef091b10047ffce68cf2e161d1bfddaf`

La prueba PostgreSQL `test_postgresql_coordinator_sigterm_releases_lease_cleanly` pasó en ambos workflows de GitHub Actions: push [run 46286913877](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46286913877) y PR [run 46286920219](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46286920219). En ambos, la suite PostgreSQL global-clock reportó **16 passed**; la regresión funcional reportó **957 passed, 30 skipped, 1 deselected, 1 warning**.

La prueba inicia el entrypoint real `python -m worldsim.server.global_clock_coordinator` como subprocess independiente, espera que el daemon emita y persista el tick 1, registra propietario y fencing token, y envía `SIGTERM`. Comprueba que el proceso termina con código **0**, que la secuencia durable sigue siendo exactamente **[1]**, que el fencing token no cambia y que `lease_owner` y `lease_until_us` quedan inmediatamente en `NULL`. No espera al vencimiento de la lease. Esto valida el camino de apagado graceful y liberación explícita de lease bajo PostgreSQL en el host de CI.

Junto con la prueba previa de `SIGKILL`, la evidencia distingue dos rutas: SIGTERM ejecuta el apagado y libera la lease; SIGKILL no ejecuta limpieza, por lo que el nuevo daemon solo puede adquirir liderazgo después del vencimiento natural y debe incrementar fencing. Esto no prueba la configuración de un supervisor externo ni su política de reinicio automático.

DEC19 permanece sin cambios. En el workflow PR de este HEAD, el diagnóstico no bloqueante registró mediana **2.296 ms**, P95 **2.423 ms** y máximo **15.763 ms**, con una colección Gen2 de **13.520 ms** dentro de la muestra más lenta. La mediana y P95 cumplen 10 ms; el máximo no. No se afirma cumplimiento del presupuesto máximo de DEC19.

G.1 continúa pendiente de aceptación formal. No se activa el daemon en producción ni se inicia G.2.


### Nota de precisión — diagnóstico DEC19 del commit documental `5c65cff`

El workflow del commit `5c65cff` terminó con conclusión global `success`, porque el paso DEC19 está configurado como diagnóstico no bloqueante. Su ejecución de `test_dec19_capture_snapshot_full_budget` terminó, sin embargo, con **1 failed**: máximo de captura **11.060 ms** frente al presupuesto de 10 ms; mediana **2.835 ms** y P95 **2.923 ms**. La pausa Gen2 atribuida a la muestra más lenta fue **8.554 ms**. La suite funcional (957 passed) y la suite PostgreSQL (16 passed) sí pasaron. Por tanto, el resultado de CI es verde para los checks bloqueantes, pero DEC19 sigue sin demostrar el límite máximo y su diagnóstico no debe interpretarse como un test aprobado.


## Validación de revalidación de lease y fallo de liberación — 2026-11-29

HEAD `35c59164769f4b38e2e85b66c9f1cefcd66d2ffd`; GitHub Actions push [46288553779](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46288553779) y PR [46288560548](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46288560548), ambos con conclusión global `success`:
- Regresión funcional: **959 passed, 30 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL: **16 passed**.

La adquisición ahora vuelve a consultar la hora de DB inmediatamente antes de mutar la fila. Una regresión entre muestras aborta sin adquirir ni incrementar fencing; la muestra final gobierna la vigencia y el vencimiento. Si la lease previa vence durante la adquisición, el nuevo owner no queda calculado con la primera hora obsoleta. La prueba PostgreSQL de adquisición/renovación verifica también el rollback y que se conserva el vencimiento durable original.

El coordinador ya no oculta un error ordinario de liberación de lease durante SIGTERM: marca FAILED y propaga el fallo. La excepción es cuando ya se está propagando una cancelación, que conserva prioridad. Esta prueba unitaria complementa la prueba de proceso SIGTERM que demuestra liberación exitosa.

DEC19 se ejecutó como paso diagnóstico no bloqueante y su aserción de máximo falló: mediana **2.775 ms**, P95 **2.888 ms**, máximo **11.215 ms**; la muestra máxima coincidió con una colección Gen2 de **8.747 ms**. El job global permanece success porque ese diagnóstico tiene `continue-on-error`; no debe describirse como DEC19 aprobado. No se modificó DEC19 ni su implementación.

G.1 permanece pendiente de aceptación formal. No habilitar el daemon en producción ni iniciar G.2.


## Revalidación CI y revisión de aislamiento — HEAD `96e1a859631bd09b168c38c8f72bc28454fac64b`

Los workflows push [46289029080](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46289029080) y PR [46289032842](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46289032842) terminaron con conclusión global success. En ambos:
- Regresión funcional: **959 passed, 30 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL global clock: **16 passed**.

La revisión estática de los métodos transaccionales confirma el bloqueo del singleton con `BEGIN IMMEDIATE` en SQLite y `SELECT FOR UPDATE` en PostgreSQL; revalidación de vigencia/fencing antes de publicar lotes; cursor y ticks en la misma transacción; y liberación explícita de lease en el apagado graceful. No se encontró un defecto concreto en esa revisión focalizada. No equivale a probar el aislamiento bajo una partición de red, a verificar permisos de producción del rol SQL ni a demostrar el comportamiento de todos los drivers/configuraciones.

DEC19 fue ejecutada como paso no bloqueante y su aserción de máximo falló en ambos jobs: push **12.876 ms** (mediana 2.985 ms, P95 3.135 ms; Gen2 10.142 ms) y PR **11.352 ms** (mediana 2.882 ms, P95 2.947 ms; Gen2 8.889 ms). La suite global queda success porque el diagnóstico usa `continue-on-error`; DEC19 no se considera aprobada y permanece intacta.

G.1 continúa pendiente: pérdida real de ACK TCP durante COMMIT, multi-host/partición/failover, backup/restore, observabilidad y supervisión externa siguen sin evidencia suficiente. No desplegar/activar el daemon ni iniciar G.2 antes de la aceptación formal.


## Ensayo de pérdida TCP real de ACK y CI — HEAD `eea9fe9a6b6ce543ea6e91e43d388bdf9845c2e4`

La prueba PostgreSQL `test_postgresql_real_tcp_commit_ack_loss_retry_does_not_duplicate_tick` usa un proxy TCP local: reenvía COMMIT al PostgreSQL real, descarta la respuesta posterior del servidor y provoca un error DBAPI en el cliente. Una conexión nueva confirma que tick y cursor quedaron persistidos; el reintento no crea una segunda fila ni avanza otra vez la secuencia.

Push [46290419139](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46290419139) y PR [46290424480](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46290424480) terminaron success:
- Regresión funcional: **959 passed, 31 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL: **17 passed**, incluida la prueba TCP descrita.

DEC19 sigue sin cambios. Su diagnóstico no bloqueante falló en el máximo: push **15.233 ms** (mediana 2.901 ms, P95 2.976 ms; Gen2 12.626 ms) y PR **14.449 ms** (mediana 2.891 ms, P95 3.026 ms; Gen2 11.758 ms). El resultado global success no significa que DEC19 cumpla 10 ms.

La pérdida de ACK posterior al COMMIT queda ahora cubierta con tráfico TCP real. Esto no prueba partición prolongada multi-host, failover/restore PostgreSQL, backup/restore, supervisión externa, observabilidad ni permisos del rol SQL de producción. G.1 permanece pendiente de aceptación formal; no activar el daemon ni iniciar G.2.


## Competencia de dos coordinadores y validación CI — HEAD `aa186daff47791e77d203e7cf585432ddcc520c7`

Se ejecutó el entrypoint real del coordinador en dos subprocesses simultáneos contra PostgreSQL. La prueba `test_postgresql_two_real_coordinators_elect_one_leader` verifica que ambos procesos sobreviven, pero solo existe un owner durable, fencing token 1, cursor 1 y una fila de tick. Esto cubre competencia entre dos daemons en el host de CI; no es un ensayo multi-host ni una partición de red real.

Push [46291737680](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46291737680) y PR [46291742703](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46291742703) terminaron success:
- Regresión funcional: **959 passed, 33 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL global clock: paso aprobado en ambos workflows, incluida la prueba de dos daemons concurrentes.
- DEC19 no bloqueante: máximo **14.225 ms** en push (mediana 2.887 ms, P95 2.992 ms; Gen2 11.587 ms) y **12.215 ms** en PR (mediana 2.897 ms, P95 2.963 ms; Gen2 9.607 ms). La aserción del máximo falló; no se modificó DEC19.

G.1 sigue sin aceptación formal. Continúan pendientes el ensayo multi-host/partición/failover, backup/restore, observabilidad, supervisión externa y validación de permisos del rol SQL de producción. No activar el daemon ni iniciar G.2.


## Partición TCP real, takeover y rechazo del fencing antiguo — HEAD `63e95f0e086eb5e6c9b89be05b1ead0e64abc09b`

La prueba `test_postgresql_real_network_partition_fences_old_coordinator` usa un proxy TCP local conectado al PostgreSQL real. El daemon A corre como proceso independiente a través del proxy y confirma el primer tick; el proxy corta las conexiones y bloquea nuevas conexiones del daemon A. Después del vencimiento de la lease, el daemon B se conecta directamente a PostgreSQL, toma liderazgo con propietario distinto y fencing token incrementado, y confirma el siguiente tick. La prueba restaura la conectividad y verifica que una operación del servicio con el token previo de A lanza `GlobalClockLeaseLost`; la secuencia durable permanece exactamente en `[1, 2]`. Por tanto, la prueba valida la partición de conectividad TCP, takeover y rechazo por fencing en PostgreSQL real. Ambos procesos se ejecutan en el mismo host de CI; no debe describirse como ensayo multi-host, partición asimétrica entre hosts, ni failover del servidor PostgreSQL.

Push [46293265510](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46293265510) y PR [46293269937](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46293269937) terminaron success. La integración PostgreSQL global clock reportó **20 passed** en ambos workflows. El primer intento del test falló por una colisión de nombre en el módulo de prueba (`select.select`); la corrección usa `import select as socket_select` y `socket_select.select`. El HEAD verificado es `63e95f0e086eb5e6c9b89be05b1ead0e64abc09b`.

DEC19 fue un paso diagnóstico no bloqueante y su aserción de máximo falló en ambas ejecuciones: push máximo **12.987 ms** (mediana 2.212 ms, P95 2.268 ms) y PR máximo **15.057 ms** (mediana 3.955 ms, P95 4.097 ms), coincidentes con pausas Gen2. La conclusión global success refleja que DEC19 usa `continue-on-error`; no acredita el límite máximo de 10 ms. No se modificó DEC19.

Esta prueba cierra la brecha de partición TCP local descrita en las notas anteriores, pero no las brechas multi-host, failover/restore, backup/restore, observabilidad, supervisión externa ni validación de permisos SQL del entorno productivo. G.1 permanece pendiente de aceptación formal; no activar el daemon ni iniciar G.2.


## Backup lógico y restauración PostgreSQL 16 — evidencia CI 2026-11-29

La prueba `test_postgresql_custom_dump_restore_preserves_clock_history_and_fencing` ejecuta backup custom-format real con `pg_dump` y restauración real con `pg_restore` entre dos bases PostgreSQL aisladas. Verifica equivalencia del singleton del reloj y del historial de tres ticks, persistencia de triggers append-only y adquisición posterior de lease con fencing token incrementado, manteniendo la secuencia [1, 2, 3].

Los workflows ejecutaron cliente PostgreSQL **16.16** mediante contenedores `postgres:16`. Push [46295765100](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295765100) y PR [46295768922](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295768922) terminaron success; ambos registraron **959 passed** en regresión funcional y **21 passed** en integración PostgreSQL global clock.

Alcance: valida un backup/restauración lógica en CI con PostgreSQL 16. No acredita backup/restore de producción, PITR/WAL, backup físico, failover ni permisos del rol SQL productivo. DEC19 sigue siendo diagnóstico no bloqueante e intacto; su aserción de máximo reportó 10.571 ms en push y 10.843 ms en PR por encima de 10 ms, coincidente con pausa Gen2. G.1 continúa sin aceptación formal; no activar el daemon ni iniciar G.2.
