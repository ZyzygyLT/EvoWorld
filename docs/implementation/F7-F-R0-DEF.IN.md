# F7-F-R0 — Definición de contrato: Clasificaciones globales de mundos

## 1. Objetivo

Definir F7-F: clasificaciones públicas globales de mundos, inspiradas en sistemas como OGame, xNova y Gladiatus.

Son clasificaciones de mundos, no de jugadores ni de desafíos F7-D.

R0 define exclusivamente el contrato y las fuentes admisibles. No autoriza implementación.

## 2. Alcance y exclusiones

El MVP contempla cuatro clasificaciones:

1. Mundos más antiguos.
2. Mayor progreso durable registrado.
3. Mapas más grandes.
4. Mayor porcentaje de tierra.

Quedan fuera del MVP:
- Rankings de jugadores.
- Rankings de desafíos F7-D Level 2.
- Población y cantidad de reinos.
- Territorio controlado.
- Guerras ganadas, batallas y muertes.
- Reinos fundados o colapsados.
- Récords históricos de población.
- Puntajes combinados arbitrarios.
- Cambios en las reglas de simulación.
- Modificaciones de las API públicas existentes durante R0.

Las métricas excluidas podrán evaluarse en etapas posteriores si se demuestra que existen fuentes fiables y eficientes.

## 3. Privacidad y elegibilidad

Solo participan mundos que cumplan todas estas condiciones:

- Visibilidad pública.
- `deleted_at IS NULL`.
- No pertenecer a la ruta especial de persistencia de desafíos.

Las clasificaciones deben respetar las reglas de privacidad de F7-A y la eliminación lógica definida en F7-E.

No se deben exponer:
- Identificadores internos de propietarios.
- Datos privados.
- `state_json` completo.
- Información de reinos o crónicas de mundos privados.

La elegibilidad debe aplicarse antes de ordenar y paginar los resultados.

## 4. Catálogo del MVP

### 4.1 Mundos más antiguos

- Fuente: `WorldRow.created_at`.
- Orden: ascendente.
- Semántica: antigüedad real desde la creación del mundo.
- No confundir antigüedad real con edad simulada.
- Condición: antes de I1 debe verificarse que los valores históricos sean comparables y ordenables de forma consistente.
- La métrica permanece en el MVP, pero no podrá implementarse si esa validación falla.

### 4.2 Mayor progreso durable registrado

- Fuente: `WorldRow.months_simulated`.
- Orden: descendente.
- Semántica: meses simulados registrados de forma durable en la base de datos.
- No representa necesariamente el mes exacto actual del motor.
- Puede quedar atrasado entre checkpoints.

La interfaz y la API deben identificarlo como progreso durable registrado. No debe presentarse como estado exacto en tiempo real.

### 4.3 Mapas más grandes

- Fuentes: `WorldRow.width` y `WorldRow.height`.
- Valor: `width * height`.
- Orden: descendente.
- Semántica: cantidad total de celdas del mapa.

Si la auditoría confirma que las dimensiones son constantes para todos los mundos, esta clasificación deberá reconsiderarse antes de I1 por falta de utilidad comparativa.

### 4.4 Mayor porcentaje de tierra

- Fuente: `WorldRow.land_pct`.
- Orden: descendente.
- Semántica: porcentaje de tierra registrado para el mundo.
- No representa territorio controlado por reinos.

## 5. Ordenamiento y desempates

Cada clasificación tendrá una métrica principal y una dirección explícita:

| Clasificación | Métrica | Dirección |
|---|---|---|
| Mundos más antiguos | `created_at` | ASC |
| Mayor progreso durable | `months_simulated` | DESC |
| Mapas más grandes | `width * height` | DESC |
| Mayor porcentaje de tierra | `land_pct` | DESC |

Todas utilizarán `world_id ASC` como desempate determinista.

El identificador se utilizará internamente para ordenar y construir cursores. No se expondrá como dato público de clasificación.

No se dependerá del orden accidental de SQLite.

## 6. Fuentes de datos y confiabilidad

Hallazgos confirmados por inspección:

- `WorldRow` conserva `created_at`, `months_simulated`, `width`, `height` y `land_pct`.
- La creación del mundo registra sus dimensiones y porcentaje de tierra.
- El código de creación escribe `created_at` con el formato `YYYY-MM-DD HH:MM:SS`, sin zona horaria explícita.
- La base inspeccionada contiene la tabla `worlds`, pero tiene cero registros.
- La búsqueda local encontró únicamente esa base de datos con esquema válido; la otra copia encontrada tiene cero bytes.
- Por ausencia de mundos registrados, no fue posible verificar la consistencia de los valores históricos de `created_at`.
- El formato de escritura actual no demuestra por sí solo que todos los registros históricos sean comparables.
- `months_simulated` puede quedar atrasado entre checkpoints.
- `state_json` se escribe al crear el mundo y no representa necesariamente el estado actual.
- Los checkpoints son fotografías periódicas, no un registro completo de acontecimientos.
- `world_events` conserva eventos asociados a operaciones confirmadas T2, pero no contiene necesariamente toda la historia desde la creación.

Por lo tanto, el MVP utilizará exclusivamente las columnas persistidas indicadas para sus cuatro clasificaciones.

No se inferirán estadísticas históricas ni se presentarán datos parciales como totales completos.

## 7. API pública y privacidad

La API actual utiliza allowlists cerradas:

- `PUBLIC_WORLD_FIELDS`.
- `PUBLIC_WORLD_MAP_FIELDS`.

No se ampliarán esas allowlists como parte de R0.

La futura API de clasificaciones tendrá una representación pública específica y limitada, sin propietarios internos, estado completo, reinos ni crónicas.

La respuesta deberá identificar la clasificación y sus valores, además de ofrecer información suficiente para acceder al mundo público correspondiente.

## 8. Paginación

La futura API deberá definir:

- Límite máximo por página.
- Cursor estable.
- Orden consistente entre páginas.
- Validación de la clasificación solicitada.
- Comportamiento determinista ante empates.

El cursor deberá respetar tanto la métrica principal como el desempate `world_id ASC`.

El formato exacto del cursor y los límites numéricos se definirán antes de implementar I1.

## 9. Restricciones arquitectónicas

Las consultas no deben:

- Iniciar runners.
- Ejecutar ticks.
- Simular meses.
- Activar procesos de recuperación.
- Reconstruir motores completos.
- Leer mundos privados para construir clasificaciones públicas.

El MVP debe poder calcularse a partir de datos persistidos y consultas eficientes.

No se utilizará `state_json` como fuente del estado actual.

No se crearán tablas, índices, proyecciones ni migraciones durante R0.

## 10. Mundos de desafíos

Los mundos de desafíos tienen una ruta de persistencia distinta.

No se incluirán automáticamente en las clasificaciones públicas normales.

Su eventual inclusión requerirá una decisión de diseño independiente que defina elegibilidad, privacidad y semántica.

## 11. Etapas futuras

- R0: contrato y auditoría documental.
- I1: implementación de las cuatro clasificaciones del MVP, previa validación de fuentes y eficiencia.
- I2: evaluación de nuevas métricas y, si corresponde, instrumentación durable.
- I3: estadísticas históricas y bélicas únicamente cuando exista evidencia completa y verificable.

Ninguna etapa de implementación queda autorizada por la aceptación de R0.

## 12. Criterios de aceptación

R0 podrá aceptarse cuando:

- El MVP contenga únicamente las cuatro clasificaciones definidas.
- Cada métrica tenga fuente, semántica y dirección de orden explícitas.
- La clasificación por antigüedad permanezca condicionada a validar datos históricos reales antes de I1.
- `months_simulated` se identifique como progreso durable registrado.
- Se documente la posible falta de utilidad de mapas más grandes si sus dimensiones son constantes.
- Se aplique la elegibilidad de mundos públicos y no eliminados.
- Se excluyan los mundos de desafíos.
- Se defina `world_id ASC` como desempate determinista.
- Se documenten las restricciones de privacidad y rendimiento.
- No se dependa de `state_json` como estado actual.
- No se prometa reconstrucción histórica donde falten eventos.
- No se hayan modificado código, modelos, migraciones ni pruebas.

## 13. Riesgos y decisiones pendientes

Antes de I1 deberán verificarse:

- Que `created_at` tenga formato y semántica comparables entre mundos. Esta condición no pudo verificarse con la base local disponible, que contiene cero mundos. Antes de implementar esta clasificación en I1 deberá inspeccionarse una base representativa con registros reales. Si los valores no son comparables, la clasificación deberá aplazarse o requerir una decisión de diseño independiente.
- Que `months_simulated` pueda utilizarse como progreso durable registrado, con su limitación documentada.
- Que las dimensiones de mapa varíen lo suficiente para justificar la clasificación.
- Que `land_pct` esté disponible y tenga una semántica consistente.
- Que las consultas y cursores sean eficientes y deterministas.

Las métricas de población, reinos, guerras, bajas y récords históricos permanecen aplazadas.

## 14. Estado de esta fase

F7-F-R0 es exclusivamente documental.

No autoriza implementación, cambios de esquema, pruebas, modificaciones de código, commits ni push.

Al finalizar, verificar que el único archivo nuevo o modificado sea este documento.

