# F7-G.0 — Auditoría del estado real del repositorio

**Fecha:** 2026-11-28  
**Rama:** `work/solo-world-reliability-2026-11-28`  
**Resultado:** auditoría de lectura completada; no se modificó código de ejecución.

## 1. Hallazgos confirmados

### 1.1 No existe un reloj global
`WorldRunner._run()` usa un bucle por runner:
- espera `PUSH_INTERVAL = 0.5`;
- si `paused`, no hace tick;
- de lo contrario ejecuta `self.speed` ticks;
- luego resuelve profecías, puntuación de liga, cierre de temporada y difusión.

Esto produce relojes locales por mundo y no demuestra sincronización de fronteras globales.

### 1.2 Los mundos nuevos no avanzan de forma autónoma
`POST /api/worlds` crea la fila, checkpoint inicial y runner. No llama a `runner.start()`. El camino del WebSocket propietario obtiene el runner, lo suscribe y lo inicia. En consecuencia, un mundo nuevo sin conexión de su propietario no ejecuta `_run()`.

### 1.3 Startup y mundos históricos
`RecoveryCoordinator._stage_a()` enumera mundos no eliminados, recupera el motor, crea el runner y lo registra. `_stage_b()` inicia todos los runners recuperados, incluidos los pausados. El estado recuperado se asigna a `runner.paused`; los mundos `paused` permanecen sin ticks. `status='legacy'` no pasa la condición de recuperación que exige `running` o `paused`, por lo que no debe tratarse como un estado ordinario activo.

### 1.4 T1/T2 actual
`WorldRunner._tick_durable()`:
1. recupera primero cualquier operación inconclusa;
2. garantiza checkpoint baseline;
3. reserva T1 con `OperationParams(world_id, operation_type='advance', months=1)`;
4. marca `executing`;
5. ejecuta exactamente un `SimEngine.tick()`;
6. confirma T2 con checkpoint + delta de eventos + operación, validando `recovery_generation`.

La clave interna actual usa `world_id` + `eng.month`. El hash canónico de parámetros no incluye un identificador de tick global. La identidad de una frontera global debe integrarse explícitamente en el protocolo, no solo cambiar la cadena de idempotencia.

### 1.5 Fencing y despliegue
El fencing F7-C protege T2 contra generaciones de recuperación obsoletas. No es un lease de coordinador global. `RunnerRegistry` documenta garantías monoproceso/event-loop único. La configuración DB permite SQLite y PostgreSQL; un coordinador global requiere una exclusión durable entre procesos, con lease/fencing y expiración segura, no un `asyncio.Lock` local.

### 1.6 Lógica posterior al tick
Después de la tanda de ticks el runner resuelve profecías, calcula nuevas puntuaciones de liga, comprueba fin de temporada y emite el tick actual. En catch-up no se deben omitir estos efectos ni dispararlos accidentalmente solo una vez después de muchos meses sin analizar su semántica temporal. La política exacta debe definirse y probarse.

### 1.7 Privacidad y borrado
Los mundos eliminados lógicamente se excluyen de la enumeración de startup. El acceso público de terceros no debe iniciar ni suscribir un runner. La programación global debe cargar exclusivamente mundos elegibles y preservar la política de privacidad y eliminación existente.

## 2. Riesgos de la propuesta inicial corregidos

- La decisión previa del 2026-11-24 confirma 60 segundos reales por mes simulado, un único reloj global y mundos que no se pausan. El contrato se corrigió para recuperar estas decisiones.
- La cadencia inicial será configurable por administración y persistida; 60 segundos no será una constante de código.
- `WorldRunner.speed` no debe alterar la cadencia temporal global. El procesamiento por lotes solo regula el uso de CPU.
- Los estados históricos `paused`/`legacy` y los controles heredados requieren una migración probada; no justifican mantener pausas individuales en el producto.
- La regla de incorporación de un mundo nuevo necesita una frontera global durable exacta y pruebas de carrera con la creación concurrente al cierre de un tick.

## 3. Diseño técnico recomendado para la siguiente etapa

1. Separar el reloj global de los runners. Un coordinador durable calcula fronteras cada 60 segundos inicialmente; no usa WebSockets ni `PUSH_INTERVAL`.
2. Persistir época, cadencia administrativa vigente y su historial de cambios, última frontera cerrada y un lease con token de fencing.
3. Persistir por mundo la frontera de incorporación y el último tick global confirmado.
4. Hacer que la identidad de cada tick global forme parte de la operación durable y que cursor del mundo + T2 se confirmen atómicamente.
5. Ejecutar operaciones por mundo en secuencia, con reparto justo entre mundos. Un mundo bloqueado no bloquea a otros.
6. Eliminar la responsabilidad de llevar el reloj de `WorldRunner._run()`; conservar el runner como dueño del motor, proyección en vivo y ciclo de vida, o redefinirlo documentadamente sin crear una segunda ruta de ticks.
7. Activar los mundos nuevos sin depender de la conexión del propietario; no admitir pausa individual y migrar estados históricos recuperables conforme a una frontera durable.
8. Mantener el catch-up como secuencia exacta de operaciones mensuales; lotes solo ceden CPU, no fusionan meses.

## 4. Resultado del ciclo G.1 de diseño

El diseño técnico se publicó en `F7-G.1-TECHNICAL-DESIGN.md` (todavía propuesto, no implementado ni aceptado). Cierra estas decisiones de arquitectura:
- hora UTC de la base de datos como fuente de tiempo, epoch en microsegundos y política explícita ante saltos hacia delante/atrás;
- registro inmutable de ticks globales con secuencia contigua y materialización por lotes sin pérdida de backlog;
- lease durable y fencing monotónico en la base, compatible con SQLite/PostgreSQL;
- cambio administrativo de cadencia en frontera futura inequívoca, preservando el próximo tick ya programado y auditando cada cambio;
- verificación del fencing global también en T1/T2, además de `recovery_generation` de F7-C.

No se modificó código de ejecución. Antes de aceptar G.1 aún deben revisarse el inventario final de esquema/nombres, las pruebas de concurrencia y la implementación de los adaptadores SQLite/PostgreSQL. La migración `paused`/`legacy` y los efectos mensuales durante catch-up quedan en G.4/G.5.

## 5. Archivos revisados

- `src/worldsim/server/runner.py`
- `src/worldsim/server/operation_service.py`
- `src/worldsim/server/recovery_coordinator.py`
- `src/worldsim/server/recovery_manager.py`
- `src/worldsim/server/transitions.py`
- `src/worldsim/server/db.py`
- `src/worldsim/server/app.py`
- `docs/architecture/CONTRACTS.md`

## 6. Decisiones de producto confirmadas (2026-11-24)

- 60 segundos reales equivalen a un mes simulado.
- Un único reloj global marca las fronteras para todos los mundos.
- Los mundos no se pausan y continúan evolucionando sin jugadores conectados.
- La integridad de la simulación prevalece sobre cumplir el intervalo de pared: si falta capacidad, se acumula backlog y se escala/provisiona procesamiento; nunca se descartan ni fusionan ticks.
- El administrador podrá ajustar el intervalo global más adelante. El cambio debe quedar persistido, auditado y aplicarse desde una frontera durable sin alterar ticks ya vencidos.

**Conclusión:** el problema no es solo calcular el tiempo transcurrido después de una caída. Primero hay que sustituir el bucle independiente de cada mundo por una autoridad temporal global durable, manteniendo el protocolo F7-C y la ejecución autónoma desde el momento de creación.
