# F7-G.1 — Validación CI (2026-11-29)

## Commit validado

`a24c8f1f7e18507f03770bfe3614d8801e7a9e8f`

Ejecución GitHub Actions: [46212583715](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46212583715).

## Resultados

- Suite funcional: **945 passed, 21 skipped, 1 deselected, 1 warning** (151.47 s).
- Integración PostgreSQL 16: **7 passed** (1.06 s).
- El job terminó correctamente.
- La prueba de DEC19 se ejecuta separadamente como diagnóstico no bloqueante y **falló el límite del máximo**: mediana 3.616 ms, P95 3.784 ms, máximo 12.697 ms frente a 10 ms.
- El máximo coincidió con una colección Gen2 de 9.362 ms. Esta observación explica la muestra, pero no demuestra que todos los outliers se deban a GC ni satisface el presupuesto máximo.
- El diagnóstico permanece intacto; no se elimina ni debilita el test.

## Alcance de la evidencia

Las pruebas PostgreSQL se ejecutaron contra un servicio PostgreSQL 16 efímero de CI. La prueba de reconstrucción del servicio reconstruye el objeto de servicio sobre la misma base de datos; no equivale a un reinicio real de proceso. La cobertura de migración legacy valida esquemas focalizados con datos, no una copia completa de producción ni todas las variantes históricas.

## Estado

G.1 continúa en hardening y revisión; esta ejecución no autoriza iniciar G.2 ni activar el scheduler global. PR #5 permanece abierto, en borrador y sin fusionar.
