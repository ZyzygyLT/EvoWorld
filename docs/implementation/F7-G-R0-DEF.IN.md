# F7-G-R0 — Continuidad temporal global de mundos individuales

**Estado:** definición técnica inicial en borrador; no acredita implementación ni aceptación.  
**Fecha:** 2026-11-28  
**Rama:** `work/solo-world-reliability-2026-11-28`

## 1. Objetivo

Garantizar que los mundos compartan un único reloj de simulación global, aunque cada uno conserve su propio calendario interno. Un mundo debe seguir avanzando sin jugadores conectados y recuperar, en orden, los ticks que quedaron pendientes durante una caída del servidor.

La prioridad del producto es el juego individual. No se amplía aquí el alcance multijugador, los rankings ni los desafíos.

## 2. Decisiones de producto recuperadas

1. Los mundos no deben detenerse por falta de jugadores conectados.
2. Los ticks dependen de un único reloj global; no existe un reloj independiente que marque el ritmo de cada mundo.
3. En cada tick global, cada mundo elegible avanza un mes de su propio calendario. Dos mundos pueden estar en meses internos distintos y, aun así, recibir el tick global en la misma frontera temporal.
4. Los ticks pendientes se acumulan y se procesan en orden. No se descartan, fusionan ni sustituyen por un salto directo de calendario.
5. Los mundos no deben bloquearse entre sí: el atraso de un mundo no debe impedir que otros mundos procesen sus propios ticks.
6. Un mundo recién creado no debe recibir una fracción de un tick global que ya comenzó. Su frontera exacta de incorporación debe quedar durable y probarse.
7. **La cadencia global exacta no está confirmada.** No se debe asumir 60 segundos, 0,5 segundos ni derivarla del número de clientes. Debe fijarse como una decisión de producto antes de implementar el reloj.

## 3. Estado actual verificado

- `WorldRunner._run()` duerme `PUSH_INTERVAL = 0.5` segundos y ejecuta `self.speed` ticks por iteración.
- Cada runner administra su propio bucle; no existe un coordinador persistido de ticks globales.
- `WorldRunner.paused` impide avanzar; `WorldRow.status` es autoridad persistida para `running`/ `paused`.
- Los mundos recuperados se registran en `RecoveryCoordinator._stage_a()`; `_stage_b()` inicia una tarea por runner. Los pausados también tienen tarea, pero no avanzan.
- `POST /api/worlds` crea y registra el runner después del commit, pero no lo inicia. El WebSocket del propietario lo obtiene y llama a `start()`. Por tanto, un mundo recién creado no tiene garantía de avanzar sin conexión.
- Los WebSockets de terceros en mundos públicos no crean ni suscriben runners; esa separación de privacidad debe preservarse.
- Con F7-C, cada mes durable pasa por T1 → ejecución de un tick → T2. T2 confirma checkpoint, delta de eventos y operación en una transacción y verifica `recovery_generation`.
- La clave idempotente actual se forma con mundo + mes interno (`internal-tick-{world_id}-{engine.month}`); el hash semántico actual de `OperationParams` contiene mundo, tipo, meses y versión solicitada. No incluye identidad de un tick global.
- La recuperación restaura el último checkpoint válido y resuelve operaciones T1/T2 inconclusas conforme a F7-C; no calcula actualmente ticks globales vencidos durante la indisponibilidad.
- `SimEngine.tick()` avanza exactamente un mes y consume el estado RNG. No es correcto reemplazar una secuencia de ticks por una mutación directa de `month`.
- `RunnerRegistry` documenta garantías monoproceso/event-loop único. El proyecto permite SQLite y PostgreSQL como URL de base de datos; un reloj global no puede asumir exclusión entre procesos basándose solo en el registry.
- `resolve_pending`, puntuación de liga y cierre de temporada se ejecutan después de la tanda de ticks en `_run()`. Su semántica con varios ticks globales atrasados debe definirse: no se puede omitir ni ejecutar en un orden diferente sin evidencia.

## 4. Modelo lógico requerido

### 4.1 Reloj global

Debe existir una autoridad durable y única para:
- época de inicio y cadencia configurada;
- número secuencial del último tick global cerrado;
- instante UTC asociado a cada frontera necesaria para recuperación;
- lease y fencing del coordinador si el despliegue permite más de un proceso.

El cálculo de ticks vencidos debe ser determinista respecto de la época y la cadencia. Un reinicio no puede reiniciar la fase del reloj ni convertir el tiempo de caída en tiempo gratuito. Debe resolverse el efecto de saltos de reloj del sistema; DST no debe cambiar un reloj UTC.

### 4.2 Participación por mundo

Cada mundo debe tener un cursor durable del último tick global aplicado (o evidencia equivalente derivable sin ambigüedad) y una frontera de incorporación durable. Para un mundo existente, la secuencia pendiente es contigua desde su frontera de incorporación hasta el tick global actual.

Cada elemento representa una operación lógica independiente y un avance de exactamente un mes del motor.

### 4.3 Ejecución y persistencia

- Cada tick lógico conserva T1/T2, idempotencia, orden por mundo y fencing F7-C.
- La identidad del tick global debe quedar vinculada de forma durable a la operación. Reintentar no puede duplicar un mes, checkpoint ni eventos.
- El cursor del mundo solo avanza en la misma transacción que confirma el resultado T2 correspondiente.
- Un fallo antes de T2 deja el tick pendiente y obliga a recuperar/reintentar esa misma operación antes de comenzar la siguiente.
- No se confirma un cursor de tick global sin confirmar el estado de motor que representa.
- La ejecución puede agruparse en lotes para ceder CPU y repartir tiempo entre mundos, pero nunca fusionar ni omitir operaciones mensuales.

### 4.4 Emisión visual

Los ticks atrasados deben procesarse sin reproducir una difusión WebSocket por cada mes histórico. Al terminar un lote, el servidor puede emitir el estado actual y un aviso resumido de sincronización. El WebSocket continúa siendo una proyección/stream; nunca es el reloj ni una ruta de avance.

## 5. Pausa y velocidad — decisiones pendientes

- La evolución no debe depender de que el jugador esté conectado.
- El contrato actual permite pausa explícita persistida mediante `WorldRow.status` y `pause_world`/`resume_world`. No se elimina ni se redefine esa capacidad sin una decisión explícita de producto y un contrato de migración.
- Los mundos históricos `status='paused'`, `running` y `legacy` requieren una política de incorporación explícita; no se deben reanudar silenciosamente.
- `speed` actual es por runner y puede ejecutar varios meses por iteración. No puede confundirse con la cadencia global. Hay que decidir si desaparece, si modifica la cadencia global para todos o si se convierte en velocidad visual; no asumir una opción.
- El mensaje WebSocket `speed` y sus clientes deben mantenerse compatibles hasta que se decida y pruebe la transición.

## 6. Recuperación y equidad

1. Recuperar el motor y resolver cualquier operación T1/T2 inconclusa antes de aplicar un nuevo tick global.
2. Calcular la secuencia pendiente del mundo desde su cursor durable.
3. Procesar cada tick en orden, mediante el protocolo durable.
4. Aplicar presupuestos de trabajo por ronda y alternancia entre mundos para evitar que un mundo con gran atraso monopolice el proceso.
5. No imponer un límite que descarte ticks. Si existe backlog, se conserva y se informa; la capacidad de procesamiento debe permitir reducirlo.
6. Los errores de un mundo no deben bloquear la cola de otros mundos.
7. El shutdown detiene nuevas admisiones de ticks y drena operaciones en curso conforme a DEC05/DEC17/DEC18.
8. La coordinación distribuida debe impedir que dos procesos avancen el mismo mundo o asignen fronteras incompatibles. La protección no puede depender de un `asyncio.Lock` local.

## 7. Invariantes de aceptación

- Un mismo número de tick global corresponde a la misma frontera temporal para todos los mundos que ya estaban inscritos.
- Cada mundo inscrito recibe exactamente un avance mensual por cada tick global desde su frontera de incorporación, excepto las pausas explícitas que se definan en el contrato.
- Ningún tick pendiente se descarta, duplica, fusiona o reordena.
- Los calendarios internos de los mundos permanecen independientes.
- Crear un mundo entre dos fronteras globales no le aplica un tick parcial.
- Un mundo atrasado no bloquea el avance de los demás.
- Reinicios repetidos, cancelaciones y reintentos no alteran la secuencia ni duplican eventos.
- El cursor durable y el checkpoint/eventos confirmados nunca divergen.
- La pérdida de un proceso no pierde fronteras globales vencidas.
- La latencia de difusión visual no altera el reloj ni el estado simulado.
- La suite cubre reloj, fronteras, alta de mundos, backlog, equidad, concurrencia, fencing, rollback, reinicios y mundos históricos.

## 8. Límites y contratos protegidos

- DEC01: RecoveryCoordinator conserva su responsabilidad de startup/shutdown; su integración se amplía solo con pruebas.
- DEC05/DEC17/DEC18: shutdown ordenado y ciclo de vida terminal de runners se preservan.
- DEC09: WebSocket no avanza el motor.
- DEC12: se conserva la identidad de la instancia canónica del motor.
- DEC13/DEC19: no se altera el formato ni el contrato de snapshots por conveniencia del catch-up.
- F7-C: T1/T2, eventos, idempotencia, determinismo y fencing no se eluden ni se sustituyen por escrituras directas.
- F7-E: eliminación lógica y retención de historial siguen vigentes.
- F7-A/B: privacidad, visibilidad y proyecciones públicas siguen vigentes.

Cualquier modificación de contratos previos debe justificarse con evidencia, actualizar el documento de decisión correspondiente y conservar pruebas de regresión. Este documento no autoriza por sí solo a debilitar esos contratos.

## 9. Plan de implementación por ciclos

- **F7-G.0 — Auditoría y contrato:** completar inventario de creación, startup, pausa, velocidad, persistencia, operaciones posteriores al tick y concurrencia; cerrar decisiones de compatibilidad histórica.
- **F7-G.1 — Reloj global durable:** modelo, migración aditiva, época, secuencia, lease/fencing y pruebas de fronteras/reinicios.
- **F7-G.2 — Cursor por mundo e incorporación:** alta en frontera definida, cursor durable y atomicidad con T2.
- **F7-G.3 — Scheduler justo:** un coordinador global, reparto entre mundos, procesamiento secuencial por mundo y límites de trabajo sin pérdida de backlog.
- **F7-G.4 — Recuperación/catch-up:** reinicio con ticks pendientes, reintentos T1/T2 y supresión de broadcasts históricos.
- **F7-G.5 — Compatibilidad de pausa/velocidad:** migración de mundos históricos y controles, solo después de resolver las decisiones pendientes.
- **F7-G.6 — Verificación integral:** pruebas de fallos, concurrencia, carga, regresión global, documentación operativa y aceptación.

Cada ciclo termina con CI verde, diff revisado y estado documentado antes de comenzar el siguiente. No se declara una fase aceptada por el mero hecho de que exista código.

## 10. Riesgos que deben resolverse antes de implementar

- Cadencia global exacta y origen temporal.
- Fuente de tiempo y comportamiento ante saltos del reloj del sistema.
- Exclusión mutua y fencing del coordinador si hay más de una instancia.
- Semántica de pausas explícitas e incorporación de mundos históricos.
- Semántica de `speed` y compatibilidad con clientes.
- Coste de ejecutar cada mes mediante T1/T2 y reparto de CPU/I/O sin saltarse operaciones.
- Orden y frecuencia de profecías, puntuación de liga y cierre de temporada durante catch-up.
- Observabilidad: backlog por mundo, antigüedad del tick pendiente, tiempo de catch-up y errores bloqueantes.

**No se implementa código en F7-G.1 hasta cerrar estas decisiones con evidencia del repositorio y pruebas de contrato.**
