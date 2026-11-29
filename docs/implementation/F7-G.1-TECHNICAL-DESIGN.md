# F7-G.1 — Diseño técnico del reloj global durable

**Estado:** diseño técnico implementado parcialmente y validado en CI sobre SQLite y PostgreSQL 16; aceptación formal de G.1 pendiente.  
**Fecha:** 2026-11-28  
**Rama:** `work/solo-world-reliability-2026-11-28`  
**Contrato:** `F7-G-R0-DEF.IN.md`  
**Auditoría:** `reports/F7-G.0-AUDIT-2026-11-28.md`

## 1. Objetivo y límites

Definir una única autoridad temporal durable que emita ticks globales, conserve cada frontera temporal durante reinicios y permita ajustar administrativamente la cadencia sin borrar, fusionar, duplicar ni reordenar ticks.

Este documento define F7-G.1. La implementación inicial de esquema, singleton, lease, emisión de ticks y cambio de cadencia está en `db.py` y `global_clock.py`. La cobertura inicial de ambos dialectos está en `tests/test_global_clock.py` y `tests/test_global_clock_postgres.py`; los resultados verificables se registran en `F7-G.1-POSTGRESQL-VALIDATION-2026-11-29.md`. No implementa el scheduler por mundo, la incorporación/cursor por mundo, el catch-up ni los endpoints administrativos. Esos trabajos pertenecen a G.2–G.6.

Decisiones de producto vinculantes:
- 60 segundos reales por tick global como valor inicial.
- Cada tick representa exactamente un mes simulado para cada mundo que ya esté incorporado.
- Un reloj global común; calendarios internos independientes.
- Los mundos no se pausan y evolucionan sin conexión del propietario.
- El atraso se conserva íntegro; nunca se descartan ni fusionan meses.
- La cadencia puede cambiarla un administrador y el cambio debe quedar durable y auditable.

## 2. Hallazgos del código que condicionan el diseño

1. La base soporta SQLite por defecto y PostgreSQL mediante `WORLDSIM_DB`. `ensure_schema()` ejecuta migraciones explícitas y serializa su DDL con `BEGIN IMMEDIATE` en SQLite y advisory transaction lock en PostgreSQL.
2. `WorldRunner._run()` todavía posee un bucle local, con `PUSH_INTERVAL = 0.5`, `speed` y lógica de pausa. No puede seguir siendo la autoridad del tiempo simulado.
3. F7-C reserva operaciones mediante T1 y confirma checkpoint + eventos + operación en T2. `OperationParams` aún no contiene identidad de tick global.
4. El fencing `recovery_generation` de F7-C protege la recuperación de una operación de mundo; no sustituye el fencing de liderazgo del reloj global.
5. `RecoveryCoordinator` posee el ciclo de startup/shutdown y debe integrar el nuevo coordinador sin romper DEC01/DEC05/DEC17/DEC18.
6. El registro de runners es local al proceso. No puede arbitrar liderazgo entre procesos.

## 3. Fuente temporal y representación

### 3.1 Fuente de verdad: reloj de la base de datos

La hora de la aplicación/host no decide vencimientos ni expiración de leases. El coordinador consulta la hora UTC de la misma base de datos que guarda el reloj.

- PostgreSQL: usar `clock_timestamp()` (no `CURRENT_TIMESTAMP` para validar expiración dentro de transacciones largas).
- SQLite: usar la función de hora UTC de SQLite, con precisión subsegundo suficiente para leases y pruebas.
- Convertir la lectura a epoch UTC en microsegundos y persistir las fronteras como enteros `BIGINT`.

No usar hora local, zona horaria del usuario, DST ni relojes monotónicos de proceso como estado durable. POSIX/UTC no modela segundos intercalares; DST no altera el intervalo.

El reloj de base de datos tampoco es físicamente monotónico. La protección es lógica:
- Si la hora retrocede, `next_tick_at_us` no retrocede y no se emiten ticks duplicados; la siguiente frontera puede demorarse hasta que la hora vuelva a alcanzarla.
- Si la hora salta hacia delante, todas las fronteras vencidas siguen debiendo emitirse, en orden, como backlog.
- Nunca recalcular la época desde la hora de arranque de un proceso.

### 3.2 Precisión

`interval_seconds` es un entero positivo. Las fronteras se calculan en microsegundos enteros. La primera frontera se fija una sola vez al inicializar el reloj: `epoch_at_us + 60_000_000`. Al inicio, `interval_seconds` y `next_tick_interval_seconds` valen 60. No se emite un tick inmediato al crear la fila inicial.

## 4. Modelo durable propuesto

Se requieren tres tablas aditivas. Los nombres son propuestos; deben contrastarse con el inventario completo de nombres y convenciones antes de implementar.

### 4.1 `simulation_clock` — singleton

Una sola fila, identificador fijo `id = 1`.

| Campo | Tipo lógico | Regla |
|---|---|---|
| `id` | INTEGER PK | CHECK id = 1 |
| `epoch_at_us` | BIGINT | Época UTC inmutable |
| `interval_seconds` | INTEGER | Cadencia configurada para las fronteras posteriores a la próxima; positiva |
| `next_tick_at_us` | BIGINT | Próxima frontera aún no emitida; se conserva aunque cambie la cadencia |
| `next_tick_interval_seconds` | INTEGER | Intervalo que originó `next_tick_at_us`; permite conservar/auditar la próxima frontera ya programada |
| `last_issued_sequence` | BIGINT | Último número global emitido; inicia en 0 |
| `lease_owner` | UUID/string | Identidad aleatoria de la instancia líder |
| `lease_until_us` | BIGINT nullable | Expiración según hora de DB |
| `fencing_token` | BIGINT | Monótono; nunca se reinicia ni decrementa |
| `updated_at_us` | BIGINT | Última mutación durable |

La fila singleton se crea idempotentemente durante la migración/inicialización explícita. Dos arranques concurrentes no pueden crear dos épocas ni reiniciar secuencia/cadencia. Si la fila existe, la migración no la reescribe ni reinicia sus valores.

### 4.2 `simulation_clock_ticks` — registro inmutable de fronteras

| Campo | Tipo lógico | Regla |
|---|---|---|
| `sequence` | BIGINT PK | Secuencia global, inicia en 1 y es contigua |
| `scheduled_at_us` | BIGINT UNIQUE | Frontera UTC exacta |
| `issued_at_us` | BIGINT | Hora DB en la que se materializó |
| `schedule_interval_seconds` | INTEGER | Intervalo que produjo esa frontera |

Las filas son inmutables: no se editan ni eliminan. No contienen estado de procesamiento por mundo; ese cursor pertenece a G.2. Un tick emitido no significa que todos los mundos ya lo hayan procesado.

La secuencia global es la identidad lógica del tick. No usar timestamps formateados ni el mes interno de un mundo como identidad.

### 4.3 `simulation_clock_changes` — historial administrativo

| Campo | Tipo lógico | Regla |
|---|---|---|
| `id` | PK | Identidad del cambio |
| `admin_user_id` | FK users | Administrador autenticado |
| `requested_at_us` | BIGINT | Hora DB de solicitud |
| `old_interval_seconds` | INTEGER | Valor anterior |
| `new_interval_seconds` | INTEGER | Valor solicitado |
| `effective_after_sequence` | BIGINT | Tick que conserva la frontera anterior |
| `effective_at_us` | BIGINT | Frontera desde la que rige el nuevo intervalo |
| `reason` | TEXT | Motivo obligatorio |

Historial append-only: no se modifica ni elimina. La operación de cambio, la actualización del singleton y la inserción del historial deben confirmarse en una única transacción.

## 5. Emisión de ticks vencidos

El coordinador materializa ticks; no ejecuta motores dentro de la transacción del reloj.

Algoritmo transaccional:
1. Abrir transacción de escritura serializada y validar el fencing token/lease vigente.
2. Leer hora UTC de la base de datos.
3. Mientras `next_tick_at_us <= db_now_us` y quede presupuesto para este lote:
   - asignar `sequence = last_issued_sequence + 1`;
   - insertar una fila inmutable en `simulation_clock_ticks` con `next_tick_at_us` y `next_tick_interval_seconds`;
   - incrementar `last_issued_sequence`;
   - avanzar `next_tick_at_us += interval_seconds * 1_000_000`;
   - asignar `next_tick_interval_seconds = interval_seconds` para la nueva frontera.
4. Confirmar inserciones y actualización del singleton juntas.
5. Si siguen existiendo fronteras vencidas, repetir en otra transacción. El límite por lote solo limita tiempo de bloqueo/CPU; no descarta el resto del backlog.

No usar `now + interval` en cada iteración: eso desplazaría la fase del reloj después de cada demora y perdería las fronteras originales. Cada nueva frontera se deriva de la frontera programada anterior.

Un fallo/rollback no consume secuencia: o se insertan todas las filas del lote y se actualiza el singleton, o no se publica ninguna.

## 6. Semántica exacta del cambio de cadencia

La solicitud administrativa se serializa con el emisor del reloj mediante la misma fila singleton y transacción de escritura.

1. Validar administrador, valor entero positivo y motivo no vacío.
2. Leer hora DB y verificar que todas las fronteras vencidas bajo la cadencia anterior ya fueron materializadas (`next_tick_at_us > db_now_us`). Si aún hay fronteras vencidas sin emitir, no aplicar el cambio; devolver un conflicto reintentable y dejar intacta la configuración. El emisor debe terminar de materializarlas primero.
3. Conservar la próxima frontera ya programada: el siguiente tick global mantiene su instante original y su secuencia esperada.
4. Registrar `effective_after_sequence = last_issued_sequence + 1`; ese próximo tick conserva la frontera y `next_tick_interval_seconds` del calendario anterior.
5. Actualizar `interval_seconds` al nuevo valor, sin modificar `next_tick_at_us` ni `next_tick_interval_seconds`. `effective_at_us` será exactamente `next_tick_at_us`: la frontera conservada, después de la cual el nuevo intervalo rige para el siguiente tick.
6. Guardar el registro de auditoría en la misma transacción. Al emitir el tick conservado, la siguiente frontera será `scheduled_at_us + interval_seconds` (el nuevo valor), y desde entonces `next_tick_interval_seconds` pasa al nuevo valor.

Consecuencias:
- Un cambio no altera ningún tick emitido ni una frontera ya vencida.
- Un tick ya programado no se adelanta ni retrasa retroactivamente ni se etiqueta con un intervalo distinto al que lo originó.
- No se pierde tiempo acumulado: el cambio entra en vigor después de la próxima frontera ya programada.
- El backlog de ticks ya emitidos se procesa íntegramente aunque se cambie la cadencia futura.
- Dos cambios concurrentes quedan serializados y cada uno registra el intervalo anterior real.
- No se aceptan escrituras directas a la tabla para saltarse autenticación, auditoría o la frontera efectiva.

Los límites operativos mínimo/máximo del intervalo deben fijarse con pruebas de capacidad de G.6; no se inventa aquí un rango arbitrario sin medición. La base sí exige entero positivo y el endpoint futuro debe rechazar booleanos, floats, strings ambiguos, cero y negativos.

## 7. Lease y fencing del coordinador

El reloj tiene un único líder lógico, aunque existan varios procesos de aplicación.

### 7.1 Adquisición

- Cada proceso genera un `lease_owner` aleatorio distinto por ejecución.
- La adquisición es una actualización condicional y atómica: solo se obtiene si no hay lease vigente o expiró según la hora DB.
- Una adquisición por un nuevo dueño incrementa `fencing_token` en la misma transacción.
- Renovar el lease del mismo dueño conserva el token.
- El lease tiene duración y margen de renovación configurados; el valor se determina mediante pruebas de latencia/pausas, no mediante el intervalo de simulación.
- La liberación solo es válida si coinciden owner y token actuales.

SQLite usa `BEGIN IMMEDIATE` como F7-C; PostgreSQL usa actualización condicional de fila/row lock transaccional. No confiar en `asyncio.Lock`, variables globales ni afinidad de proceso.

### 7.2 Regla de fencing

Toda mutación del reloj requiere `lease_owner`, `fencing_token` coincidente y lease no expirado según hora DB, comprobados dentro de la transacción que muta.

El token nunca se recicla. Si un proceso antiguo despierta después de perder el lease, no puede emitir ticks ni confirmar trabajo como líder. La transacción que materializa una tanda debe volver a leer la hora de DB y validar owner, token y expiración inmediatamente antes del COMMIT; mantener el row lock evita una toma de control concurrente, pero no extiende la vigencia temporal del lease. Si expiró durante la preparación, toda la tanda se revierte.

**Integración obligatoria posterior:** G.2 debe propagar la identidad del tick global y el token de fencing a T1/T2. T2 debe comprobar en su propia transacción tanto el `recovery_generation` F7-C como el fencing global vigente. Son dos protecciones distintas y ambas se conservan. No basta con comprobar el lease al iniciar el trabajo: podría expirar mientras el motor calcula.

Si el token global ya no es vigente, el resultado calculado por el proceso obsoleto no se confirma; el motor se reconstruye desde el último checkpoint y el nuevo líder recupera/reintenta la misma operación durable.

## 8. Compatibilidad de motores de base de datos

- SQLite es válido para una instancia o varios procesos coordinados sobre el mismo archivo en un filesystem local compatible con sus locks. No se considera una base compartida multi-host sobre NFS u otro filesystem no garantizado.
- PostgreSQL permite instancias de aplicación en varios hosts y usa la misma base como autoridad de reloj y exclusión.
- Los dos dialectos deben implementar las mismas invariantes mediante adaptadores específicos de hora y adquisición de lease.
- No introducir un tercer dialecto implícitamente: el código actual solo hace migración aditiva explícita para SQLite/PostgreSQL; otros dialectos no pueden declararse soportados por este diseño sin migraciones y pruebas propias.

## 9. Integración con startup y shutdown

- `ensure_schema()` continúa siendo explícito antes de cualquier recuperación (DEC02).
- El reloj se inicializa/valida antes de activar el scheduler.
- `RecoveryCoordinator` conserva la autoridad de startup/shutdown (DEC01/DEC17). El líder no inicia trabajo antes de completar recuperación y validar su lease.
- El scheduler se detiene primero durante shutdown: no admite nuevos ticks ni trabajo; libera el lease solo después de drenar sus operaciones en curso o deja que expire si el cierre no puede demostrar liberación segura.
- No cambiar la semántica de cierre terminal de `WorldRunner` (DEC18).
- Crear un mundo no debe iniciar otro reloj ni modificar la época global; su frontera de incorporación se define en G.2.
- La creación de mundo y el WebSocket no son fuentes de ticks.

## 10. Pruebas obligatorias de G.1

### Esquema y migración
1. Base nueva crea una única fila de reloj con ambos intervalos en 60, secuencia 0 y primera frontera a +60 segundos.
2. Repetir `ensure_schema()` conserva exactamente época, intervalo, próxima frontera, secuencia, historial y fencing.
3. Dos inicializaciones concurrentes no crean dos filas ni reinician la existente.
4. Migración sobre SQLite y PostgreSQL preserva todas las tablas/filas preexistentes; no modifica `worlds`, checkpoints ni contratos F7-C.

### Tiempo y emisión
5. Antes de la primera frontera no se emite tick.
6. En la frontera exacta se emite uno.
7. Varios intervalos vencidos generan secuencias contiguas y timestamps programados exactos.
8. Un lote limitado deja el resto pendiente y el siguiente lote continúa sin huecos.
9. Rollback no consume secuencia ni deja ticks parciales.
10. Reinicio conserva fase y materializa el backlog íntegro.
11. Salto hacia delante genera todos los ticks vencidos; retroceso no duplica ni rebobina.
12. Dos emisores concurrentes no emiten dos veces la misma frontera.

### Lease y fencing
13. Solo un proceso adquiere un lease vigente.
14. Lease expirado puede ser adquirido por otro proceso e incrementa fencing.
15. Renovación válida conserva token; renovación/release de token obsoleto falla.
16. Proceso antiguo no puede emitir después de perder lease.
17. Prueba de carrera: lease expira durante cálculo y el T2 obsoleto no confirma.

### Cadencia administrativa
18. Cambio conserva la próxima frontera y su intervalo de origen; el nuevo intervalo rige desde la frontera siguiente.
19. Cambio con fronteras vencidas todavía no materializadas se rechaza sin mutaciones.
20. Cambios concurrentes se serializan; historial conserva actor, valores y frontera efectiva.
21. Usuario no administrador recibe 403; anónimo recibe 401; motivo/intervalo inválidos reciben 400.
22. No se pueden editar/eliminar registros históricos mediante la API.

Las pruebas de concurrencia deben ejecutarse con sesiones/conexiones independientes. La matriz de integración debe cubrir SQLite y PostgreSQL; no simular exclusión entre procesos con un único `asyncio.Lock`. La cobertura implementada actualmente es parcial: no sustituye todos los casos enumerados en esta sección.

## 10.1 Evidencia ejecutada en CI (2026-11-29)

- Commit validado: `4b6001b` (SHA completo registrado en GitHub).
- GitHub Actions push: run `46208398227`, job `141176304991`, conclusión `success`.
- GitHub Actions pull request: run `46208405151`, job `141176314433`, conclusión `success`.
- Suite funcional: **935 passed, 15 skipped, 1 deselected**.
- Integración PostgreSQL 16: **1 passed** en `tests/test_global_clock_postgres.py`. El test cubre cuatro inicializaciones concurrentes del esquema, ocho sesiones independientes compitiendo por el lease, emisión de tres ticks vencidos, cambio de cadencia conservando la próxima frontera, adquisición tras expiración con incremento de fencing, rechazo del líder obsoleto y reinicialización idempotente.
- La prueba SQLite de ocho sesiones independientes compitiendo por un lease está incluida en la suite funcional.
- El test PostgreSQL usa una base efímera del servicio CI. No acredita migración de datos de producción ni pruebas multi-host reales.
- El diagnóstico DEC19 no bloqueante falló su aserción de máximo: mediana **3.426 ms**, P95 **5.063 ms**, máximo **11.435 ms**; la muestra máxima coincidió con una colección Gen2 de **8.240 ms**. No se modificó checkpoint.py ni se relajó el test. El máximo contractual de 10 ms sigue sin demostrarse.
- Warning de regresión: StarletteDeprecationWarning deprecación relacionada con httpx/TestClient; no bloqueó la suite.

## 11. Criterios de aceptación de G.1

G.1 no se acepta hasta demostrar:
- singleton y migración aditiva, idempotente y segura;
- secuencia global contigua y fronteras UTC inmutables;
- materialización completa y recuperable del backlog;
- cadencia inicial 60 segundos y cambio administrativo con frontera efectiva inequívoca;
- lease durable con fencing real entre procesos;
- mutaciones rechazadas para líderes obsoletos;
- suite de pruebas de la sección 10 verde en los dialectos soportados;
- documentación de despliegue y de límites de SQLite/PostgreSQL;
- revisión de que no se debilitó DEC01/DEC02/DEC05/DEC09/DEC12/DEC14/DEC17/DEC18 ni F7-C.

## 12. Fuera de alcance explícito

- Cursor de tick por mundo y frontera de incorporación (G.2).
- Scheduler justo y ejecución de ticks por mundo (G.3).
- Catch-up del motor y efectos mensuales (G.4).
- Migración de mundos históricos `paused`/`legacy` y retirada de controles (G.5).
- Endpoint/UI administrativa final, salvo la semántica y pruebas de autorización que deberá cumplir.
- Cambios al formato de checkpoints, RNG o motor de simulación.
- Cambios a rankings, desafíos, historias o privacidad.

**Conclusión:** el reloj global es una secuencia durable de fronteras UTC, no un temporizador en memoria. El intervalo inicial es 60 segundos; la fase y la secuencia sobreviven reinicios; los cambios administrativos se aplican en una frontera futura definida; y un lease con fencing impide que dos procesos actúen como autoridad simultáneamente.



## 13. Estado actualizado tras hardening y CI (2026-11-29)

Esta sección prevalece sobre cualquier estado provisional anterior de las secciones 10–11 y de los informes enlazados.

CI sobre HEAD `48e9952318b4ac4908867bc61e28090c82217f40`, run [46209755492](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46209755492), job `141180590080`:
- Suite funcional: **938 passed, 15 skipped, 1 deselected, 1 warning** (148.38 s).
- PostgreSQL 16: **1 passed** (0.60 s).
- El job terminó `success`. DEC19 se ejecutó como diagnóstico separado con `continue-on-error`; su aserción de máximo falló y no debe interpretarse como aprobada.

Hardening ahora cubierto por pruebas:
- Revalidación de owner, fencing token y expiración del lease con hora DB inmediatamente antes de COMMIT; la tanda se revierte si el lease expira durante la emisión.
- Rollback de emisión cuando falla COMMIT: no persiste ticks ni se adelanta el singleton.
- Backlog de 501 ticks procesado en dos lotes, con continuidad de secuencia y fronteras.
- Emisores concurrentes PostgreSQL intentando materializar las mismas fronteras: exclusión y ausencia de duplicados.

**Brechas todavía abiertas; G.1 no se acepta:**
1. Migración real desde esquemas previos con datos preexistentes en SQLite y PostgreSQL, incluyendo preservación integral de tablas y filas ajenas al reloj.
2. Pruebas explícitas de retroceso y salto del reloj de base de datos, además de reinicio del proceso con backlog y fase preservada.
3. Revisión independiente de transacciones, aislamiento, bloqueos, leases y recuperación ante caída en cada punto de commit.
4. Prueba multi-proceso/multi-host de despliegue (la integración PostgreSQL de CI no equivale a un ensayo multi-host).
5. La carrera de expiración mientras el motor calcula y el rechazo en T2 requiere integración con fencing global en G.2; no está implementada y no se debe fingir que G.1 la cubre.

No activar scheduler, no integrar reloj en RecoveryCoordinator y no iniciar G.2 hasta resolver la frontera de aceptación de G.1. Mantener DEC19 intacta.

### Diagnóstico DEC19 en esta ejecución

- Captura completa: mediana **2.897 ms**, P95 **2.973 ms**, máximo **10.615 ms**.
- La muestra máxima (#7) coincidió con una colección GC Gen2 de **8.038 ms**.
- La aserción de máximo ≤ 10 ms falló. El paso es no bloqueante y el job global terminó success; el requisito de máximo no está demostrado. No se alteraron checkpoint.py, el test ni DEC19.



## 14. Precisión de la matriz de cobertura (2026-11-29)

Corrección de alcance a la sección 13: la revisión directa de los tests confirma que dos pendientes allí enumerados ya están cubiertos parcialmente y no deben seguir descritos como ausentes.

- **Migración aditiva con datos preexistentes:** cubierta en SQLite por `test_legacy_sqlite_world_rows_survive_clock_and_additive_migration` y en PostgreSQL por `test_postgresql_legacy_world_rows_survive_additive_migration`. Ambos crean un esquema legacy, insertan usuario/mundo y comprueban que la fila sobrevive con campos históricos y nuevas columnas esperadas, además del singleton. Esto no equivale a migrar una copia completa de producción ni prueba todas las combinaciones de versiones/esquemas.
- **Salto y retroceso del reloj:** `test_backward_then_forward_database_clock_preserves_and_drains_boundaries` simula en SQLite el proveedor de hora DB: el retroceso no emite ni rebobina; el salto hacia delante emite todas las fronteras en orden. No es una prueba del reloj físico real ni una matriz equivalente PostgreSQL.

Pendiente de cobertura específica: reinicio del proceso/servicio con backlog y fase preservada; escenarios adicionales de migración desde variantes reales de esquemas y datos; reloj hacia atrás/adelante en PostgreSQL; revisión independiente de transacciones/leases; ensayo multi-proceso/multi-host; y fencing global en T2 durante el cálculo (G.2). La aceptación G.1 sigue pendiente.


## 15. Actualización de evidencia y límites — 2026-11-29

La validación de HEAD `e56098f25d2cff502c825b5ec8221e13e4b8392d` terminó success en los workflows push y pull request:
- Suite funcional: **947 passed, 27 skipped, 1 deselected**.
- PostgreSQL 16: **13 passed**.
- PostgreSQL incluye la prueba de caída de proceso tras flush y antes de COMMIT, que confirma rollback de tick y cursor, seguida de takeover con fencing incrementado y emisión de secuencia 1.
- También están validados el fallo diferido durante COMMIT y la caída abrupta posterior a un commit confirmado.
- El salto/retroceso del proveedor de hora DB está probado en ambos dialectos mediante inyección del valor de hora; no equivale a cambiar el reloj físico del host.

DEC19 sigue intacta. En esta ejecución su paso diagnóstico no bloqueante registró mediana **3.426 ms**, P95 **3.497 ms** y máximo **11.108 ms**; el máximo contractual de 10 ms no se considera demostrado.

G.1 aún no satisface todos los criterios de aceptación: falta evidencia de pérdida de ACK/resultado incierto durante COMMIT, reinicio integral del coordinador y supervisión, multi-host/partición/failover, backup/restore ensayado, observabilidad operacional y revisión independiente del aislamiento/driver. El fencing global durante T2 se reserva a G.2 y no debe presentarse como parte implementada de G.1. No activar scheduler ni iniciar G.2 antes de la aceptación formal.


## 16. Evidencia transaccional posterior — 2026-11-29

En HEAD `7dbcd1f40b1820622fc4e9caf646b3826e979f3d`, GitHub Actions [run 46282259927](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46282259927) terminó success: suite funcional **947 passed, 28 skipped, 1 deselected, 1 warning**; PostgreSQL 16 **14 passed**.

La cobertura de PostgreSQL incluye ahora un resultado ambiguo simulado después de COMMIT: un listener `after_commit` lanza una excepción al cliente después de que la transacción quedó confirmada. La prueba verifica que tick y cursor persisten y que el reintento no duplica la secuencia. No simula una desconexión TCP real durante el intercambio COMMIT/ACK. El manejo de excepciones usa rollback best-effort para no ocultar el error original cuando la sesión ya terminó su COMMIT.

DEC19 no se modifica. En esa ejecución: mediana **3.475 ms**, P95 **3.567 ms**, máximo **15.222 ms** con GC Gen2 de **12.176 ms**; el máximo de 10 ms sigue sin demostrarse.

Esta evidencia no cambia el estado de aceptación: G.1 sigue pendiente de revisión independiente, reinicio integral del coordinador/supervisión, ensayo multi-host/partición/failover, backup/restore y observabilidad. No activar scheduler ni comenzar G.2 antes de aceptación formal.


## 17. Revalidación de adquisición de lease y evidencia CI — 2026-11-29

La adquisición de lease toma una segunda muestra del reloj de base de datos después de la primera decisión temporal y justo antes de mutar la fila. Si esta segunda muestra es menor que la primera, aborta con `GlobalClockTimeRegression`; si no, usa la segunda muestra para decidir si el lease anterior sigue vigente y calcular el nuevo vencimiento. Esto evita renovar bajo el token anterior un lease que expiró mientras la operación avanzaba. La muestra es pre-escritura; no se describe como una lectura literalmente simultánea al COMMIT.

El apagado graceful propaga un fallo ordinario al liberar el lease y deja el coordinador en estado FAILED. Si ya se está propagando una cancelación, el fallo de liberación no reemplaza esa cancelación.

HEAD validado: `35c59164769f4b38e2e85b66c9f1cefcd66d2ffd`. GitHub Actions push [46288553779](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46288553779) y PR [46288560548](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46288560548) terminaron success:
- Suite funcional: **959 passed, 30 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL global clock: **16 passed**.
- Incluye la adquisición con dos muestras, rechazo del retroceso entre muestras, la expiración durante la adquisición/renovación y el error de liberación durante apagado graceful.
- DEC19 no bloqueante: **1 failed** en la aserción de máximo; mediana **2.775 ms**, P95 **2.888 ms**, máximo **11.215 ms**. La muestra máxima coincidió con GC Gen2 de **8.747 ms**. No se modificó DEC19, checkpoint.py ni su umbral; el máximo contractual de 10 ms sigue sin demostrarse.

Esta evidencia no cambia el estado de aceptación: G.1 sigue pendiente de revisión independiente, ensayo multi-host/partición/failover, backup/restore y observabilidad operacional. No activar el daemon ni iniciar G.2 antes de aceptación formal.


## 18. Revisión independiente de aislamiento y resultados CI — 2026-11-29

La revisión estática de `global_clock.py`, `global_clock_coordinator.py`, `db.py` y las pruebas PostgreSQL confirma los siguientes mecanismos en el código actual:

- PostgreSQL serializa las operaciones sobre el singleton mediante `SELECT ... FOR UPDATE`; SQLite inicia las escrituras del servicio con `BEGIN IMMEDIATE`. No se depende de un mutex local como autoridad.
- La emisión de ticks valida owner, fencing token y vigencia de lease; cuando hay ticks por emitir vuelve a consultar el reloj DB y revalida la lease antes de intentar COMMIT. El lote y el cursor se persisten en la misma transacción.
- La renovación no revive una lease vencida y la adquisición incrementa fencing cuando cambia el liderazgo o el owner vuelve después del vencimiento.
- El coordinador ejecuta las llamadas SQLAlchemy en threads, conserva el resultado de una llamada en vuelo al recibir cancelación y libera la lease adquirida antes de completar un apagado graceful. Un fallo ordinario de liberación deja estado FAILED y se propaga.

No se identificó en esta pasada una contradicción concreta entre el aislamiento declarado y las primitivas revisadas. Esto es una revisión estática focalizada, no una certificación de todos los niveles de aislamiento, drivers, configuraciones de producción ni permisos efectivos del usuario SQL. La protección append-only de PostgreSQL cubre UPDATE/DELETE mediante triggers; TRUNCATE/DROP siguen siendo operaciones administrativas explícitas y requieren que el rol de servicio no disponga de esos privilegios.

HEAD revisado y validado: `96e1a859631bd09b168c38c8f72bc28454fac64b`. Los workflows push [46289029080](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46289029080) y PR [46289032842](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46289032842) terminaron success:
- Regresión funcional: **959 passed, 30 skipped, 1 deselected, 1 warning**.
- Integración PostgreSQL: **16 passed**.
- El diagnóstico DEC19 no bloqueante falló su aserción de máximo en ambos jobs: push, mediana **2.985 ms**, P95 **3.135 ms**, máximo **12.876 ms** con GC Gen2 de **10.142 ms**; PR, mediana **2.882 ms**, P95 **2.947 ms**, máximo **11.352 ms** con GC Gen2 de **8.889 ms**. No se modificó DEC19 ni se considera demostrado el máximo contractual de 10 ms.

La revisión no cierra los riesgos de pérdida real de ACK TCP durante COMMIT, partición de red/multi-host/failover, backup/restore, observabilidad ni supervisión externa. G.1 permanece pendiente de aceptación formal; no activar el daemon ni iniciar G.2.


## 19. Prueba de pérdida TCP real del ACK de COMMIT — 2026-11-29

Se añadió `test_postgresql_real_tcp_commit_ack_loss_retry_does_not_duplicate_tick`. La prueba utiliza un proxy TCP local de un solo uso que reenvía el mensaje PostgreSQL `COMMIT` al servidor y descarta la primera respuesta del servidor después de recibirla. La conexión cliente termina con un error DBAPI, mientras que una conexión independiente verifica que el cursor y el tick ya quedaron confirmados. El reintento con el owner/token originales devuelve lote vacío y mantiene exactamente una fila de secuencia 1.

HEAD probado: `eea9fe9a6b6ce543ea6e91e43d388bdf9845c2e4`. Push [46290419139](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46290419139) y PR [46290424480](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46290424480) terminaron success:
- Regresión funcional: **959 passed, 31 skipped, 1 deselected, 1 warning** en ambos.
- Integración PostgreSQL: **17 passed** en ambos, incluyendo la nueva pérdida TCP real del ACK de COMMIT.
- La prueba demuestra el caso de respuesta perdida después de que PostgreSQL procesa COMMIT y el retry no duplica. No representa por sí sola una partición de red prolongada entre múltiples hosts ni failover del servidor PostgreSQL.

DEC19 permanece intacta y no bloqueante. La aserción de máximo falló en ambos jobs: push, mediana **2.901 ms**, P95 **2.976 ms**, máximo **15.233 ms** con GC Gen2 de **12.626 ms**; PR, mediana **2.891 ms**, P95 **3.026 ms**, máximo **14.449 ms** con GC Gen2 de **11.758 ms**. El límite máximo contractual de 10 ms continúa sin demostrarse.

Esta prueba cierra la brecha específica de ACK real identificada en secciones anteriores, pero no la aceptación de G.1. Siguen pendientes multi-host/partición/failover, backup/restore, observabilidad, supervisión externa y validación de permisos del rol SQL de producción. No activar el daemon ni iniciar G.2.


## 20. Competencia entre dos daemons reales y CI — 2026-11-29

Se añadió `test_postgresql_two_real_coordinators_elect_one_leader`, que inicia dos procesos OS independientes mediante el entrypoint real del coordinador contra el mismo PostgreSQL. Ambos permanecen vivos mientras uno adquiere el lease, emite la única secuencia vencida y renueva; la prueba verifica un único owner durable, fencing token 1, cursor 1 y exactamente una fila de tick. Ambos procesos se terminan al finalizar el ensayo.

HEAD: `aa186daff47791e77d203e7cf585432ddcc520c7`. Push [46291737680](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46291737680) y PR [46291742703](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46291742703) terminaron success:
- Regresión funcional: **959 passed, 33 skipped, 1 deselected, 1 warning** en ambos.
- El paso de integración PostgreSQL global clock terminó success en ambos, incluyendo la nueva competencia entre dos procesos daemon.
- DEC19 diagnóstico no bloqueante: la aserción de máximo falló; push **14.225 ms** (mediana 2.887 ms, P95 2.992 ms; Gen2 11.587 ms) y PR **12.215 ms** (mediana 2.897 ms, P95 2.963 ms; Gen2 9.607 ms). No se modificó DEC19 ni su umbral.

La prueba aumenta la evidencia de elección de líder en dos procesos sobre un mismo servidor PostgreSQL. No equivale a un ensayo multi-host real ni cubre partición de red prolongada, pérdida de conectividad asimétrica o failover del servidor. G.1 continúa pendiente de aceptación formal.


## Partición TCP y fencing del coordinador anterior — HEAD `63e95f0e086eb5e6c9b89be05b1ead0e64abc09b`

La prueba PostgreSQL `test_postgresql_real_network_partition_fences_old_coordinator` introduce una partición TCP real entre un daemon coordinador ejecutado como subprocess OS y PostgreSQL, mediante un proxy TCP local que corta las conexiones existentes y bloquea las nuevas. Mientras A queda aislado, B arranca contra el mismo PostgreSQL; tras expirar la lease, B obtiene un propietario distinto y un fencing token mayor, y emite el siguiente tick durable. Al restaurar la conectividad, una operación que presenta el token antiguo es rechazada por `GlobalClockLeaseLost`, sin alterar el historial durable. Esto demuestra pérdida de liderazgo y fencing bajo una partición TCP reproducida en el host de CI; no equivale a un ensayo multi-host ni cubre particiones asimétricas entre hosts, failover del servidor o pérdida de quorum.

GitHub Actions push [46293265510](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46293265510) y PR [46293269937](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46293269937) terminaron con conclusión global success. La integración PostgreSQL reportó **20 passed** en ambos workflows, incluyendo la prueba de partición. El error inicial del test por colisión del nombre `select` fue corregido usando el alias explícito `socket_select`; el HEAD final de CI es `63e95f0e086eb5e6c9b89be05b1ead0e64abc09b`.

DEC19 se ejecutó como diagnóstico no bloqueante y su aserción de máximo volvió a fallar: push **12.987 ms** (mediana 2.212 ms, P95 2.268 ms) y PR **15.057 ms** (mediana 3.955 ms, P95 4.097 ms). En ambos casos el máximo coincidió con una pausa Gen2. El job global success no significa que DEC19 cumpla el máximo de 10 ms; DEC19 permanece intacta.


## Backup lógico PostgreSQL 16 y restauración en base aislada — HEAD `15ad39f9e6ac90605ba577e59b3cb29379e2418c`

Se añadió `tests/test_global_clock_backup_restore_postgres.py::test_postgresql_custom_dump_restore_preserves_clock_history_and_fencing`. La prueba crea bases PostgreSQL independientes de origen y destino, prepara tres ticks globales y una lease expirada, ejecuta `pg_dump --format=custom --no-owner --no-acl` y `pg_restore --exit-on-error --no-owner --no-acl`, y compara el estado del singleton y el historial restaurado. También comprueba que los triggers de inmutabilidad de las tablas históricas están presentes tras la restauración, que un nuevo propietario adquiere fencing token anterior + 1 y que la secuencia restaurada continúa en [1, 2, 3] sin duplicar ni perder ticks.

Los workflows usan herramientas cliente PostgreSQL **16.16**, ejecutadas desde contenedores `postgres:16`, para evitar incompatibilidad de `pg_restore` con el servidor PostgreSQL 16. En el commit `15ad39f9e6ac90605ba577e59b3cb29379e2418c`, push [46295765100](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295765100) y PR [46295768922](https://github.com/ZyzygyLT/EvoWorld/actions/runs/46295768922) terminaron success:
- Regresión funcional: **959 passed, 35 skipped, 1 deselected, 1 warning** en ambos.
- Integración PostgreSQL global clock: **21 passed** en ambos, incluyendo backup/restore, partición TCP, reinicio y competencia de coordinadores.
- Los pasos de configuración informaron `pg_dump (PostgreSQL) 16.16` y `pg_restore (PostgreSQL) 16.16`.

La prueba demuestra restauración lógica custom-format dentro del entorno PostgreSQL 16 de CI y continuidad de datos/fencing. No demuestra restauración de un backup de producción, recuperación PITR/WAL, backup físico, failover, compatibilidad entre versiones mayores distintas, ni permisos/roles SQL de producción. DEC19 continúa sin cambios: su diagnóstico no bloqueante tuvo una aserción fallida de máximo **10.571 ms** en push y **10.843 ms** en PR, coincidente con pausa Gen2; no se considera un fallo de la regresión ni de la suite PostgreSQL.

G.1 sigue pendiente de aceptación formal. No activar el daemon ni iniciar G.2.
