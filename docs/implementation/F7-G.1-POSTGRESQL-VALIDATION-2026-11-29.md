# F7-G.1 — Informe de validación inicial SQLite/PostgreSQL

**Fecha:** 2026-11-29  
**Rama:** work/solo-world-reliability-2026-11-28  
**Commit de código validado:** 4b6001b07d0d7a7e9352932cd632017127b0557c  
**Estado:** validación inicial satisfactoria; aceptación formal de G.1 pendiente.

## 1. Evidencia CI

Dos ejecuciones del workflow .github/workflows/python-tests.yml sobre el mismo commit terminaron correctamente:

| Evento | Run | Job | Resultado |
|---|---:|---:|---|
| push | 46208398227 | 141176304991 | success |
| pull_request | 46208405151 | 141176314433 | success |

Resultados observados en los logs del job de pull request:

- Suite funcional: **935 passed, 15 skipped, 1 deselected**, 1 warning, 144.99 s.
- Integración PostgreSQL 16: **1 passed**, 0.74 s.
- Diagnóstico DEC19: ejecutado aparte, no bloqueante; falló la aserción de máximo y el workflow conservó conclusión success por su configuración explícita continue-on-error.

La prueba excluida de la suite funcional es test_dec19_capture_snapshot_full_budget, que se ejecuta en el paso diagnóstico separado. No se eliminó ni debilitó.

## 2. Cobertura PostgreSQL ejecutada

tests/test_global_clock_postgres.py usa el servicio PostgreSQL 16 efímero de GitHub Actions y realiza:

1. Cuatro llamadas concurrentes a ensure_schema() desde conexiones independientes.
2. Verificación de singleton, cadencia inicial de 60 segundos, secuencia cero y primera frontera a +60 segundos.
3. Ocho sesiones independientes compitiendo simultáneamente por el lease; exactamente una obtiene liderazgo.
4. Emisión de tres ticks vencidos, con secuencias contiguas y fronteras programadas separadas por 60 segundos.
5. Cambio administrativo de 60 a 30 segundos, preservando el instante y el intervalo de origen de la próxima frontera ya programada.
6. Expiración del lease, adquisición por un nuevo owner con incremento del fencing token y rechazo del líder anterior al intentar emitir.
7. Persistencia del historial de cambio y de los ticks.
8. Segunda ejecución de ensure_schema() sin reiniciar ni alterar el estado durable.

La suite funcional SQLite incluye también test_concurrent_independent_sessions_grant_only_one_live_lease, que compite con ocho sesiones independientes y comprueba que solo una adquiere el lease vigente.

## 3. Límites de la evidencia

La prueba PostgreSQL es integración real contra PostgreSQL 16 en CI, pero no constituye una prueba multi-host de despliegue ni una migración de una base de producción con datos históricos. Tampoco cubre todavía toda la matriz de aceptación de la sección 10 del diseño G.1.

Pendientes concretos antes de aceptar G.1:

- rollback atómico de emisión de ticks e historial/configuración;
- backlog superior a un lote y continuidad entre lotes;
- dos emisores concurrentes intentando materializar la misma frontera;
- recuperación/reinicio con backlog y preservación de fase;
- pruebas de retroceso/salto del reloj de base de datos;
- carrera donde el lease expira mientras el motor calcula y T2 intenta confirmar;
- comprobación del fencing global en T2 (pertenece a la integración G.2; no está implementada todavía);
- pruebas de migración sobre esquemas previos con datos preexistentes, en SQLite y PostgreSQL;
- revisión independiente de las transacciones y semánticas de expiración de lease.

Por estos límites, G.1 queda **implementada parcialmente y probada parcialmente**, no aceptada. No habilitar scheduler global, no modificar el ciclo de WorldRunner y no comenzar G.2 hasta cerrar las brechas de G.1 y revisar el contrato.

## 4. Diagnóstico DEC19 conservado

En el mismo job:

- captura completa: mediana **3.426 ms**;
- P95: **5.063 ms**;
- máximo: **11.435 ms**;
- la muestra máxima coincidió con una colección Gen2 de **8.240 ms**.

El máximo contractual de 10 ms no quedó demostrado. El diagnóstico es no bloqueante por configuración explícita del workflow, pero su fallo permanece visible en los logs. No se modificó checkpoint.py, no se alteró el test y no se cambió DEC19.

## 5. Conclusión

La integración inicial del reloj global funciona en las pruebas ejecutadas sobre SQLite y PostgreSQL 16. Esta evidencia valida una base para continuar la auditoría de G.1, pero no demuestra todavía todas las invariantes requeridas para coordinar múltiples procesos y confirmar ticks por mundo de forma segura. El siguiente trabajo debe cerrar esas pruebas faltantes, no activar aún el scheduler.

## 6. Hardening posterior a la primera matriz CI

La revisión de código posterior detectó que validar el lease solo al inicio de la transacción no bastaba: una tanda podría superar su duración de lease y alcanzar COMMIT sin una segunda lectura temporal. Se añadió una comprobación de owner, fencing token y expiración según reloj DB inmediatamente antes de confirmar. Si el lease ya expiró, la transacción revierte los ticks y la actualización del singleton.

- Código: src/worldsim/server/global_clock.py, commit 93caa1c.
- Regresión: tests/test_global_clock.py::test_lease_expiring_during_tick_issuance_rolls_back, commit 2d43e86.
- **Estado de esta corrección:** pendiente de resultado CI; no se cuenta todavía como prueba aprobada.



## 7. Segunda ronda de hardening — CI confirmada

HEAD validado: `48e9952318b4ac4908867bc61e28090c82217f40`.
GitHub Actions: [run 46209755492](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46209755492), job `141180590080`, conclusión `success`.

- Suite funcional: **938 passed, 15 skipped, 1 deselected, 1 warning** (148.38 s).
- PostgreSQL 16: **1 passed** (0.60 s).
- Hardening validado: revalidación del lease inmediatamente antes de COMMIT; rollback si expira durante la emisión; rollback completo ante fallo de COMMIT; backlog de 501 ticks procesado en dos lotes sin saltos; emisores concurrentes PostgreSQL sin duplicar ticks.

La integración PostgreSQL usa un servicio efímero de CI. No demuestra despliegue multi-host real ni migración de una base de producción con datos históricos.

### DEC19 en el mismo run

- mediana **2.897 ms**, P95 **2.973 ms**, máximo **10.615 ms**.
- La muestra máxima coincidió con GC Gen2 de **8.038 ms**.
- La aserción máxima ≤ 10 ms falló; el paso está configurado explícitamente como no bloqueante, por eso el job global terminó success. DEC19 sigue sin demostrar el máximo contractual. No se tocó checkpoint.py ni se relajó la prueba.

### Estado y bloqueos restantes

G.1 sigue **no aceptada**. Aún se requiere: migración desde esquemas previos con datos preexistentes en SQLite y PostgreSQL; pruebas de retroceso/salto de reloj; reinicio con backlog y fase; revisión independiente de transacciones y semántica de lease; prueba real multi-proceso/multi-host; y definición/integración posterior del fencing global en T2 durante el cálculo del motor (G.2). No activar scheduler ni iniciar G.2 antes de resolver las brechas que corresponden a G.1.



## 8. Precisión sobre cobertura ya existente

La revisión de los tests presentes en HEAD confirma:
- SQLite: `test_legacy_sqlite_world_rows_survive_clock_and_additive_migration` crea esquema legacy con datos, ejecuta `ensure_schema` y comprueba preservación de usuario/mundo y columnas migradas.
- PostgreSQL 16: `test_postgresql_legacy_world_rows_survive_additive_migration` hace la misma comprobación sobre un esquema aislado.
- SQLite: `test_backward_then_forward_database_clock_preserves_and_drains_boundaries` simula un retroceso y posterior salto de hora DB; verifica no rebobinar la próxima frontera y emitir las vencidas en orden.

Por tanto, migración legacy focalizada en ambos dialectos y clock-jump funcional básico en SQLite **sí están probados**. Límites: no es una migración de copia completa de producción, no cubre todas las variantes históricas, ni ejecuta la matriz de saltos en PostgreSQL. Sigue pendiente el reinicio con backlog/fase preservada, revisión independiente, ensayo multi-host y fencing global T2 (G.2).


## Backup/restore lógico PostgreSQL 16 — 2026-11-29

**HEAD probado:** `15ad39f9e6ac90605ba577e59b3cb29379e2418c`.

**Prueba:** `tests/test_global_clock_backup_restore_postgres.py::test_postgresql_custom_dump_restore_preserves_clock_history_and_fencing`.

**Método:** dos bases PostgreSQL aisladas (origen/destino); `pg_dump --format=custom --no-owner --no-acl`; `pg_restore --exit-on-error --no-owner --no-acl`; herramientas cliente PostgreSQL **16.16** ejecutadas desde contenedores `postgres:16`.

**Invariantes verificadas tras restauración:**
- Estado durable del singleton igual al snapshot previo al dump.
- Historial de ticks restaurado exactamente como [1, 2, 3].
- Triggers append-only de `simulation_clock_ticks` y `simulation_clock_changes` presentes.
- Una nueva adquisición de lease aumenta el fencing token exactamente en uno.
- El nuevo líder no reinicia ni duplica la secuencia histórica.

**CI:**
- Push [46295765100](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295765100): success; regresión **959 passed**; PostgreSQL global clock **21 passed**.
- PR [46295768922](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295768922): success; regresión **959 passed**; PostgreSQL global clock **21 passed**.

**Límites:** es una prueba de restauración lógica custom-format dentro de PostgreSQL 16 en CI. No acredita restauración de backup productivo, PITR/WAL, backup físico, failover, migración entre versiones mayores ni privilegios del rol SQL de producción.

DEC19 no se modificó. Su diagnóstico no bloqueante tuvo máximo 10.571 ms (push) y 10.843 ms (PR), ambos por encima de 10 ms y asociados a pausa Gen2. No debe interpretarse la conclusión global success como cumplimiento del máximo DEC19.

**Conclusión:** la brecha específica de backup/restore lógico PostgreSQL 16 queda cubierta en CI. G.1 aún no está formalmente aceptada; no activar el daemon ni iniciar G.2.

## CI consolidada del PR #5 — 2026-11-29

**Commit de la rama:** `901c1bdbf275e7952d155069fdd4f4aa20dcf0b1`.  
**Pull request:** [run 46314022475](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46314022475), job `141506675957`, conclusión `success`.  
**Push de rama:** [run 46314017393](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46314017393), conclusión `success`.

Resultados extraídos del log del job del PR:
- Suite funcional: **959 passed, 36 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL 16: **22 passed**.
- El conjunto PostgreSQL incluye `test_postgresql_real_tcp_commit_ack_loss_retry_does_not_duplicate_tick`: un proxy TCP reenvía el `COMMIT` al servidor y descarta su respuesta; una conexión nueva verifica que el tick y el cursor quedaron confirmados, y el reintento no duplica la secuencia.
- También se ejecuta `test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick`, que modela el ACK perdido después de `after_commit`; y la prueba de error real diferido al COMMIT, que verifica rollback completo.
- El workflow terminó en verde porque el diagnóstico DEC19 está configurado como no bloqueante. En esta ejecución, su aserción de máximo **falló**: máximo **12.421 ms**, coincidente con una colección Gen2 de **10.548 ms**. No se modificó DEC19 ni se considera demostrado el límite máximo de 10 ms.

**Alcance:** estas pruebas cierran en CI la incertidumbre de ACK perdido tras COMMIT para la emisión del reloj global en PostgreSQL 16. No equivalen a una prueba de failover multi-host real, ni a despliegue productivo, backup físico/PITR o validación de credenciales del entorno de destino. G.1 sigue pendiente de aceptación formal.
