# F7-F-I1 — Diseño técnico: Clasificaciones globales de mundos

**Estado:** Diseño técnico consolidado — pendiente de auditoría y aceptación formal.  
**Documento base:** `F7-F-R0-DEF.IN.md` (aceptado el 2026-11-27).  
**Alcance:** Diseño de implementación; no acredita código implementado ni pruebas ejecutadas.

## 1. Objetivo

Definir el diseño técnico de las clasificaciones globales públicas de mundos de EvoWorld, respetando el contrato F7-F-R0 y las decisiones posteriores aceptadas.

Se implementarán inicialmente tres clasificaciones:

1. Mayor progreso durable registrado.
2. Mapas más grandes.
3. Mayor porcentaje de tierra.

La clasificación de mundos más antiguos permanece definida contractualmente, pero desactivada hasta validar la comparabilidad histórica de `WorldRow.created_at` con una base representativa.

## 2. Trazabilidad respecto de R0

Este documento precisa decisiones posteriores sin modificar ni reemplazar el contrato R0.

- R0 conserva las cuatro clasificaciones del MVP.
- La decisión posterior condiciona la activación de `oldest` a evidencia histórica real.
- Las dimensiones de mapa varían entre mundos; por tanto, la clasificación por superficie conserva utilidad comparativa.
- Las tres clasificaciones iniciales utilizan exclusivamente datos persistidos.
- No se incorporan métricas de jugadores, reinos, guerras ni desafíos.

## 3. Endpoints

| Endpoint | Métrica | Estado inicial |
|---|---|---|
| `GET /api/rankings/oldest` | `created_at ASC` | Desactivado hasta validar datos históricos |
| `GET /api/rankings/progress` | `months_simulated DESC` | Implementable |
| `GET /api/rankings/map-size` | `width * height DESC` | Implementable |
| `GET /api/rankings/land` | `land_pct DESC` | Implementable |

Parámetros:

- `limit`: cantidad de resultados solicitados.
- `cursor`: cursor opaco para continuar la navegación.

Límites:

- Valor predeterminado: 20.
- Mínimo: 1.
- Máximo: 100.

Los parámetros de consulta inválidos deben rechazarse mediante HTTP 400.

La aplicación ya dispone del handler global RequestValidationError de DEC16, que transforma los errores de validación de parámetros en HTTP 400 en lugar del 422 predeterminado de FastAPI. La implementación de rankings reutilizará este comportamiento existente; no añadirá otro handler global ni alterará la clasificación de errores de las rutas existentes.

La ruta `oldest` no debe presentar datos no validados como si fueran una clasificación confiable. Su activación requiere una decisión posterior basada en evidencia de una base representativa.

## 4. Elegibilidad

Todas las consultas deben aplicar las condiciones de elegibilidad antes de ordenar y paginar:

- `WorldRow.visibility == "public"`.
- `WorldRow.deleted_at IS NULL`.
- Exclusión de mundos pertenecientes a desafíos.

La exclusión de desafíos se implementará mediante `NOT EXISTS` sobre `ChallengeParticipantRow`, relacionando:

`ChallengeParticipantRow.world_id == WorldRow.id`.

No se utilizará `mode` para identificar desafíos: el modo `league` también existe en mundos normales.

La relación `challenge_participants.world_id` dispone de una restricción UNIQUE, que proporciona el índice necesario para esta comprobación.

No se deben consultar mundos privados para construir resultados públicos.

## 5. Métricas y validaciones

### 5.1 Progreso durable

Fuente: `WorldRow.months_simulated`.

- Tipo: entero.
- Orden: descendente.
- Desempate: `WorldRow.id ASC`.
- Se excluyen valores NULL.
- Se excluyen valores negativos.

La métrica representa el progreso durable registrado en la base de datos. Puede quedar atrasada respecto del motor entre checkpoints.

No debe iniciarse un runner ni solicitarse un checkpoint para actualizar la clasificación.

No se impondrá un máximo de 12000: ese límite corresponde a la creación inicial y no demuestra un límite del progreso acumulado.

### 5.2 Superficie del mapa

Fuentes: `WorldRow.width` y `WorldRow.height`.

Métrica:

`width * height`

- Tipo: entero.
- Orden: descendente.
- Desempate: `WorldRow.id ASC`.
- Se excluyen dimensiones NULL.
- Se validan dimensiones dentro de los rangos establecidos por la creación de mundos: width entre 32 y 1024; height entre 32 y 512.

El producto máximo dentro de esos rangos es 524288 celdas.

No se utiliza `state_json` para obtener dimensiones.

### 5.3 Porcentaje de tierra

Fuente: `WorldRow.land_pct`.

- Tipo: Float.
- Orden: descendente.
- Desempate: `WorldRow.id ASC`.
- Se excluyen valores NULL.
- Se admiten únicamente valores finitos dentro del intervalo 0–100.

La métrica representa el porcentaje de celdas de tierra registrado para el mundo. No representa territorio controlado.

La validación debe rechazar NaN e infinitos.

### 5.4 Antigüedad

Fuente: `WorldRow.created_at`.

Orden previsto: ascendente, con `WorldRow.id ASC` como desempate.

No se implementará ni activará hasta demostrar que los valores históricos son comparables y ordenables consistentemente en una base representativa con mundos reales.

El formato de escritura actual no constituye evidencia suficiente sobre todos los registros históricos.

## 6. Ordenamiento y paginación

Se utilizará paginación keyset, nunca OFFSET.

Ordenamientos:

| Ranking | Orden |
|---|---|
| progress | `months_simulated DESC, id ASC` |
| map-size | `(width * height) DESC, id ASC` |
| land | `land_pct DESC, id ASC` |
| oldest | `created_at ASC, id ASC` — condicionado |

Para métricas descendentes, la continuación después del último resultado será conceptualmente:

`metric < last_metric OR (metric == last_metric AND id > last_id)`.

Para antigüedad, si se habilita, la continuación será ascendente:

`created_at > last_created_at OR (created_at == last_created_at AND id > last_id)`.

Las consultas utilizarán `limit + 1` para determinar si existe una página siguiente.

El cursor se genera utilizando el último resultado efectivamente entregado, no la fila adicional usada para detectar continuidad.

## 7. Cursor firmado

Se implementará un cursor opaco, versionado y firmado con HMAC-SHA256.

Formato:

`r1.<body_base64url>.<signature_base64url>`

El cuerpo contiene:

- Versión del formato.
- Identificador de la clasificación.
- Valor de la métrica del último resultado.
- Identificador interno del último mundo.
- Huella del contexto de paginación.

La huella vincula el cursor, como mínimo, con la clasificación y el límite solicitado.

No se admiten cambios de clasificación ni de límite al reutilizar un cursor.

### 7.1 Secreto

Variable dedicada:

`WORLDSIM_RANKING_CURSOR_SECRET`

Fallback:

`SNAPSHOT_SECRET`.

En despliegues multiproceso debe configurarse un secreto compartido y estable para que todos los procesos puedan validar los mismos cursores.

Si cambia el secreto, los cursores anteriores dejan de ser válidos.

### 7.2 Validación

- Longitud máxima del token: 2048 caracteres.
- Versión y estructura estrictas.
- Firma HMAC-SHA256.
- Comparación de firmas mediante `hmac.compare_digest`.
- Validación estricta de tipos; los booleanos no deben aceptarse como enteros.
- Validación estricta del identificador de mundo: entero entre 1 y `2**63 - 1`, inclusive. No se aceptan booleanos como enteros.
- Validación de la clasificación y de la huella.
- Rechazo de valores métricos fuera de rango o no finitos.
- Rechazo HTTP 400 para cursores malformados, manipulados o incompatibles.

El cursor de `land` representará el Float mediante `float.hex()` para conservar exactamente el valor binary64. Al leerlo se utilizará `float.fromhex()` y se validará que el resultado sea finito y esté entre 0 y 100.

Los cursores no tendrán caducidad temporal. Su validez depende de la firma, el formato y la compatibilidad del contexto.

## 8. Consistencia entre páginas

La navegación ofrece consistencia de mejor esfuerzo.

No se implementarán snapshots, tablas auxiliares ni infraestructura para congelar el ranking durante toda la navegación.

Si una métrica cambia entre solicitudes, un mundo puede cambiar de posición y producir saltos o duplicados entre páginas.

Esta limitación es deliberada y debe quedar documentada para consumidores de la API.

El cursor garantiza continuidad keyset según los valores recibidos, no una fotografía inmutable de todos los mundos.

## 9. Representación pública

La respuesta utilizará una proyección pública específica para rankings.

No se reutilizará indiscriminadamente una representación interna ni se devolverá `state_json`.

No se expondrán:

- Identificadores internos de propietarios.
- Datos privados.
- Estado completo del motor.
- Datos de reinos o crónicas.
- Información de desafíos excluidos.

El identificador interno del mundo no se presentará como métrica ni como dato clasificatorio. Se permite incluirlo exclusivamente como localizador público para acceder al mundo mediante la ruta existente `/api/worlds/{world_id}`.

El mismo identificador seguirá utilizándose internamente para ordenar y construir cursores.

La respuesta deberá incluir la clasificación, su métrica y la información pública estrictamente necesaria para acceder al mundo público correspondiente.

Las allowlists públicas existentes no se ampliarán como efecto colateral de esta implementación.

## 10. Restricciones de ejecución y arquitectura

Las consultas deben operar exclusivamente sobre datos persistidos.

Está prohibido:

- Iniciar runners.
- Ejecutar ticks.
- Simular meses.
- Activar recuperación de mundos.
- Reconstruir motores.
- Forzar checkpoints.
- Leer `state_json` como fuente de estado actual.

La lectura de progreso utilizará `months_simulated` persistido, aunque esté atrasado entre checkpoints.

No se crearán tablas adicionales, snapshots ni proyecciones para los rankings.

## 11. Índices y rendimiento

No se agregarán índices nuevos en la implementación inicial.

Se aprovechará el índice único existente sobre `ChallengeParticipantRow.world_id` para la exclusión de desafíos.

Los índices candidatos sobre métricas de ranking quedan condicionados a mediciones reales:

- `months_simulated`.
- `land_pct`.
- Dimensiones del mapa o expresión de superficie.
- `created_at`, únicamente si se habilita antigüedad.

Antes de introducir índices deberán evaluarse consultas y planes de ejecución con una base representativa.

No se crearán migraciones especulativas ni se afirmará una mejora de rendimiento sin mediciones.

## 12. Pruebas requeridas para la implementación

La futura implementación deberá incluir pruebas de:

1. Elegibilidad pública y exclusión de mundos eliminados.
2. Exclusión de mundos de desafíos mediante `challenge_participants`.
3. Exclusión de métricas NULL e inválidas.
4. Orden descendente y desempates por ID ascendente.
5. Paginación keyset sin OFFSET.
6. Continuación correcta cuando hay empates.
7. Límite predeterminado, mínimo y máximo.
8. Cursor válido, manipulado, truncado, demasiado largo e incompatible.
9. Cambio de clasificación o límite con cursor anterior.
10. Firma HMAC y validación estricta de tipos.
11. Representación exacta de `land_pct` con `float.hex()`.
12. Ausencia de datos privados y de `state_json` en la respuesta.
13. Ausencia de inicio de runners, ticks o recuperación durante las consultas.
14. Comportamiento best effort ante cambios entre páginas.

Las pruebas de antigüedad solo se incorporarán cuando exista evidencia representativa y se autorice su activación.

## 13. Riesgos y limitaciones conocidas

- `months_simulated` puede quedar atrasado entre checkpoints.
- Los valores de ranking pueden cambiar entre páginas.
- No existe una base representativa con mundos reales disponible en el repositorio auditado.
- `created_at` histórico no está validado.
- No hay índices específicos de ranking; su necesidad debe medirse antes de agregarlos.
- No se garantiza una clasificación histórica completa más allá de las fuentes persistidas disponibles.

## 14. Fuera de alcance

No se incluyen:

- Rankings de jugadores.
- F7-D Level 2.
- Población o cantidad de reinos.
- Territorio controlado.
- Guerras, batallas, bajas o muertes.
- Récords históricos.
- Puntajes combinados.
- Snapshots de navegación.
- Índices o migraciones anticipadas.
- Cambios en la simulación.
- Modificaciones de las API públicas existentes fuera de las cuatro rutas definidas.

## 15. Criterios de aceptación de I1

I1 podrá aceptarse cuando:

- Las tres clasificaciones iniciales tengan consultas y métricas inequívocas.
- `oldest` permanezca desactivada hasta validar datos históricos.
- La elegibilidad se aplique antes de ordenar y paginar.
- Los desafíos se excluyan mediante `challenge_participants`.
- Los valores NULL e inválidos se excluyan según las reglas de cada métrica.
- Los desempates utilicen `world_id ASC`.
- La paginación sea keyset.
- El cursor `r1` esté firmado y validado estrictamente.
- El cursor de tierra conserve la representación exacta del Float.
- La respuesta respete la privacidad de F7-A.
- Las consultas no activen runners ni simulaciones.
- No se incorporen índices especulativos.
- Las limitaciones de consistencia y rendimiento estén documentadas.
- La implementación y las pruebas se evalúen por separado de la aceptación documental.

## 16. Estado y autorización

Este documento consolida el diseño técnico de F7-F-I1.

Su redacción no demuestra que la implementación exista, que las pruebas hayan sido ejecutadas ni que la etapa esté aceptada.

La implementación debe comenzar únicamente después de la auditoría y aceptación formal de I1.

No se modifican R0, `IMPLEMENTATION_STATUS.md`, código, modelos, migraciones, base de datos ni pruebas como parte de este documento.