# F7-G.1 — Validación CI (2026-11-29)

## Ejecución más reciente: HEAD actual

Commit exacto validado: `49550293360f5c3033e970644585315af9716239`.

GitHub Actions: [Run 46213983248](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46213983248).

Job `test`: **success**. Checkout, instalación, suite funcional, integración PostgreSQL y ejecución diagnóstica finalizaron; el paso DEC19 tiene `continue-on-error: true`.

Resultados extraídos de los logs del job:

- Suite funcional: **946 passed, 22 skipped, 1 deselected, 1 warning** (110.38 s).
- Integración PostgreSQL 16: **8 passed** (0.72 s). Incluye la nueva prueba de liberación de lease expirada coincidente y protección frente a liberación obsoleta tras takeover.
- DEC19: **1 failed**, permitido por el workflow no bloqueante. Mediana **2.229 ms**, P95 **2.301 ms**, máximo **11.918 ms** frente al umbral histórico de 10 ms. La muestra máxima coincidió con una colección Gen2 de **10.045 ms**. Esto explica la muestra observada, pero no demuestra que todos los máximos se deban a GC ni satisface el umbral de máximo.

La CI funcional y PostgreSQL valida el HEAD exacto. El resultado global success no debe interpretarse como que DEC19 cumplió su límite de máximo: ese diagnóstico sigue fallando y no se altera en este trabajo.

## Evidencia anterior (histórica)

El run [46212583715](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46212583715), sobre el commit `a24c8f1f7e18507f03770bfe3614d8801e7a9e8f`, obtuvo 945 passed, 21 skipped, 1 deselected; PostgreSQL 7 passed; DEC19 máximo 12.697 ms. Se conserva como evidencia histórica y no sustituye el run del HEAD actual.

## Alcance y límites

Las pruebas PostgreSQL se ejecutaron contra un servicio PostgreSQL 16 efímero de CI. La prueba denominada `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` reconstruye el objeto de servicio sobre la misma base de datos; no equivale a un reinicio real de proceso. La cobertura de migración legacy valida esquemas focalizados con datos, no una copia completa de producción ni todas las variantes históricas.

La concurrencia de sesiones no demuestra por sí sola comportamiento entre procesos independientes o hosts. La prueba de fencing del reloj global dentro de T2 mientras el motor calcula pertenece a G.2.

## Estado

La CI exacta del HEAD actual está verde para la suite funcional y PostgreSQL. **G.1 continúa sin aceptación formal** hasta completar la revisión independiente y las pruebas/decisiones operativas pendientes documentadas en `F7-G.1-COVERAGE-REVIEW-2026-11-29.md`. No activar scheduler ni iniciar G.2 antes de esa aceptación. PR #5 permanece abierto, en borrador y sin fusionar.
