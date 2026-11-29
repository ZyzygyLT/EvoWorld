# F7-G.1 — Límites operativos y recuperación

**Estado:** guía de límites para revisión; no constituye autorización de despliegue ni aceptación de G.1.  
**Fecha:** 2026-11-29

## Alcance comprobado

G.1 implementa almacenamiento durable del reloj, emisión transaccional de ticks, cambio auditable de cadencia y lease con fencing. Las pruebas de CI cubren SQLite y PostgreSQL 16, concurrencia entre sesiones y procesos independientes, rollback de emisión, vencimiento/renovación y recuperación del backlog mediante un servicio nuevo.

La prueba denominada `test_postgresql_service_restart_reacquires_and_drains_durable_backlog` reconstruye el servicio y vuelve a ejecutar `ensure_schema()` dentro del mismo proceso. No es un ensayo de terminación abrupta y arranque de un proceso OS nuevo. La prueba multiproceso compite por una lease, pero todos los procesos comparten el mismo runner/host y la misma base PostgreSQL.

## Restricciones para despliegue

- No desplegar varios coordinadores activos basándose en un lock de memoria. La autoridad es la fila durable `simulation_clock` y su fencing token.
- PostgreSQL es el backend de referencia para coordinación entre procesos/hosts. Las pruebas actuales no certifican particiones de red, failover de PostgreSQL, replicación, ni recuperación multi-host.
- SQLite puede serializar escritores mediante `BEGIN IMMEDIATE`, pero esta etapa no valida un despliegue distribuido de SQLite ni su comportamiento bajo almacenamiento de red.
- La lease predeterminada del servicio es de 15 segundos. G.1 no entrega todavía un proceso coordinador residente, política de renovación/reintentos, supervisión ni endpoint operativo; no interpretar el valor por defecto como configuración de producción ya validada.
- El backlog se conserva en `simulation_clock` y `simulation_clock_ticks`. Una restauración debe preservar coherentemente ambas tablas y el singleton; no reconstruir la secuencia desde la hora actual.
- Un salto hacia delante de la hora de DB materializa backlog en lotes de hasta 500; el resto permanece pendiente para llamadas posteriores. Un retroceso de reloj puede retrasar ticks, pero no debe rebobinar la frontera durable.

## Recuperación manual / incidentes

1. Detener o aislar el coordinador anterior antes de iniciar una intervención. No borrar ni reinicializar `simulation_clock` para resolver una lease vencida.
2. Verificar la hora UTC de la base y revisar `lease_owner`, `lease_until_us`, `fencing_token`, `last_issued_sequence` y `next_tick_at_us`.
3. Confirmar que `simulation_clock_ticks.sequence` es contigua hasta `last_issued_sequence` y que sus `scheduled_at_us` corresponden a las fronteras esperadas.
4. Permitir que un coordinador legítimo adquiera una lease vencida; el fencing token debe aumentar cuando cambia el propietario.
5. No declarar el mundo recuperado solo porque se emitieron ticks: el procesamiento por mundo/cursor y la integración del fencing global son G.2 y posteriores.
6. Registrar incidente, causa, cambios manuales y evidencia antes de cualquier reparación de datos. No editar ni eliminar filas históricas de ticks para “corregir” el atraso.

## Observabilidad pendiente

Antes de aceptar G.1 para operación continua deben definirse y probarse, al menos:

- antigüedad de la frontera pendiente y tamaño del backlog;
- propietario, vencimiento y cambios del fencing token;
- errores de adquisición/renovación y pérdida de lease;
- ticks emitidos por lote y duración transaccional;
- alertas ante regresión de reloj o backlog creciente;
- procedimiento de backup/restore y prueba de restauración.

## No cubierto / no afirmar

- Caída abrupta del proceso entre adquisición, emisión y confirmación.
- Reinicio real del proceso con backlog y lease persistidos.
- Partición de red, pérdida de conectividad a DB, failover o multi-host.
- Disponibilidad/continuidad del coordinador residente y su renovación automática.
- Fencing global dentro de la transacción T2 del motor por mundo.
- Scheduler por mundo, catch-up y compatibilidad de pausa/velocidad.

Estos puntos permanecen como brechas; no se consideran aprobados por la suite actual.