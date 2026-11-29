# IMPLEMENTATION_STATUS.md — Estado real de implementación de EvoWorld

Referencia compacta del estado del proyecto. **Primero leer esto** antes de proponer trabajo nuevo.

Convención: se distingue siempre **implementado** (el código existe), **probado** (hay pruebas ejecutadas que lo demuestran) y **aceptado** (una etapa fue formalmente aceptada/cerrada). Un informe de implementación **no** equivale a verificación ni a aceptación.

Última actualización de este archivo: 2026-11-25 (aceptación formal de F7-D-I1-D; F7-E permanece cerrada según DEC-F7E-02).

---

## Tabla de etapas

| Etapa | Estado | Implementado | Probado | Aceptado |
|---|---|---|---|---|
| Etapa 0 | Aceptada | Sí | Sí | **Sí (Aceptada)** |
| Etapa 1A | Aprobada | Sí | Sí | **Sí (Aprobada)** |
| Etapa 1B (+ 1B-R1) | Aprobada | Sí | Sí | **Sí (Aprobada)** |
| Etapa 2 | Aprobada | Sí | Sí | **Sí (Aprobada)** |
| Etapa 3 (+ 3-R1) | Cerrada | Sí | Sí | **Sí (Cerrada)** |
| Etapa 4 | **Cerrada** | **Sí** | **Sí** | **Sí (Cerrada)** |
| Etapa 5 | **Cerrada** | **Sí** | **Sí (estáticos 25 + HTTP/WS conductuales 13 ejecutados realmente)** | **Sí (Cerrada)** |
| Etapa 6 (DEC17) | **Cerrada** | **Sí** | **Sí (10 pruebas de shutdown ejecutadas realmente)** | **Sí (Cerrada)** |

**Sobre la Etapa 4:** la implementación está completa y su informe de entrega fue emitido con dictamen COMPLETADA (mecanismo en `src/worldsim/server/transitions.py`, integración WS+lifespan en `app.py`, 18+2 tests nuevos en `tests/test_pause_transitions.py`, sin regresiones: suite global 373 passed / 4 skipped = baseline 353 + 20). La Etapa 4 ya fue aceptada y cerrada; su estado en esta tabla se actualizó a "Cerrada" en consecuencia. No debe reabrirse su implementación sin evidencia de defecto.

---

## Qué está terminado (con evidencia)

- **Etapa 0–3:** etapas aceptadas/aprobadas/cerradas según la tabla; sus implementaciones viven en `src/worldsim/sim/`, `src/worldsim/server/` (runner, recovery, repository, persistence) y `src/worldsim/export/` (checkpoint, snapshot), con tests en `tests/`.
- **Etapa 4 (implementada y probada, aceptada y cerrada):**
  - Mecanismo de transiciones: `src/worldsim/server/transitions.py`.
  - Integración lifespan + WebSocket en `src/worldsim/server/app.py` (drenaje de transiciones activas al apagado).
  - Pruebas: `tests/test_pause_transitions.py` — 20 tests (18 numerados + 2 extra) en verde.
  - Regresiones verificadas en el cierre de la etapa: suites relacionadas 298 passed / 3 skipped; global 373 passed / 4 skipped.

## Qué queda pendiente

1. **Etapa 4 ya aceptada y cerrada** — ninguna acción pendiente de aceptación.
2. **Divergencia DEC19:** `tests/test_snapshot_perf.py:264` aún aserciona `máximo ≤ 10 ms`, más estricto que la revisión aprobada (máximo = métrica de diagnóstico sin límite absoluto). Requiere autorización de etapa para corregir el test; **no** se modificó en esta intervención. Detalle en DECISIONS.md (DEC19).
3. **Etapa 5:** implementada (DEC09 + DEC16) y **verificada realmente** (estáticos 25 passed; HTTP/WS conductuales 13 passed; multiplayer 6 passed; regresión 443 passed). Etapa ya aceptada y cerrada; su estado en la tabla se actualizó a "Cerrada".
4. **Etapa 6 / DEC17:** implementada (shutdown global integrado en el lifespan real, cierre ordenado de runners + persistencia, errores y cancelaciones manejados). 10 pruebas de shutdown ejecutadas realmente. Etapa ya aceptada y cerrada.
5. **DEC03, DEC09, DEC16:** pendiente de reconstrucción documental (sin referencias en el repo). DEC05, DEC08 y DEC15: detalle ya documentado (CONTRACTS.md §13, DECISIONS.md).

## Estado de F7 — Comunidad (roadmap funcional)

F7 se divide en subetapas. Este bloque refleja **únicamente** el estado documental: no declara funcionalidad implementada.

| Subetapa | Alcance | Estado | Implementado | Probado | Aceptado |
|---|---|---|---|---|---|
| **F7-A — Formalización e implementación de visibilidad (DEC20/DEC21)** | Registro de DEC20/DEC21, contrato de visibilidad (`CONTRACTS.md` §14), reglas de autorización (§14.3), representación pública acotada HTTP+WS (§14.4), compuerta de visibilidad en todas las rutas (§14.5), migración `visibility` + CHECK + fail-closed (`db.py`), creación autenticada, DELETE matriz, PUT visibility, WS compuerta + representación acotada + propietario con stream completo, identidad competitiva vinculada en puntos de atribución existentes, suite de pruebas 30/30 y regresión global sin fallos nuevos. | **Implementada y verificada** (2026-11-16: código en `src/worldsim/server/db.py` y `app.py`; `tests/test_visibility.py` 30/30; suites adaptadas Etapa 5/auth/server/multiplayer/league; evidencia de migración contra `worlds.db` real: solo columna `visibility` añadida, idempotente, 0 NULL/inválidos)  | Sí | Sí | **Sí** |
| **F7-B** | Galería pública | **Implementada y verificada** (F7-B-I1/I2/R2-A, 2026-11-16: `GET /api/worlds` paginado con cursor keyset, búsqueda, filtro por modo, modo propietario `mine=1`, proyección SQL sin `state_json`, pruebas 56/56 en `test_visibility.py`, correcciones I2: `openStream` adaptado a objeto paginado, validación de dominio del cursor inferior y superior (rechaza <= 0 y > 2^63-1))  | Sí | Sí | **Sí** |
| **F7-C** | Historias compartidas de evolución | Contrato corregido y resuelto arquitectónicamente (F7-C-R1-I, 2026-11-16: Arquitectura B — registro incremental persistente de acontecimientos + diario durable de operaciones + checkpoints para recuperación del motor; DEC-F7C-01…12 corregidas/Descartadas con trazabilidad; DEC-F7C-13…19 nuevas en DECISIONS.md; contrato HTTP, protocolo T1/T2, identidad `(world_id, operation_id, position)`, orden total `(operation_sequence, position)`, tablas `world_operations`/`world_events`, paginación con cursor sobre par de orden, cobertura `confirmed`/`potentially_incomplete`/`unknown`, restauración segura y eliminación en cascada en CONTRACTS.md §16; **F7-C-R1-J, 2026-11-16: cuatro precisiones contractuales — idempotencia externa `client_idempotency_key`, máquina de estados de operación y serialización estricta, paginación con `snapshot_high_watermark` independiente de `next_cursor`, recuperación determinista con escenarios A–J**; **F7-C-R1-K, 2026-11-16: corrección de consistencia final — asignador durable de secuencias (`next_operation_sequence` + lock de fila), ámbito único de idempotencia `(world_id, requesting_user_id, client_idempotency_key)`, `request_hash` canónico versionado, convención 0-based de `position` y ejemplos corregidos, continuidad explícita para `canceled`/`failed`, recuperación interrumpida idempotente G1–G7**; **F7-C-R1-L, 2026-11-16: cierre de continuidad, compatibilidad SQLite y exclusión de recuperación — cancelación segura con liberación atómica, resolución administrativa de `failed` con `operation_resolutions`, asignación de secuencias con `BEGIN IMMEDIATE`, fencing monotónico `recovery_generation` en T2, ejemplos integrados A/B/C**; **F7-C-R1-M, 2026-11-16: admisión de operaciones y estados recuperables — guarda T1 contra operaciones incompatibles (`pending`/`executing`/`blocked`/`failed`/`canceled`), tabla de estados que impiden reserva, comportamiento ante reintento idempotente bloqueado, lista positiva de estados recuperables (`pending`/`executing`), `blocked`/`failed`/`canceled`/`confirmed` excluidos, post-resolución de `failed` inalterable**; **F7-C-R1-N, 2026-11-16: separación estado histórico y continuidad operativa — columna `continuity_state` (`active`/`blocked`/`released`) en `world_operations`, regla T1 definitiva consulta `continuity_state` de la operación más alta, cancelación segura y resoluciones liberadoras actualizan `continuity_state='released'` atómicamente con discontinuidad, `failed`/`canceled` terminales nunca reabiertos, idempotencia preservada**; **F7-C-R1-O, 2026-11-16: cierre semántico de continuidad operativa — definición precisa de `active` (no implica autorización), tabla de combinaciones válidas/inválidas de `status`+`continuity_state`, regla T1 definitiva por combinación `(status, continuity_state)`, invariantes de secuencia/escritura, 8 recorridos obligatorios A–H**; **F7-C-R1-P, 2026-11-16: idempotencia ante estados terminales — regla única de idempotencia por clave externa, respuesta 200 con representación histórica en todos los estados, 409 solo para hash mismatch o admisión denegada, 8 recorridos obligatorios I–P**; **F7-C-I1-FIX, 2026-11-17: implementación corregida y verificada — todos los defectos de la auditoría V1 corregidos en `operation_service.py`, `runner.py`, `app.py`, `db.py`, `repository.py`; suite obligatoria F7-C (11 archivos / 185 pruebas) en verde; regresión global 686 passed / 1 skipped / 0 fallos. Estado: implementada y probada — pendiente de auditoría V2**)  | Sí | Sí | **Sí** |
| **F7-D — Desafíos con semillas comunes (Nivel 1 / I1)** | Desafíos, inscripción, resultados, procedencia durable e idempotencia de creación. Nivel 2 fuera del alcance aprobado. | **Implementada, probada y aceptada formalmente** (I1-D, 2026-11-25). | Sí | Sí | **Sí — aceptación formal del usuario (2026-11-25)** |
| **F7-E** | Identidad competitiva, destacados y ciclo de vida de mundos (F7-E.1 a F7-E.4; F7-E.5 como cierre documental). | **Implementada y cerrada documentalmente** dentro del alcance aprobado. | Sí | Evidencia focalizada registrada por subetapa; F7-E.3: 26 pruebas focalizadas (24 SQLite y 2 PostgreSQL) en ejecuciones separadas; F7-E.4: 19 passed, 64 deselected, 1 warning, 0 failed. No se declara regresión global limpia. | **Sí — aceptada definitivamente** (F7-E.1 a F7-E.4; cierre global DEC-F7E-02, 2026-11-24). |

- Especificación: `docs/architecture/DECISIONS.md` (DEC20, DEC21) y `docs/architecture/CONTRACTS.md` §14 (14.1–14.9).
- F7-A implementada y verificada (2026-11-16): migración, rutas, compuerta, representación acotada y WS en `src/worldsim/server/`; pruebas en `tests/test_visibility.py` (30) y suites adaptadas.
- F7-B implementada y verificada (2026-11-16): `GET /api/worlds` paginado con cursor keyset (`limit`+`cursor`), búsqueda por `name`, filtro por `mode`, modo propietario `mine=1`, proyección SQL explícita sin `state_json`, respuesta `{worlds, next_cursor}`, algoritmo `limit+1`, validación de dominio del cursor (rechaza <= 0 y > 2^63-1). Código en `src/worldsim/server/app.py` y `web/src/{App.jsx,components/StartScreen.jsx}`. Pruebas 56/56 en `tests/test_visibility.py`. Correcciones I2/R2-A: `openStream` adaptado a objeto paginado, validación de dominio del cursor inferior y superior. Regresión global: 497 passed / 1 skipped / 1 fallo preexistente (sin fallos nuevos). Build frontend no ejecutado (node_modules ausente).
- F7-C-R1-I (2026-11-16): resolución arquitectónica definitiva y corrección contractual de F7-C; Arquitectura B adoptada; DEC-F7C-01…12 corregidas/Descartadas con trazabilidad, DEC-F7C-13…19 nuevas en DECISIONS.md; CONTRACTS.md §16 reescrito (protocolo T1/T2, tablas `world_operations`/`world_events`, cobertura y restauración); **F7-C-I1 implementada y aceptada tras V5 (2026-11-17; regresión 696 passed / 1 skipped / 0 failed)**.
- F7-C-R1-J (2026-11-16): cierre de cuatro bloqueos técnicos pendientes de F7-C-R1-I — (1) identidad externa de idempotencia (`client_idempotency_key` con ámbito `(world_id, client_idempotency_key)` y `request_hash`; reintento sin ACK resuelto), (2) máquina de estados de operación (`pending`/`executing`/`confirmed`/`blocked`/`failed`/`canceled`) y serialización estricta por mundo (sin saltos, bloqueo en discontinuidad, metadatos en cobertura), (3) paginación estable con `snapshot_high_watermark` inmutable y `snapshot_token` firmado (high-water mark ≠ cursor de continuación; ejemplo 20 eventos / limit=10 verificado), (4) recuperación determinista con condiciones explícitas y tabla de 10 escenarios (A–J); CONTRACTS.md §16 ampliado (§§16.10–16.17); implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-K (2026-11-16): corrección de consistencia contractual final — (1) asignador durable de secuencias: columna `worlds.next_operation_sequence` + reserva atómica en T1 con lock de fila (`FOR UPDATE`); elimina `MAX+1`; (2) ámbito único de idempotencia: `(world_id, requesting_user_id, client_idempotency_key)`; `request_hash` canónico versionado (excluye metadatos de transporte); concurrencia serializada por restricción UNIQUE; (3) convención `position` 0-based en todo el contrato; ejemplos recalculados (E1=(21,0)…E20=(23,6); next_cursor=(22,2); high_watermark=(23,6)); discontinuidad usa `discontinuity_sequence` no posición ficticia; (4) continuidad explícita para `canceled`/`failed`: consumen secuencia, no se saltan, no se borran, cobertura expone `discontinuity_sequence` + `discontinuity_reason` + `last_confirmed_sequence`; (5) recuperación interrumpida idempotente: `recovery_attempt_id` persistido; sub-escenarios G1–G7 con resultados deterministas; nunca duplica eventos; operación `confirmed` nunca reejecuta. CONTRACTS.md §§16.2, 16.10–16.13, 16.15, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-L (2026-11-16): cierre de continuidad, compatibilidad SQLite y exclusión de recuperación — (1) cancelación segura: solo `pending → canceled` si se demuestra durablemente ausencia de ejecución/efectos; liberación del avance atómica con discontinuidad; `canceled` nunca se convierte en `confirmed`; (2) resolución administrativa de `failed`: tabla `operation_resolutions` con `confirmed_no_effects` / `continue_with_gap` / `remain_blocked`; autoridad administrativa, idempotencia, auditoría, atomicidad de liberación; `failed` permanece estado histórico terminal; (3) asignación de secuencias compatible con SQLite: `BEGIN IMMEDIATE` en T1, comprobación de idempotencia dentro de la transacción, manejo de contención (`SQLITE_BUSY`/`LOCKED`) con backoff limitado, sin `FOR UPDATE`; (4) exclusión durable y fencing de recuperación: `recovery_generation` monotónico, adquisición en transacción serializada, verificación de fencing dentro de T2, recuperador obsoleto no puede confirmar; (5) ejemplos integrados A (cancelación), B (resolución administrativa), C (dos recuperadores con fencing) y recorrido transversal actualizado. CONTRACTS.md §§16.2, 16.10, 16.11, 16.15, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-M (2026-11-16): admisión de operaciones y estados recuperables — (1) guarda T1: antes de reservar secuencia, consulta la operación más alta del mundo; si `status ∈ {pending,executing,blocked,failed,canceled}` → rechaza 409 (operación incompatible no resuelta); tabla de estados que impiden reserva; (2) reintento idempotente con misma clave mientras mundo bloqueado: recupera operación existente, no reserva nueva secuencia, no elude restricciones; (3) dos claves distintas concurrentes: serializadas por `BEGIN IMMEDIATE`, segunda rechaza 409 si hay operación incompatible; (4) lista positiva de estados recuperables: solo `pending` (si T1 confirmado y condiciones §16.14) y `executing` (solo vía protocolo recuperación + fencing); `blocked` no recuperable automáticamente (requiere desbloqueo explícito); `failed`/`canceled`/`confirmed` terminales, nunca admiten generación; (5) post-resolución: `failed` inalterable tras `confirmed_no_effects`/`continue_with_gap`/`remain_blocked`; discontinuidad en cobertura; CONTRACTS.md §§16.2, 16.10, 16.11, 16.14, 16.15, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-N (2026-11-16): separación estado histórico y continuidad operativa — (1) nueva columna `continuity_state` en `world_operations` (`active`/`blocked`/`released`) separa estado histórico (`status`) de continuidad operativa; (2) regla T1 definitiva: consulta `continuity_state` de la operación de mayor secuencia; admite si `confirmed` o `continuity_state='released'`; rechaza si `continuity_state='blocked'` o estados activos; (3) cancelación segura: en misma transacción, `status='canceled'`, `continuity_state='released'`, discontinuidad registrada; (4) resoluciones administrativas liberadoras (`confirmed_no_effects`, `continue_with_gap`): misma transacción registra resolución, discontinuidad, y actualiza `continuity_state='released'`; `remain_blocked` mantiene `blocked`; (5) `failed`/`canceled` terminales nunca reabiertos; reintentos idempotentes recuperan operación histórica, no crean nueva; nuevas claves admitidas solo si `continuity_state='released'`; atomicidad de cancelación/resolución con `BEGIN IMMEDIATE`; ejemplos A–H actualizados; CONTRACTS.md §§16.2, 16.10, 16.11, 16.15, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-O (2026-11-16): cierre semántico de continuidad operativa — (1) definición precisa: `active` = operación sin liberación terminal (no implica autorización); `blocked` = terminal sin liberación; `released` = terminal con liberación atómica; tabla de combinaciones válidas/inválidas de `status`+`continuity_state` con CHECK constraint; (2) regla T1 definitiva por combinación `(status, continuity_state)` con tabla de decisión explícita; (3) invariantes de secuencia/escritura: último punto de decisión, admisión solo tras `confirmed+active` o `failed/canceled+released`, cancelación/resolución atómica, serialización `BEGIN IMMEDIATE`, sin reutilización de secuencia, liberación no altera cobertura ni estado terminal; (4) 8 recorridos obligatorios A–H (admisión/rechazo por combinación, idempotencia, nueva clave post-liberación); CONTRACTS.md §§16.2, 16.10, 16.11, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- F7-C-R1-P (2026-11-16): cierre de idempotencia ante estados terminales — (1) regla única de idempotencia: una clave externa identifica siempre la misma operación para todos los estados; tabla unificada de respuesta idempotente (200 con representación histórica para todos los estados); (2) separación respuesta idempotente / admisión T1: búsqueda idempotente primero dentro de `BEGIN IMMEDIATE`, si existe devuelve identidad histórica sin nueva secuencia; si no existe, aplica regla T1 de admisión; (3) respuesta HTTP por estado: 200 con representación histórica para todos los estados (incluyendo terminales), 409 solo para hash mismatch o admisión T1 denegada; (4) 8 recorridos obligatorios I–P (reintento en cada estado: pending, executing, blocked, confirmed, canceled, failed; hash mismatch; concurrencia misma clave); CONTRACTS.md §§16.2, 16.11, 16.17 actualizados; implementación completada y aceptada (F7-C-I1, V5, 2026-11-17).
- **F7-C-I1-FIX (2026-11-17): implementación corregida y verificada de F7-C-I1 tras la auditoría V1.** Corregidos uno a uno todos los defectos de la V1 en siete bloques: T1/T2/delta (`src/worldsim/server/operation_service.py`: `BEGIN IMMEDIATE`, backoff limitado, `IntegrityError` → lookup del ganador, fencing `expected_generation` vs `recovery_generation` en transacción, delta 0-based, `_detach()` para objetos ORM entre `session.close()`); recuperación/fencing (recuperación ANTES de cualquier T1, restauración en sitio preservando `paused`, sin segundo tick sobre operación sin resolver); WorldRunner (`src/worldsim/server/runner.py`: `_tick_durable()` como único punto de integración durable desde `_run`, `ensure_baseline_checkpoint` antes del primer T1, fallo duradero → log + `paused=True`); estados terminales (reglas de continuidad y respuesta idempotente 200 en todos los estados); API (`src/worldsim/server/app.py`: endpoint de eventos con INNER JOIN a operaciones `confirmed`, filtro de reino vía `json_each`, `snapshot_token` HMAC (v1, TTL 300 s, huella del filtro; cualquier fallo → 400), cobertura calculada en vivo desde `world_operations`, allowlist); migraciones (`src/worldsim/server/db.py`: reparación de `next_operation_sequence` solo si NULL o ≤ MAX — contador, nunca renumeración; listener FK PRAGMA para cualquier motor; `server_default="1"` + `ALTER ... DEFAULT 1`); repositorios (`src/worldsim/server/repository.py`: `EventRepository`, `OperationRepository`, `get_last_confirmed_event` como origen de hwm). **Suite obligatoria F7-C: 11 archivos / 185 pruebas ejecutadas realmente y en verde** — `test_operation_service.py` (29), `test_operation_repository.py` (15), `test_event_repository.py` (11), `test_idempotency.py` (12), `test_cancellation.py` (13), `test_resolution.py` (13), `test_recovery_fencing.py` (20), `test_events_api.py` (30), `test_pagination_snapshot.py` (19), `test_schema_migrations.py` (10), `test_runner_integration.py` (13): recorridos A–P, inyección de fallos T1/T2, concurrencia, reintento post-commit/pre-ACK, recuperadores rivales, delta, rollback, migraciones, privacidad, cursor/hwm y ciclo integrado real SQLite + WorldRunner. **Regresión global: 686 passed / 1 skipped / 0 fallos** (mejor que las líneas base históricas 473/1/2 y 497/1/1; sin fallos nuevos). Fixture `f7c` añadido a `tests/conftest.py` (aditivo); `tests/test_recovery_coordinator.py` b_01/b_02 adaptados a motores `SimEngine` reales (F7-C serializa el motor en checkpoints; aserciones intactas); `tests/test_server.py` handshake WS con espera acotada de condición (las MISMAS aserciones, sin carreras). **Limitaciones:** divergencia DEC19 (`tests/test_snapshot_perf.py:264`) intacta y documentada (requiere autorización de etapa); inconsistencia `§16.17` (`next_cursor=(17,6)`) vs `§16.4` reportada sin modificar el contrato; paquete no instalable (`pip install -e .` falla en cffi) → `PYTHONPATH="src"`. **Ningún dato persistente del usuario alterado; DECISIONS.md intacto; sin commits.** Estado: **implementada y probada** — pendiente de auditoría V2.

- **F7-D-I1-FIX10-A (2026-11-18): cobertura contractual de la máquina de estados de resultados.**
  - **Inspección contractual:** DECISIONS.md DEC-F7D-18 (máquina del desafío), DEC-F7D-19 (estados y procedencia del resultado), DEC-F7D-20 (privacidad/autorización), DEC-F7D-22 (terminología) y CONTRACTS.md §17.3, §17.7, §17.9, §17.13, §17.14.
  - **Conclusión sobre `verified → invalidated`:** **no está autorizada directamente** por el contrato vigente; el único procedimiento que alcanza `invalidated` es disputa previa del participante + resolución administrativa (§17.7). No se implementa por conveniencia; documentado en CONTRACTS §17.14 y §17.7 y en DECISIONS DEC-F7D-19. Prueba: `test_verified_invalidated_requires_prior_dispute`.
  - **Secuencia `calculated → persisted → verified`:** implementada en `_complete_challenge` (`src/worldsim/server/challenge_service.py`) dentro de la única transacción de completitud (`running → completed`): escritura de `result_json` → `persisted`, comprobación de precondiciones + registro de la operación de procedencia `complete` → `verified`, durabilidad en el COMMIT. `result_verified` sincronizado en cada paso (matriz: calculated=0, persisted=0, verified=1, confirmed=1, disputed=0, invalidated=0).
  - **Defecto de backfill corregido (evidencia):** el inspector creado al inicio de `ensure_schema` reflejaba el esquema previo a los `ALTER TABLE`; `_ensure_challenge_participants_constraints` copiaba solo las columnas antiguas y **descartaba `result_status`/`public_alias` recién rellenados** durante la reconstrucción (medido: valores correctos antes de la reconstrucción, `NULL` después). Corrección mínima en `src/worldsim/server/db.py`: refresco del inspector tras los ALTER y lectura de columnas con `PRAGMA table_info` en la reconstrucción. **La causa raíz original del fallo de backfill no quedó aislada con certeza:** la reorganización de transacciones y el orden de migración corrigieron el fallo reproducido, pero el mecanismo original no se pudo demostrar; **no** se atribuye al caché del inspector (la reflexión cacheada no hace que una sentencia SQL textual ignore una columna existente).
  - **Pruebas ejecutadas realmente (2026-11-18):** `python -m pytest tests/test_f7d_state_machine.py -q` → **26 passed** (migración/backfill ×3, clasificación ×1, máquina de estados ×22); `python -m pytest tests/test_f7d_challenges.py tests/test_visibility.py -q` → **72 passed**; `python -m pytest tests/test_schema_migrations.py tests/test_repository.py -q` → **60 passed** (regresión de `ensure_schema`). No se ejecutó F7-C ni se tocó DEC19.
  - **Documentación:** CONTRACTS §17.14 (matriz de transiciones, semántica de `result_verified`, punto de persistencia/verificación, terminalidad de `invalidated`, conclusión `verified → invalidated`), §17.7 (alcance de la invalidación), §17.9 (endpoint `confirm`); DECISIONS DEC-F7D-19 (matriz y semántica + Estado). `record_challenge_operation` sigue siendo un no-op documentado (la procedencia durable de las operaciones de ámbito desafío es el cambio de estado atómico, conforme a §17.13; no existe tabla de log de operaciones de desafío) — **observación superada por F7-D-I1-FIX10-A-FINAL (2026-11-18): `record_challenge_operation` ya no es no-op; ver la entrada siguiente.**
  - **Fuera del alcance de FIX10-A (pendientes):** FIX10-B (rollback de reconstrucción SQLite con inyección de fallo), FIX10-C (pruebas de las cuatro métricas, ordenación/desempates y anonimización con aserciones explícitas), FIX10-D (documentación ampliada de alias/backfill/restricciones SQLite/privacidad). Nivel 1 de F7-D permanece **PARCIAL**.

- **F7-D-I1-FIX10-A-FINAL (2026-11-18): cierre de procedencia durable de operaciones de desafío.**
  - **Inspección contractual:** CONTRACTS §17.7 (resolución administrativa auditable: actor, fecha, identidad de operación, resultado, idempotencia), §17.13 (identidad de petición idempotente con ámbito `(challenge_id, requesting_user_id, client_idempotency_key)`; misma clave + mismo contenido → resultado original; misma clave + contenido distinto → conflicto 409), §17.9 (409 para conflicto de idempotencia), §17.14 (procedencia `complete`) y DECISIONS DEC-F7D-15/19. **Conclusión: el contrato sí exige un registro independiente** para la resolución auditable (§17.7) y para el ámbito de idempotencia (§17.13); el cambio de estado atómico por sí solo no aporta actor, identidad de operación, resultado ni fecha. `operation_resolutions` no corresponde a esta semántica (está ligada a `world_operations` con `world_id` + `operation_id` + `operation_sequence`, T1/T2) y reutilizarla implicaría reutilizar indebidamente la identidad/secuencia por mundo (DEC-F7D-15).
  - **Mecanismo implementado:** tabla propia `challenge_operations` (`ChallengeOperationRow` en `src/worldsim/server/db.py`; creada por `Base.metadata.create_all` en `ensure_schema`, sin ALTER): `challenge_id` FK, `operation`, `actor_user_id` FK (= `requesting_user_id` autenticado del ámbito de §17.13), `client_idempotency_key`, `request_hash`, `outcome`, `created_at` (UTC) y `UNIQUE (challenge_id, actor_user_id, client_idempotency_key)` = `uq_challenge_operation_idem`; sin `ON DELETE CASCADE`, sin columnas T1/T2, sin datos sensibles. `record_challenge_operation` (`src/worldsim/server/repository.py`) dejó de ser no-op: INSERT + `flush()` en la sesión del llamador **sin commit propio** (misma transacción que el cambio de estado), con dedupe defensivo (misma clave + mismo hash → sin duplicado; hash distinto → `IdempotencyConflict`). Los 12 call sites de `challenge_service.py` (los 11 existentes más `publish`, que no tenía registro) pasan `outcome`; `confirm`/`dispute`/`resolve` evalúan el ámbito de idempotencia **antes** de cualquier retorno temprano por estado mediante `_idempotent_operation_row` (hash distinto → `IdempotencyConflict`, no un `is_retry` silencioso). `app.py` mapea `IdempotencyConflict` → HTTP 409 (§17.9).
  - **Atomicidad:** estado y registro se confirman en el mismo COMMIT; un fallo antes del COMMIT produce rollback de ambos. Probado para confirm, dispute y resolve con `session.commit` inyectado que falla: sin cambio parcial de estado y sin registro huérfano (verificado desde una conexión nueva e independiente).
  - **Idempotencia:** reintento con misma clave + mismo hash → `is_retry=True`, exactamente 1 registro y estado intacto (confirm, dispute, resolve); misma clave + hash distinto → `IdempotencyConflict`, exactamente 1 registro y sin mutación de estado (confirm, dispute, resolve).
  - **Pruebas ejecutadas realmente (2026-11-18):** `python -m pytest tests/test_f7d_provenance.py -q` → **16 passed** (esquema/ámbito UNIQUE, registros de confirm/dispute/resolve leídos desde conexión nueva, atomicidad ×3, reintento sin duplicado ×3, conflicto 409 ×3, ciclo de vida create→publish→open→enroll→close→cancel, registro de `complete` sin reutilización T1/T2); `python -m pytest tests/test_f7d_state_machine.py -q` → **26 passed** (las 26 existentes, sin modificarse); `python -m pytest tests/test_f7d_challenges.py -q` → **16 passed**; `python -m pytest tests/test_visibility.py -q` → **56 passed**; `python -m pytest tests/test_schema_migrations.py tests/test_repository.py -q` → **60 passed**; regresión de `app.py` (`test_server`, `test_idempotency`, `test_auth`, `test_etapa5_http`, `test_resolution`) → **47 passed**. No se ejecutó F7-C ni se tocó DEC19.
  - **Documentación:** CONTRACTS §17.2 (tabla `challenge_operations`), §17.7 (mecanismo de auditoría y por qué no se reutiliza `operation_resolutions`), §17.13 (mecanismo implementado + Estado); DECISIONS DEC-F7D-19 (registro durable + Estado). **Supera la observación de FIX10-A de que `record_challenge_operation` era un no-op.**
  - **Residuales:** FIX10-B/C/D siguen pendientes (rollback de reconstrucción SQLite, pruebas de métricas/orden/desempates, anonimización con aserciones explícitas y documentación ampliada); Nivel 1 de F7-D permanece **PARCIAL** por esos pendientes. La idempotencia HTTP contractual está completada: los endpoints requieren `Idempotency-Key`, validan, computan hash canónico y comparan antes de retorno temprano.

## F7-D-I1-D — aceptación formal (2026-11-25)

**Estado: implementada, validada y aceptada formalmente por el usuario.** La auditoría técnica final emitió dictamen favorable para la idempotencia de creación de desafíos.

- **Validación específica:** 71 passed, 0 failed, 0 skipped.
- **Regresión ampliada seleccionada:** 146 passed, 0 failed, 0 skipped.
- **Cobertura revisada:** persistencia de la identidad de petición en `challenge_creation_requests`, hash canónico con `challenge_id=0`, reintentos con respuesta original, conflicto HTTP 409 ante reutilización de clave con payload distinto, independencia entre actores y concurrencia PostgreSQL.
- **Limitaciones conservadas:** `tests/test_f7d_constraints_atomicity.py` no pudo recopilarse por importar un helper obsoleto y quedó excluido; no se ejecutó la regresión global completa; no se ejecutaron migraciones sobre bases persistentes/de producción; no consta ejecución de CI para el commit final. Estas limitaciones no se contabilizan como pruebas aprobadas.
- **Evidencia:** `docs/implementation/reports/F7-D-ORM-I1-D-IMPLEMENTATION-2026-11-25.md`; commit de cierre publicado `3e15b64e2a8b0c77bab9d2d4723c79ef887a1584`.

La aceptación cierra **F7-D-I1 Nivel 1**. No autoriza F7-D Nivel 2 ni altera DEC19.


## Limitaciones conocidas del entorno

- **Dependencias instaladas para la verificación de la Etapa 5-R1:** `fastapi==0.141.1` y `httpx==0.28.1` (versiones pinneadas en `uv.lock`), instaladas con `pip install --user` porque el directorio `C:\Python312\Scripts` del Python de sistema no es escribible. `Pillow` sigue ausente. `ruff` ausente (sin lint disponible). No se modificó `uv.lock` ni `pyproject.toml`.
- **Pruebas que NO pudieron ejecutarse en este entorno** (fallan en importación/collection, no son defectos del código):
  - `tests/test_export.py` → 1 skip por `Pillow` ausente.
- **Pruebas que ahora SÍ se ejecutan** (antes skipeaban por falta de `fastapi`/`httpx`) y pasan:
  - `tests/test_multiplayer.py` (6 passed), `tests/test_etapa5_http.py` (13 passed), `tests/test_etapa5_static.py` (25 passed).
- **Nueva suite F7-A:** `tests/test_visibility.py` (30 passed, checklist §14.8 completa: migración ×7, matriz de autorización, allowlist exacta, gating HTTP, 404-before-409, lectura por solicitud, DELETE matriz, WS ×6, DEC21 ×4, fail-closed de lectura).
- **Skips globales del baseline (sin `server`):** 4 (1 PIL + 3 por DEC07). Con `server` instalado, el baseline previo era 373 passed / 4 skipped.
- **Incidentes pre-existing no relacionados con la Etapa 5** (no regresiones de DEC09/DEC15/DEC16):
  - `tests/test_server.py::test_server_ws_snapshot_handshake`: condición de carrera del test (lee `runner.speed` justo después de `send_json` sin esperar al bucle del handler); **corregida en F7-C-I1-FIX (2026-11-17)** con espera acotada de condición (≤2 s) antes de las MISMAS aserciones — los controles del endpoint se aplican ~0.3 s después (diagnóstico con script aislado, borrado tras usarlo).
  - `tests/test_snapshot_perf.py::test_dec19_capture_snapshot_full_budget`: divergencia DEC19 ya conocida y documentada (test aserta `máximo ≤ 10 ms`, más estricto que la revisión aprobada); fuera de alcance de esta etapa, no se modificó.
- Las verificaciones de integración FastAPI de la Etapa 4 (ruta WS + lifespan) fueron por `py_compile`, no por ejecución real con servidor.

## Estado actual y límites de alcance

- **F7-A, F7-B y F7-C-I1:** entregadas y verificadas conforme a sus respectivos registros; no se reabren sin evidencia concreta de defecto.
- **F7-D-I1 — Nivel 1:** implementada, probada y aceptada formalmente el 2026-11-25. La aceptación incluye I1-D y conserva las limitaciones de validación consignadas abajo y en el informe de implementación.
- **F7-D — Nivel 2:** expresamente fuera del alcance aprobado; no iniciado ni autorizado.
- **F7-E:** cerrada documentalmente y aceptada conforme a DEC-F7E-02 (2026-11-24).
- **F7-F:** no iniciada. Cualquier nueva etapa o ampliación requiere contrato y autorización independientes.

## Reglas de actualización

- Actualizar este archivo **al cerrar una etapa** (tras aceptación), nunca retroactivamente.
- **No** reescribir informes históricos de `docs/implementation/reports/`: son evidencia, no instrucciones.
- Nunca presentar una etapa como verificada si solo existe un informe de implementación.


## Reconciliación documental F7-E — 2026-11-24

Fuente de trabajo: rama `feature/evoworld-review`, HEAD auditado `6b3605d7c2d647bfddaa3c7755e808f85bbde5a7`. Esta actualización es documental y no modifica ni reabre etapas aceptadas.

| Subetapa | Estado registrado | Límite de lo que se afirma |
|---|---|---|
| F7-E.1 — destacados | Contrato aceptado | No se atribuye aquí implementación o verificación adicional que no esté respaldada por evidencia revisada en esta actualización. |
| F7-E.2-I — eliminación lógica | Implementada y aceptada; PR #3 fusionado | Preservar `deleted_at`, el comportamiento 404 para mundos eliminados, el filtrado de consultas normales y la retención protegida por `ON DELETE RESTRICT`. No reabrir. |
| F7-E.3 — autoridad y elegibilidad de destacados | Contrato aceptado | Se registra el contrato aceptado abajo. La auditoría de esta rama no encontró un artefacto documental ni evidencia suficiente en los archivos de código inspeccionados para declarar esta subetapa implementada. |
| F7-E.4 | Siguiente subetapa; alcance todavía no definido en el repositorio | No iniciar implementación hasta definir y aceptar su contrato. |

### Contrato aceptado de F7-E.3 que debe preservarse

1. Solo una cuenta con autoridad administrativa puede conceder o retirar un destacado.
2. Para ser elegible, el mundo debe ser público, tener `owner_user_id` no nulo, no estar eliminado y encontrarse en estado `running` o `paused`.
3. El checkpoint debe tener `is_valid` verdadero y superar la comprobación de checksum.
4. La evaluación de elegibilidad es no destructiva: no puede invocar `RecoveryManager.recover()` ni provocar recuperación, mutación o avance del mundo.
5. Retirar o dejar expirar un destacado no elimina su registro histórico.

### Reconciliación con F7-E-R0-DEF.IN.md

El documento R0 conserva una división preliminar F7-E.1–F7-E.6 y propuestas antiguas (por ejemplo, un booleano `highlighted`, criterios automáticos y exposición de destacados privados). Esas propuestas no prevalecen sobre las decisiones posteriores aceptadas. En particular:

- No usar la numeración ni las propuestas de R0 como autorización para cambiar contratos ya aceptados.
- No convertir un mundo privado en público por destacarlo; el contrato aceptado de F7-E.3 exige mundo público.
- No sustituir el historial de destacados por un booleano destructivo ni borrar historial al retirar/expirar.
- Mantener separadas las afirmaciones de contrato aceptado, implementación existente, pruebas ejecutadas y aceptación formal.

### Alcance de esta actualización

- Se actualiza el estado documental y se incorpora el contrato F7-E.3 para evitar que se pierda entre conversaciones.
- No se modifican código, modelos, migraciones, base de datos, pruebas, configuración ni documentos históricos R0.
- No se declara F7-E.4 diseñado ni autorizado para implementación.
- La definición de F7-E.4 deberá partir de los contratos vigentes y no reabrir F7-E.1 ni F7-E.2-I.

 
## F7-E.4 — Integración de destacados en la galería pública

**Estado: contrato definido y aprobado; implementación no iniciada / no verificada.**

DEC-F7E-01 y CONTRACTS.md §18 fijan el siguiente alcance:

- La galería pública incluye solo mundos públicos y no eliminados.
- La proyección pública añade únicamente is_highlighted, booleano derivado de un destacado activo y vigente; no se persisten atributos redundantes ni se exponen metadatos internos.
- Orden: is_highlighted DESC, id DESC. Cursor opaco, versionado y compuesto por la pareja (is_highlighted, id), vinculado al contexto normalizado mine, search, mode y limit; cambiar cualquiera de esos parámetros exige reiniciar la paginación.
- La concesión posterior a una expiración desactiva atómicamente el registro vencido anterior y conserva su fila histórica; GET sigue siendo read-only.
- La elegibilidad usa el checkpoint íntegro más reciente entre candidatos is_valid=true, verificado por SHA-256 sobre el payload sin mutaciones ni escrituras.
- Los cambios de destacados entre páginas se evalúan en cada consulta; no se garantiza snapshot ni ausencia de duplicados/saltos si el orden cambia durante la paginación.
- Se preservan privacidad DEC20/DEC21, permisos HTTP/WS, eliminación lógica F7-E.2-I, historial F7-E.1 y autoridad/elegibilidad F7-E.3. Destacar nunca hace público un mundo privado.
- No incluye rankings globales.

**Resolución de auditoría técnica (2026-11-24):** H1, H2 y H3 quedan resueltos en DEC-F7E-01 y CONTRACTS.md §18.4. La implementación y las pruebas siguen pendientes; esta actualización es exclusivamente contractual/documental.

**Criterios de aceptación:** privacidad de la galería; booleano público estricto; cálculo de vigencia; orden y cursor compuestos; rechazo 400 de cursores inválidos/incompatibles; reinicio al cambiar filtros; exclusión de eliminados; retención histórica; permisos HTTP/WS sin ampliación; preservación de F7-E.3.

Esta actualización define el contrato. No acredita implementación, pruebas ni aceptación de la etapa implementada. No modifica código, pruebas, migraciones, base de datos ni documentos históricos R0.


### Cierre F7-E — 2026-11-24

F7-E queda cerrada documentalmente. F7-E.1 (modelo e historial de destacados), F7-E.2-I (eliminación lógica), F7-E.3 (autoridad y elegibilidad administrativa) y F7-E.4 (integración en galería pública) permanecen aceptadas; F7-E.5 no introduce funcionalidad adicional y se limita al cierre documental. La aceptación no afirma que la regresión global esté limpia: se conservan explícitamente los límites y resultados de validación consignados en los informes de cada subetapa. No quedan tareas funcionales pendientes dentro del alcance F7-E aprobado. Cualquier ampliación futura —incluidos rankings globales, F7-D Nivel 2, filtros de destacados, restauración o purga— requiere autorización y contrato independientes.

## Reconciliación vigente — 2026-11-28

Este bloque prevalece sobre los resúmenes históricos anteriores cuando exista contradicción de estado. Los informes históricos no se reescriben.

- **F7-D Nivel 1:** aceptado formalmente el 2026-11-25. Nivel 2 permanece fuera de alcance.
- **F7-E:** cerrada y aceptada definitivamente el 2026-11-24 dentro del alcance aprobado.
- **F7-F R0:** contrato aceptado el 2026-11-27.
- **F7-F I1:** diseño técnico auditado y aceptado formalmente el 2026-11-27. `F7-F-I1-TECHNICAL-DESIGN.md` refleja ahora esa aceptación.
- **F7-F I2:** existen en `app.py` los endpoints `progress`, `map-size` y `land`, con cursor firmado y exclusiones de privacidad/eliminación/desafíos. La implementación todavía no se declara aceptada: su regresión completa está en verificación en GitHub Actions.

### Trabajo de fiabilidad en curso

Rama aislada: `work/solo-world-reliability-2026-11-28`.

- La creación de un mundo persiste su checkpoint inicial `pre_tick` dentro de la misma transacción que inserta `WorldRow`; se añadieron pruebas de recuperación inmediata y rollback ante fallo del checkpoint.
- `ensure_schema()` recibió migraciones aditivas explícitas para columnas de `WorldRow` que `Base.metadata.create_all()` no agrega a tablas existentes. Se preserva la visibilidad pública de filas preexistentes y la privacidad por defecto de filas nuevas; los estados anteriores se clasifican como `legacy`.
- Se añadió CI de GitHub Actions para ejecutar la suite completa en pushes y pull requests.
- Las ejecuciones de CI expusieron y permitieron corregir regresiones de migración, fixtures obsoletos, entidades ORM expiradas y canonicalización de cursores. La última suite funcional bloqueante `46199142876` terminó con **926 passed, 14 skipped, 1 deselected, 0 failed** (141.42 s). El único test deseleccionado es `test_dec19_capture_snapshot_full_budget`, que se ejecuta aparte como diagnóstico no bloqueante para preservar DEC19. Ese diagnóstico observó mediana 2.480 ms, P95 2.715 ms y máximo 11.738 ms, con una colección Gen2 de 9.284 ms; por eso DEC19 sigue sin demostrar el presupuesto máximo de 10 ms. Queda una `StarletteDeprecationWarning` por `httpx` en `TestClient`. CI usa `actions/checkout@v5`, `actions/setup-python@v6` y `pytest -rxX`.

### F7-G.1 — reloj global durable: validación inicial (2026-11-29)

- **Implementado:** tablas `simulation_clock`, `simulation_clock_ticks`, `simulation_clock_changes`; inicialización idempotente; servicio de lease/fencing; emisión por lotes de ticks vencidos; cambio administrativo de cadencia con conservación de la próxima frontera.
- **Probado en GitHub Actions:** commit `4b6001b`; workflows push `46208398227` y pull request `46208405151`, ambos `success`. Suite funcional: **935 passed, 15 skipped, 1 deselected**. Integración PostgreSQL 16: **1 passed**. La prueba PostgreSQL ejecutó cuatro inicializaciones concurrentes, ocho sesiones independientes en competencia por el lease, ticks contiguos, cambio de cadencia, expiración/reemplazo de lease, fencing de líder obsoleto y reinicialización idempotente. La prueba SQLite correspondiente también pasa.
- **Hardening adicional en curso:** se detectó y corrigió en el código una ventana de expiración durante la emisión: issue_due_ticks vuelve a validar el lease con hora DB inmediatamente antes del COMMIT y revierte la tanda si expiró. Se añadió test_lease_expiring_during_tick_issuance_rolls_back; el CI de este cambio está pendiente.
- **No aceptado todavía:** cobertura incompleta frente a todos los criterios de F7-G.1; faltan, entre otros, pruebas explícitas de rollback, backlog de más de un lote, dos emisores concurrentes, carrera de expiración durante cálculo/T2, mutación obsoleta durante T2 y matriz completa de migración con datos preexistentes en PostgreSQL. No iniciar G.2 ni activar el scheduler hasta cerrar esas brechas y revisar el contrato.
- **DEC19:** diagnóstico no bloqueante del mismo CI: mediana 3.426 ms, P95 5.063 ms, máximo 11.435 ms; la muestra máxima coincidió con GC Gen2 de 8.240 ms. El máximo de 10 ms no está demostrado. No se modificó el contrato ni el código de checkpoints.
- **Informe:** `docs/implementation/F7-G.1-POSTGRESQL-VALIDATION-2026-11-29.md`.

### Objetivo individual y limitaciones pendientes

- Un `WorldRunner` ya puede avanzar sin suscriptores WebSocket una vez que el mundo está en ejecución; el stream no es el reloj de simulación.
- **No está implementado el catch-up del tiempo real transcurrido durante una caída del servidor.** La recuperación restaura el último checkpoint válido, pero no reproduce automáticamente el tiempo perdido.
- La velocidad (`WorldRunner.speed`) es actualmente operativa/en memoria y no queda persistida como configuración durable del mundo.
- No existe todavía un límite contractual de 2–3 mundos por propietario. No se impondrá un límite numérico sin definir y probar la política de producto.
- El catch-up, la persistencia de velocidad y el límite por propietario requieren un diseño separado que preserve T1/T2, determinismo, fencing y recuperación. No se deben simular con ticks desde WebSocket ni alterar los contratos DEC01/DEC09/DEC19.

Esta reconciliación no declara aceptación de F7-F I2 ni de la rama de fiabilidad. La aceptación dependerá de pruebas ejecutadas, revisión del diff y evidencia de recuperación.



## Actualización autoritativa F7-G.1 — 2026-11-29

Esta actualización prevalece sobre las notas provisionales anteriores de F7-G.1 dentro de este archivo.

- HEAD de evidencia: `48e9952318b4ac4908867bc61e28090c82217f40`.
- GitHub Actions [run 46209755492](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46209755492): job `success`.
- Suite funcional: **938 passed, 15 skipped, 1 deselected, 1 warning**.
- PostgreSQL 16: **1 passed**.
- Cobertura confirmada: expiración del lease durante emisión con revalidación justo antes de COMMIT y rollback; rollback ante fallo de COMMIT; backlog de 501 ticks procesado en dos lotes sin saltos; emisores concurrentes PostgreSQL sin duplicados.
- DEC19: mediana **2.897 ms**, P95 **2.973 ms**, máximo **10.615 ms**; la muestra máxima coincidió con GC Gen2 **8.038 ms**. Su paso diagnóstico es no bloqueante; el máximo de 10 ms sigue sin demostrarse y no se debilitó el test.

**Estado:** F7-G.1 parcialmente implementada y probada; **no aceptada**. Pendiente: migración desde esquemas previos con datos reales de SQLite y PostgreSQL; retroceso/salto del reloj DB; reinicio con backlog y preservación de fase; revisión independiente de transacciones/leases; prueba multi-proceso/multi-host; y el fencing global en T2 durante cálculo del motor, que pertenece a la integración G.2. El scheduler permanece desactivado y G.2 no está autorizado por el estado técnico actual hasta cerrar G.1.



### Precisión adicional de evidencia F7-G.1 — 2026-11-29

La inspección directa de los tests de HEAD confirma cobertura que debe contarse como probada:
- Migración legacy focalizada SQLite: `test_legacy_sqlite_world_rows_survive_clock_and_additive_migration`.
- Migración legacy focalizada PostgreSQL 16: `test_postgresql_legacy_world_rows_survive_additive_migration`.
- Retroceso y salto de hora DB simulados en SQLite: `test_backward_then_forward_database_clock_preserves_and_drains_boundaries`.

Estas pruebas preservan una fila de mundo legacy y comprueban las columnas nuevas/singleton; no sustituyen una migración de copia completa de producción ni todas las variantes históricas. El test de reloj simula el proveedor de hora y no es una prueba física ni una matriz PostgreSQL. Pendiente: reinicio con backlog/fase, ampliar matrices históricas y de reloj en PostgreSQL, revisión independiente de transacciones/leases, ensayo multi-host y fencing global T2 (G.2). G.1 continúa no aceptada.
