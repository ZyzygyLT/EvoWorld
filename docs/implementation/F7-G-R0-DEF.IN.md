# F7-G-R0 — Continuidad temporal global de mundos individuales

**Estado:** definición técnica inicial en borrador; no acredita implementación ni aceptación.  
**Fecha:** 2026-11-28  
**Rama:** `work/solo-world-reliability-2026-11-28`

## 1. Objetivo

Garantizar que todos los mundos elegibles compartan un único reloj de simulación global, aunque cada uno conserve su propio calendario interno. Un mundo debe seguir avanzando sin jugadores conectados y recuperar, en orden, los ticks que quedaron pendientes durante una caída del servidor.

La prioridad del producto es el juego individual. No se amplía aquí el alcance multijugador, los rankings ni los desafíos.

## 2. Decisiones de producto recuperadas

1. Los mundos no deben detenerse por falta de jugadores conectados.
2. Los ticks dependen de un único reloj global; no existe un reloj independiente que marque el ritmo de cada mundo.
3. En cada tick global, cada mundo elegible avanza un mes de su propio calendario. Por eso dos mundos pueden estar en años/meses internos muy distintos y, aun así, recibir el tick global en el mismo instante lógico.
4. Los ticks pendientes se acumulan y se procesan en orden. No se descartan, fusionan ni sustituyen por un salto directo de calendario.
5. Los mundos no deben bloquearse entre sí: el atraso de un mundo no debe impedir que otros mundos procesen sus propios ticks.
6. Un mundo recién creado se incorpora en el siguiente tick global completo; no recibe una fracción del tick que ya comenzó.
7. La cadencia global de referencia de este diseño es un tick cada 60 segundos reales. La implementación debe usar una única fuente de verdad para esa cadencia, no `PUSH_INTERVAL` ni el número de clientes WebSocket.

## 3. Estado actual verificado

- `WorldRunner._run()` duerme `PUSH_INTERVAL = 0.5` segundos y ejecuta `self.speed` ticks por iteración.
- Cada runner administra su propio bucle; no existe un coordinador persistido de ticks globales.
- `WorldRunner.paused` impide avanzar; la pausa y el estado persistido `WorldRow.status` forman parte de contratos anteriores.
- Con F7-C, cada mes durable pasa por T1 → ejecución de un tick → T2. T2 confirma checkpoint, delta de eventos y operación en una única transacción.
- T2 valida `recovery_generation` como fencing token.
- La recuperación restaura el último checkpoint válido y resuelve operaciones pendientes conforme a F7-C; no calcula actualmente cuántos ticks globales vencieron durante la indisponibilidad.
- `SimEngine.tick()` avanza exactamente un mes y consume el estado RNG. No es correcto reemplazar una secuencia de ticks por una mutación directa de `month`.

## 4. Modelo lógico requerido

### 4.1 Reloj global

Debe existir una autoridad durable y única para:
- época de inicio/cadencia;
- número secuencial del último tick global cerrado;
- instante UTC asociado a cada frontera global necesaria para recuperación;
- fencing/lease del coordinador si el despliegue permite más de un proceso.

El cálculo de ticks vencidos debe ser determinista respecto de la época y la cadencia. Un reinicio no puede reiniciar la fase del reloj ni convertir el tiempo de caída en tiempo gratuito.

### 4.2 Participación por mundo

Cada mundo debe tener un cursor durable del último tick global aplicado (o evidencia equivalente derivable sin ambigüedad). Un mundo nuevo fija su punto de incorporación en el siguiente tick global y no procesa ticks anteriores a su creación.

Para un mundo existente, la secuencia pendiente es siempre contigua:
`last_applied_global_tick + 1 ... current_global_tick`.

Cada elemento de esa secuencia representa una operación lógica independiente y un avance de exactamente un mes del motor.

### 4.3 Ejecución y persistencia

- Cada tick lógico debe conservar T1/T2, idempotencia, orden por mundo y fencing F7-C.
- La clave de idempotencia interna debe identificar de forma estable el mundo y el número de tick global; reintentar no puede duplicar un mes, checkpoint ni eventos.
- El cursor del mundo solo avanza en la misma transacción que confirma el resultado T2 correspondiente.
- Un fallo antes de T2 deja el tick pendiente y obliga a recuperar/reintentar esa misma operación antes de comenzar la siguiente.
- No se debe confirmar un cursor de tick global sin confirmar el estado de motor que representa.
- La ejecución del catch-up puede agruparse en lotes de trabajo para ceder CPU y repartir tiempo entre mundos, pero nunca puede fusionar ni omitir operaciones mensuales.

### 4.4 Emisión visual

Los ticks atrasados deben procesarse sin reproducir una difusión WebSocket por cada mes histórico. Al terminar un lote, el servidor puede emitir el estado actual y un aviso resumido de sincronización. El WebSocket continúa siendo una proyección/stream; nunca es el reloj ni una ruta de avance.

## 5. Pausa y velocidad

La decisión de producto recuperada es que la simulación no depende de la conexión del jugador y no debe pausarse por desconexión. La pausa operativa por un error durable, una operación bloqueada o una pérdida de fencing sigue siendo un mecanismo de seguridad, no una pausa voluntaria del reloj.

El `speed` actual de cada runner no puede seguir determinando cuántos meses recibe un mundo por tick global. Su semántica debe retirarse o redefinirse como velocidad de presentación, sin alterar el número de meses simulados. La transición debe preservar la compatibilidad de mensajes y contratos existentes hasta que se documente el cambio.

Los mundos históricos con `status='paused'` requieren una política de migración explícita; no se deben reanudar silenciosamente ni perder tiempo pendiente por una migración implícita.

## 6. Recuperación y equidad

1. Recuperar el motor y resolver cualquier operación T1/T2 inconclusa antes de aplicar un nuevo tick global.
2. Calcular la secuencia pendiente del mundo desde su cursor durable.
3. Procesar cada tick en orden, mediante el protocolo durable.
4. Aplicar presupuestos de trabajo por ronda y alternancia entre mundos para evitar que un mundo con gran atraso monopolice el proceso.
5. No imponer un límite que descarte ticks. Si existe backlog, se conserva y se informa; la capacidad de procesamiento debe permitir reducirlo.
6. Los errores de un mundo no deben bloquear la cola de otros mundos.
7. El shutdown debe detener nuevas admisiones de ticks y drenar las operaciones en curso conforme a DEC05/DEC17/DEC18.

## 7. Invariantes de aceptación

- Un mismo número de tick global corresponde a la misma frontera temporal para todos los mundos que ya estaban inscritos.
- Cada mundo inscrito recibe exactamente un avance mensual por cada tick global desde su incorporación.
- Ningún tick pendiente se descarta, duplica, fusiona o reordena.
- Los calendarios internos de los mundos permanecen independientes.
- Crear un mundo entre dos fronteras globales lo incorpora en la siguiente, sin tick parcial.
- Un mundo atrasado no bloquea el avance de los demás.
- Reinicios repetidos, cancelaciones y reintentos no alteran la secuencia ni duplican eventos.
- El cursor durable y el checkpoint/eventos confirmados nunca divergen.
- La pérdida de un proceso no pierde fronteras globales vencidas.
- La latencia de difusión visual no altera el reloj ni el estado simulado.
- La suite debe cubrir reloj, fronteras, alta de mundos, backlog, equidad, concurrencia, fencing, rollback, reinicios y mundos históricos.

## 8. Límites y contratos protegidos

- DEC01: RecoveryCoordinator conserva su responsabilidad de startup/shutdown.
- DEC05/DEC17/DEC18: el shutdown ordenado y el ciclo de vida terminal de runners se preservan.
- DEC09: WebSocket no avanza el motor.
- DEC12: se conserva la identidad de la instancia canónica del motor.
- DEC13/DEC19: no se altera el formato ni el contrato de snapshots por conveniencia del catch-up.
- F7-C: T1/T2, eventos, idempotencia, determinismo y fencing no se eluden ni se sustituyen por escrituras directas.
- F7-E: la eliminación lógica y la retención de historial siguen vigentes.

Cualquier modificación de los contratos previos debe justificarse con evidencia, actualizar el documento de decisión correspondiente y conservar pruebas de regresión. Este documento no autoriza por sí solo a debilitar esos contratos.

## 9. Plan de implementación por ciclos

- **F7-G.0 — Auditoría y contrato:** completar el inventario de puntos de creación, startup, pausa, velocidad, persistencia y concurrencia; cerrar las decisiones de compatibilidad histórica.
- **F7-G.1 — Reloj global durable:** modelo, migración aditiva, época, secuencia y fencing del coordinador; pruebas de fronteras y reinicios.
- **F7-G.2 — Cursor por mundo e incorporación:** alta en siguiente tick, cursor durable y atomicidad con T2.
- **F7-G.3 — Scheduler justo:** un coordinador global, reparto entre mundos, procesamiento secuencial por mundo y límites de trabajo sin pérdida de backlog.
- **F7-G.4 — Recuperación/catch-up:** reinicio con ticks pendientes, reintentos T1/T2 y supresión de broadcasts históricos.
- **F7-G.5 — Compatibilidad de pausa/velocidad:** migración de mundos históricos y redefinición de controles sin alterar el reloj.
- **F7-G.6 — Verificación integral:** pruebas de fallos, concurrencia, carga, regresión global, documentación operativa y aceptación.

Cada ciclo termina con CI verde, diff revisado y estado documentado antes de comenzar el siguiente. No se declara una fase aceptada por el mero hecho de que exista código.

## 10. Riesgos que deben resolverse antes de implementar

- La fuente de tiempo y el comportamiento ante saltos del reloj del sistema (NTP, reloj atrasado/adelantado, DST).
- La exclusión mutua y fencing del coordinador si hay más de una instancia de aplicación.
- El modo exacto de reconciliar `WorldRow.status`/pausas históricas con la regla de mundo siempre activo.
- El coste de ejecutar cada mes mediante T1/T2 y cómo repartir CPU/I/O sin saltarse operaciones.
- La interacción con operaciones externas, profecías, temporadas y cualquier otra lógica que actualmente corre después del bucle de ticks.
- La política de observabilidad: backlog por mundo, antigüedad del tick pendiente, tiempo de catch-up y errores bloqueantes.

**No se implementa código en F7-G.0 hasta cerrar estos riesgos con evidencia del repositorio y pruebas de contrato.**
