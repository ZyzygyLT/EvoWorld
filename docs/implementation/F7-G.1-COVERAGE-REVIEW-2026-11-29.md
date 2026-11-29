# F7-G.1 — Revisión de cobertura y brechas (2026-11-29)

## CI del commit documental

El commit `9edde24c29b2c5583cec8e8e34e9c46451a4c9ec` disparó el run [46212921763](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46212921763). Al redactar esta nota, la suite funcional estaba en curso; no se atribuye conclusión ni conteo todavía.

## Cobertura comprobada en el código de pruebas

La inspección de `tests/test_global_clock.py` y `tests/test_global_clock_postgres.py` confirma que ya existen pruebas para:

- backlog de 501 fronteras dividido en lotes de 500 + 1, con secuencia y timestamps contiguos;
- rollback completo de emisión ante fallo inyectado de COMMIT;
- rollback del cambio de cadencia y su historial ante fallo de COMMIT;
- concurrencia de emisores PostgreSQL sobre fronteras vencidas, con un lote emitido y el otro vacío;
- lease expirando durante la emisión, con rollback;
- migraciones focalizadas SQLite/PostgreSQL con usuario y mundo legacy;
- salto/retroceso simulado de hora DB en ambos motores, con prueba PostgreSQL incluida;
- reconstrucción de un nuevo objeto de servicio sobre la misma DB y drenaje de backlog.

La prueba denominada `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` no reinicia un proceso real: reconstruye el servicio sobre el mismo engine/sesiones y DB. Debe describirse como reconstrucción simulada, no como reinicio de proceso.

## Brechas restantes antes de aceptar G.1

1. Revisión independiente de transacciones, locks, aislamiento, y manejo de errores en cada frontera de commit.
2. Ensayo real con procesos independientes (y, para PostgreSQL, despliegue multi-host); la concurrencia de sesiones/hilos no demuestra por sí sola ese escenario.
3. Pruebas adicionales de fallos de adquisición/renovación/liberación y recuperación en cada punto de caída, según el análisis de riesgo.
4. Evidencia de operación y límites de despliegue documentados para SQLite/PostgreSQL.
5. La comprobación de fencing global dentro de T2 mientras el motor calcula pertenece a G.2; no se declara cubierta en G.1.

DEC19 permanece intacta y su máximo de 10 ms sigue sin demostrarse. No activar scheduler ni iniciar G.2 hasta resolver y aceptar formalmente G.1.
