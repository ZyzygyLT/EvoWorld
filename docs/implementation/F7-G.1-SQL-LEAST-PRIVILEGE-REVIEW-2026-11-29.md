# F7-G.1 — Revisión de privilegios mínimos del rol SQL

**Estado:** grants mínimos ejercitados con rol PostgreSQL temporal en CI; revisión de despliegue/roles heredados aún pendiente.  
**Fecha:** 2026-11-29  
**Base revisada:** rama `work/solo-world-reliability-2026-11-28`; prueba validada en commit `dfbfc92e71ae4e8da0f9a7ed987988bc26ef2113`.

## 1. Hallazgo

El código y los documentos revisados no definen un rol PostgreSQL dedicado al coordinador ni una prueba de sus permisos efectivos. La guía operativa ya exige que el rol de servicio no pueda ejecutar `TRUNCATE`/`DROP` sobre el historial append-only, pero esto aún no está validado con grants reales.

El coordinador no debe ejecutar `ensure_schema()` en operación normal. La creación/alteración de tablas, índices y triggers corresponde a un rol de migración separado.

## 2. Matriz mínima propuesta

| Objeto | Privilegios del rol runtime | Motivo |
|---|---|---|
| `simulation_clock` | `SELECT`; `UPDATE` solo de `lease_owner`, `lease_until_us`, `fencing_token`, `updated_at_us`, `last_issued_sequence`, `next_tick_at_us`, `next_tick_interval_seconds`, `interval_seconds` | Leer snapshot y mutar únicamente lease, frontera, cadencia y secuencia; `epoch_at_us` queda inmutable para runtime. |
| `simulation_clock_ticks` | `SELECT, INSERT` | Consultar secuencia/historial y emitir ticks inmutables. |
| `simulation_clock_changes` | `SELECT, INSERT` | Consultar y registrar cambios auditables de cadencia. |
| `users` | `SELECT (id, is_admin)` | Validar que el actor que solicita cambio de cadencia sea administrador. |

No conceder al rol runtime:
- `CREATE` sobre la base o el esquema;
- `ALTER`, `DROP`, `TRUNCATE`, ni permisos de propietario;
- `UPDATE`/`DELETE` sobre `simulation_clock_ticks` o `simulation_clock_changes`;
- escritura sobre `users`;
- acceso a tablas de mundos, checkpoints u operaciones por mundo, que no forman parte de G.1.

Los triggers append-only deben permanecer instalados y activos; no sustituyen la revocación de privilegios.

## 3. Separación de identidades

1. **Rol migrador/propietario:** ejecuta `ensure_schema()` y las migraciones explícitas; no se usa para ejecutar el daemon.
2. **Rol runtime del coordinador:** solo los grants de la matriz; credencial separada, sin privilegios heredados amplios.
3. **Rol de aplicación:** separado del coordinador; no ampliar sus permisos como atajo.

En PostgreSQL, revisar también membresías heredadas, `PUBLIC`, privilegios de esquema y propiedad de objetos: un conjunto de grants restrictivo no sirve si el rol hereda permisos más amplios.

## 4. Validación necesaria antes de aceptar este punto

Crear un rol temporal de prueba con los grants mínimos y ejecutar contra PostgreSQL:
- camino normal: snapshot, adquisición/renovación/liberación de lease y emisión de ticks;
- cambio de cadencia por administrador y rechazo de usuario no administrador;
- comprobar que puede leer solo `users.id/is_admin` para esta ruta;
- verificar que `UPDATE`/`DELETE` de ticks/cambios, `TRUNCATE`, DDL y escritura en `users` fallan;
- verificar que los triggers append-only rechazan modificaciones aun ante intentos directos permitidos por otra identidad de prueba;
- confirmar que el rol runtime no puede ejecutar migraciones ni crear objetos.

La prueba debe usar PostgreSQL real y registrar la identidad SQL efectiva y los grants/membresías revisados. No basta con inspección de configuración o SQLite.

## 5. Conclusión

La matriz anterior es el mínimo esperado derivado del código actual, no una configuración ya desplegada. `tests/test_global_clock_least_privilege_postgres.py` crea un rol temporal, aplica grants de tabla/columna y prueba operaciones permitidas y denegadas contra PostgreSQL real. La validación permanece **abierta** hasta que CI ejecute la prueba con éxito y se revise su evidencia. No habilita producción ni inicia G.2.
