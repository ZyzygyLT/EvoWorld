# F7-G.1 — Revisión de cobertura y brechas (2026-11-29)

## CI más reciente

HEAD de prueba: `a02d9623eaf4efb2049947dbb4377868f1b864d7`.

GitHub Actions [run 46214482965](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46214482965), job `141195396364`: **success**.

- Suite funcional: **946 passed, 23 skipped, 1 deselected, 1 warning**.
- PostgreSQL 16: **9 passed**.
- DEC19: aserción de máximo fallida, no bloqueante. Mediana 2.462 ms, P95 2.635 ms, máximo 11.423 ms; muestra máxima junto a GC Gen2 de 8.435 ms. El límite de 10 ms no está demostrado.

## Cobertura de coordinación multiproceso añadida

`test_postgresql_independent_processes_contend_for_one_durable_lease` usa cuatro procesos `spawn`, cada uno con engine, sesiones y servicio propios. Compiten mediante barrera por una lease en PostgreSQL.

Aprobó: los cuatro procesos terminan sin error y exactamente uno obtiene lease/token; el singleton conserva el owner ganador y fencing token 1. Esto cubre contención de adquisición entre procesos OS independientes en un servidor PostgreSQL. No equivale a multi-host, partición de red, caída abrupta del líder ni recuperación de operaciones en curso.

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

La prueba llamada `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` reconstruye el objeto de servicio sobre la misma DB; no reinicia un proceso real.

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

1. Auditoría independiente de transacciones, aislamiento, bloqueos y semántica de commit/rollback para SQLite y PostgreSQL.
2. Ensayos de caída abrupta en puntos de adquisición, emisión y liberación; reinicio real de proceso con backlog/fase preservados. No confundir reconstrucción del objeto de servicio con reinicio del proceso.
3. Prueba de operación multi-host PostgreSQL, incluyendo pérdida de conectividad y recuperación; la prueba actual solo demuestra cuatro procesos en un mismo runner CI.
4. Matriz completa de saltos/retrocesos de hora y variantes de migración legacy en ambos dialectos.
5. Documentación operacional: topología soportada, backups, recuperación, métricas, duración/renovación de lease y límites de SQLite/PostgreSQL.
6. La validación del fencing global dentro de T2 mientras el motor calcula corresponde a G.2; no se declara cubierta por G.1.

DEC19 sigue intacta y su máximo de 10 ms no está demostrado. La CI funcional y PostgreSQL está verde para el HEAD indicado, pero **G.1 no se acepta todavía**. No activar scheduler ni iniciar G.2 antes de cerrar las brechas de G.1.
