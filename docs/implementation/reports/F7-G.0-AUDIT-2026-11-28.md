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

- No existe evidencia de que el usuario haya fijado una cadencia de 60 segundos. Se retiró esa suposición del contrato.
- No existe autorización para eliminar las pausas explícitas de DEC14. Se preservan hasta que el usuario decida su semántica bajo el reloj global.
- No existe decisión para convertir `speed` en velocidad visual, ni para eliminarlo o hacerlo global. Se mantiene como decisión abierta.
- La regla de incorporación de un mundo nuevo necesita una frontera global durable exacta y pruebas de carrera con la creación concurrente al cierre de un tick.

## 3. Diseño técnico recomendado para la siguiente etapa

1. Separar el reloj global de los runners. Un coordinador durable calcula fronteras; no usa WebSockets ni `PUSH_INTERVAL`.
2. Persistir época/cadencia/última frontera cerrada y un lease con token de fencing.
3. Persistir por mundo la frontera de incorporación y el último tick global confirmado.
4. Hacer que la identidad de cada tick global forme parte de la operación durable y que cursor del mundo + T2 se confirmen atómicamente.
5. Ejecutar operaciones por mundo en secuencia, con reparto justo entre mundos. Un mundo bloqueado no bloquea a otros.
6. Eliminar la responsabilidad de llevar el reloj de `WorldRunner._run()`; conservar el runner como dueño del motor, proyección en vivo y ciclo de vida, o redefinirlo documentadamente sin crear una segunda ruta de ticks.
7. Activar los mundos nuevos sin depender de la conexión del propietario.
8. Mantener el catch-up como secuencia exacta de operaciones mensuales; lotes solo ceden CPU, no fusionan meses.

## 4. No implementar todavía

No agregar todavía tablas, migraciones ni código del reloj. Antes deben cerrarse:
- cadencia exacta y origen temporal;
- pausa explícita e incorporación de estados históricos `paused`/`legacy`;
- semántica de `speed`;
- política de efectos posteriores a cada mes;
- alcance de coordinación de una o varias instancias de servidor.

## 5. Archivos revisados

- `src/worldsim/server/runner.py`
- `src/worldsim/server/operation_service.py`
- `src/worldsim/server/recovery_coordinator.py`
- `src/worldsim/server/recovery_manager.py`
- `src/worldsim/server/transitions.py`
- `src/worldsim/server/db.py`
- `src/worldsim/server/app.py`
- `docs/architecture/CONTRACTS.md`

**Conclusión:** el problema no es solo calcular el tiempo transcurrido después de una caída. Primero hay que sustituir el bucle independiente de cada mundo por una autoridad temporal global durable, manteniendo el protocolo F7-C y la ejecución autónoma desde el momento de creación.
