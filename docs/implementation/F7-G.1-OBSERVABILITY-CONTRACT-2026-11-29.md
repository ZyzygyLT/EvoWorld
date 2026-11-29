# F7-G.1 — Contrato de observabilidad del reloj global

**Estado:** contrato técnico propuesto; instrumentación y alertas aún no implementadas.  
**Fecha:** 2026-11-29  
**Alcance:** daemon del reloj global, sin scheduler por mundo ni integración T2.

## 1. Objetivo

Permitir detectar pérdida de liderazgo, reloj detenido, backlog creciente, errores repetidos y degradación transaccional antes de que afecten la continuidad de la simulación. La observabilidad no puede convertirse en autoridad: PostgreSQL sigue siendo la fuente durable de tiempo, secuencia, lease y fencing.

El daemon actual emite logs de adquisición, pérdida y errores, pero no expone métricas operativas ni health/readiness probes. El proyecto tampoco declara una biblioteca de métricas. No se agrega ahora un exporter ni un servidor HTTP: el mecanismo de exposición depende del destino de despliegue, todavía no definido.

## 2. Señales mínimas

Las métricas deben derivarse del estado durable o de contadores locales claramente identificados. Los nombres son contractuales/propuestos, no métricas ya disponibles.

| Señal | Tipo | Fuente / definición |
|---|---|---|
| worldsim_global_clock_coordinator_state | gauge etiquetado | Estado local: starting, follower, leader, stopping, stopped, failed. Un solo valor activo. |
| worldsim_global_clock_lease_valid | gauge | 1 solo si el proceso cree tener lease y su última renovación fue confirmada; no sustituye la validación SQL de cada operación. |
| worldsim_global_clock_lease_remaining_seconds | gauge | Diferencia entre lease_until_us durable y hora DB actual, nunca reloj local como autoridad. |
| worldsim_global_clock_fencing_token | gauge | Token durable observado; no usar owner como label. |
| worldsim_global_clock_next_tick_age_seconds | gauge | max(0, db_now - next_tick_at_us); mide antigüedad de la frontera pendiente. |
| worldsim_global_clock_backlog_ticks | gauge | Número de fronteras vencidas aún no materializadas, calculado respetando la cadencia durable; documentar si es estimado o exacto. |
| worldsim_global_clock_ticks_issued_total | counter | Ticks confirmados por el servicio, no intentos ni filas aún no confirmadas. |
| worldsim_global_clock_issue_batch_size | histogram | Cantidad confirmada por transacción. |
| worldsim_global_clock_transaction_duration_seconds | histogram | Duración de las operaciones SQL de lease y emisión, separadas por operación. |
| worldsim_global_clock_operation_errors_total | counter | Errores por operación y clase normalizada; no etiquetar por mensaje libre/SQL. |
| worldsim_global_clock_lease_events_total | counter | Adquisición, renovación, pérdida, expiración y liberación. |

No incluir owner, username, world_id, fencing token ni excepciones completas como labels: producirían cardinalidad ilimitada o filtrarían identificadores. El fencing token puede ser un valor gauge, nunca una dimensión.

## 3. Logs estructurados

Cada evento debe incluir event, timestamp_utc, process_instance_id, state, operation, duration_ms cuando corresponda y fencing_token cuando sea pertinente. Los eventos mínimos:

- coordinator_started, coordinator_stopped, coordinator_failed;
- lease_acquired, lease_renewed, lease_lost, lease_released;
- ticks_issued con secuencia inicial/final y tamaño del lote;
- clock_operation_failed con clase de error normalizada y stack trace en el log, no en labels;
- shutdown_release_failed.

No registrar credenciales, DSN, contraseñas, tokens de sesión ni datos de usuario. Evitar volcar SQL con parámetros sensibles.

## 4. Health y readiness

Separar liveness de readiness:

- **Liveness:** el proceso/event loop responde; ser follower no es fallo.
- **Readiness del líder:** solo true si el proceso tiene lease local confirmada, aún no ha recibido stop y la última interacción durable no ha detectado pérdida. Esta señal es informativa; cada mutación debe seguir validando owner, fencing y expiración en PostgreSQL.
- **Readiness del servicio global:** no puede inferirse de un solo proceso follower. Debe consultar el estado durable y distinguir ausencia temporal de líder de fallo de DB.
- **Failed:** no readiness; requiere intervención o reinicio del proceso por supervisor.

No publicar un endpoint HTTP sin autenticarlo o exponer detalles de la base de datos. La implementación del probe/exporter debe elegirse junto con el entorno de despliegue.

## 5. Alertas iniciales propuestas

Los umbrales definitivos deben calibrarse con el intervalo global configurado y el SLA de producto. Como mínimo:

1. **Sin líder:** no existe lease vigente durante más de dos intervalos de renovación.
2. **Lease próxima a expirar:** remaining time inferior al tiempo de renovación más un margen operacional.
3. **Backlog creciendo:** backlog positivo y aumentando durante tres ventanas consecutivas; alertar también si la frontera más antigua supera el umbral operativo acordado.
4. **Reloj DB regresivo:** cualquier GlobalClockTimeRegression es alerta inmediata.
5. **Errores reiterados:** fallos de adquisición/renovación/emisión durante tres intentos consecutivos o durante una ventana acordada.
6. **Daemon FAILED / apagado incompleto:** alerta inmediata.
7. **Duración transaccional:** P95/P99 sostenidos que consuman una fracción significativa de la lease; no alertar por un único outlier.

No fijar un umbral absoluto de backlog independiente de interval_seconds: convertir ticks a atraso temporal permite comparar cadencias distintas.

## 6. Pruebas de aceptación de observabilidad

- Un líder emite métricas y eventos coherentes con el estado durable.
- Un follower informa follower sin disparar alerta de proceso caído.
- Expiración, pérdida de lease y takeover actualizan estado/eventos y fencing.
- Una partición DB incrementa errores y no informa readiness de líder.
- Un backlog persistente incrementa antigüedad y tamaño; al drenarlo ambas señales decrecen.
- Un fallo durante shutdown deja estado FAILED y genera evento/alerta.
- Las métricas no contienen labels de cardinalidad ilimitada ni datos sensibles.
- Las señales no pueden habilitar operaciones ni sustituir las comprobaciones de fencing.

## 7. Decisiones pendientes del despliegue

Antes de implementar el exporter, health endpoint y alertas reales, confirmar el entorno destino (systemd/VM, Docker Compose, Kubernetes u otro PaaS), el colector/stack de métricas y el sistema de alertas. No asumir un supervisor o puerto. La instrumentación interna y los logs estructurados pueden prepararse sin acoplar el coordinador a un proveedor.

## 8. Estado

Este documento define qué observar y cómo probarlo; no afirma que las señales existan hoy. Observabilidad operacional sigue siendo un bloqueo de G.1. No activar el daemon en producción, no integrar el reloj al lifespan HTTP y no iniciar G.2 hasta implementar y validar el contrato y completar la aceptación global.
