# EvoWorld — auditoría de versión jugable y cambio de prioridad

**Fecha:** 2026-11-29  
**Repositorio:** `ZyzygyLT/EvoWorld`  
**Rama auditada:** `work/solo-world-reliability-2026-11-28`  
**HEAD auditado:** `5aff1f6ea417f2985c19294b47d07e53904aeecc`  
**Rama de este informe:** `work/playable-first-audit-2026-11-29`  
**Alcance:** inspección estática de motor, modelos, API, cliente web, pruebas y documentación. No se modificó código de producto.

## 1. Dictamen ejecutivo

EvoWorld **ya es un prototipo avanzado y funcional de simulación de mundos**, pero todavía no debe describirse como un juego de estrategia completo.

La identidad que hoy expresa el propio producto es la de un **simulador/sandbox de civilizaciones autónomas**: el usuario crea un mundo, observa su evolución, inspecciona reinos, sigue la crónica y puede participar en una liga mediante la reclamación de un reino, predicciones y chat.

La mayor brecha no es la generación del mundo ni la simulación emergente: es cerrar una experiencia de usuario comprobable y decidir si la primera versión jugable seguirá siendo un simulador de observación/competición o si también permitirá gobernar directamente un reino.

**Recomendación:** priorizar una primera versión jugable como sandbox de simulación autónoma, aprovechando lo existente. No convertirla silenciosamente en un 4X ni añadir órdenes de gobierno, construcción o guerra sin un contrato de diseño específico.

## 2. Funcionalidad existente comprobada en el código

### 2.1 Mundo y creación

- Generación procedural determinista mediante seed.
- Tamaños Small 120×60, Medium 200×80 y Large 320×128.
- Variantes de mapa Normal, Pangea y Archipiélago.
- Configuración de cantidad de reinos civilizados, tribales y bestias.
- Selección aleatoria o manual de razas.
- Inicio desde el año cero o con años pre-simulados.
- Modos Single y League; duración configurable de temporada en League.
- Persistencia del mundo y checkpoint inicial atómico al crearlo.

### 2.2 Simulación autónoma

El motor `SimEngine` ya contiene sistemas para:

- Crecimiento demográfico, capacidad de asentamientos y expansión territorial.
- Fundación de aldeas, pueblos y ciudades.
- Migración y reasentamiento.
- Relaciones entre reinos, alianzas, tensión y guerras.
- Resolución de batallas, capturas, pérdidas y finalización de guerras.
- Rebeliones, colapso y absorción de reinos.
- Colonias e independencia.
- Líderes, sucesiones, héroes y notables.
- Progresión tecnológica por ramas y eras.
- Cambios de gobierno.
- Felicidad, cultura y rasgos heredables.
- Comercio entre reinos, fe y templos.
- Pestes y desastres naturales.
- Bestias, incursiones y cacería.
- Hitos y crónica histórica.

Los modelos y el motor contienen sistemas reales, no solo elementos visuales. Sin embargo, muchos de estos sistemas son decisiones autónomas de la simulación y no acciones del jugador.

### 2.3 Cliente web

La interfaz ya incluye:

- Lobby de creación y galería de mundos.
- Mapa Canvas con zoom/desplazamiento y capas de biomas, reinos, política y batallas.
- Controles de pausa y velocidades.
- Listado, clasificación y selección de reinos.
- Paneles de estadísticas, sitios, tecnología, política y población.
- Crónica con filtros.
- Timeline con navegación por snapshots históricos disponibles.
- Seguimiento de reino y foco de guerra.
- Comparador de reinos.
- Panel de sala con chat, predicciones, claims y standings.
- Exportación de mapa PNG y enlaces para compartir.
- Autenticación y selección de idioma.

### 2.4 Multijugador y competición existente

- Identidad anónima por mundo para mecanismos no competitivos existentes.
- Cuenta vinculada para atribuciones competitivas donde lo exige DEC21.
- Reclamar un reino en League.
- Puntuación y standings de temporada.
- Predicciones y chat por mundo.
- Galería pública, mundos propios, desafíos y rankings globales ya presentes en la rama auditada.

**Límite importante:** reclamar un reino no equivale hoy a gobernarlo. La reclamación atribuye la participación y sus puntos; no habilita órdenes sobre economía, construcción, diplomacia o ejército.

## 3. Brechas reales frente a un juego de estrategia controlado por el jugador

### 3.1 No existe todavía un ciclo de órdenes del jugador

El WebSocket acepta `speed`, `pause` y `selected`. No existe un contrato de comandos para que un jugador ordene, por ejemplo:

- Construir o mejorar asentamientos.
- Asignar políticas o prioridades de gobierno.
- Reclutar, mover o desplegar ejércitos.
- Declarar guerras, proponer tratados o gestionar alianzas manualmente.
- Establecer impuestos, presupuestos o prioridades productivas.

La IA/simulación decide autónomamente estos aspectos.

### 3.2 No existe una economía de gestión

El modelo `Kingdom` tiene población, ejército, felicidad, tecnología, comercio y otros atributos, pero no un sistema integral de tesorería, recursos almacenados, ingresos, gastos, mantenimiento, producción ni cadenas económicas controlables por el jugador.

El comercio actual aporta efectos a la simulación; no equivale a un mercado gestionable.

### 3.3 La experiencia Single es principalmente observacional

El propio selector de modo describe Single como observar la simulación, pausarla e inspeccionar reinos. League añade reclamación y puntuación, pero no órdenes de gobierno.

Por tanto, el producto ya permite jugar/experimentar como sandbox de observación, pero no como estrategia en la que el jugador toma decisiones para dirigir una civilización.

### 3.4 Validación de interfaz — actualización 2026-12-06

La brecha original de validación E2E fue atendida parcialmente en la rama de VJ-0.1:

- `pyproject.toml` declara el extra `e2e` con Playwright.
- `e2e/test_playable_flow.py` contiene 19 recorridos de navegador.
- Los recorridos cubren registro y creación, ejecución, salida y reapertura tras reinicio de API, Single/League, privacidad HTTP/WS, tutorial ES/EN, errores y reintentos de galería/creación, reconexión WebSocket y selección de razas habilitadas.
- También hay pruebas responsive a 390×844 para lobby, configuración y mundo abierto.
- La prueba táctil verifica tap, cambio fijo/libre y el ciclo de pointer capture durante un arrastre real.
- El commit `8763dea06499a3dd70abc09afbfbe395780be9f0` pasó los tres trabajos de CI: `web`, `playable-e2e` y `test` (ejecución 47723047475).

**Pendiente:** revisión visual/manual en navegador y dispositivos reales; las pruebas automatizadas no sustituyen esa inspección. La prueba táctil usa emulación Chromium, no certifica todos los navegadores ni hardware móvil.

### 3.5 Evolución durante indisponibilidad

El RecoveryCoordinator recupera y activa runners al iniciar el servidor. La simulación continúa mientras el proceso de servidor está activo, aunque no haya un jugador mirando el mundo. El catch-up del tiempo transcurrido mientras el servidor estuvo apagado depende del trabajo F7-G posterior y no debe considerarse una capacidad ya entregada por el reloj global: G.1 no está aceptada ni activada y G.2–G.6 no se han iniciado.

Para una primera versión local/de pruebas, esta limitación puede quedar documentada. No debe bloquear la entrega jugable inicial.

## 4. Definición recomendada de la primera versión jugable

### Objetivo VJ-0.1 — Sandbox de civilizaciones autónomas

Un usuario debe poder completar este recorrido sin intervención técnica:

1. Entrar y entender qué ofrece EvoWorld.
2. Crear un mundo con seed y configuración elegibles.
3. Ver el mundo generado y comenzar/detener/acelerar la simulación.
4. Identificar reinos, asentamientos, fronteras y conflictos en el mapa.
5. Seleccionar un reino y comprender su población, territorio, tecnología, gobierno, ejército e historia.
6. Seguir los acontecimientos en la crónica y navegar snapshots históricos.
7. Guardar el progreso, salir, volver al lobby y reabrir el mismo mundo.
8. Compartir un mundo público respetando las reglas de privacidad.
9. En modo League, reclamar un reino, participar en las funciones disponibles y consultar el resultado de la temporada.

Esta definición aprovecha la identidad y los sistemas existentes; no exige construir primero una economía 4X ni órdenes directas de gobierno.

### Fuera de alcance de VJ-0.1

- Control directo de políticas, construcción, ejército y diplomacia.
- Economía de recursos con tesorería, ingresos/gastos y cadenas productivas.
- Catch-up completo durante apagados prolongados.
- Alta disponibilidad multi-host, Kubernetes, métricas de producción y despliegue definitivo.
- Reabrir DEC19 o las etapas F7-A–F7-F ya aceptadas.

Si el objetivo de producto es que el jugador gobierne personalmente un reino, eso debe convertirse en una VJ-0.2/expansión de estrategia con contrato propio; no debe mezclarse con la aceptación de VJ-0.1.

## 5. Orden de trabajo recomendado

### P0 — Cerrar el recorrido jugable actual

- [x] Automatizar el recorrido lobby → creación → simulación → salida → reapertura, incluyendo reinicio de API.
- [x] Cubrir errores de carga, reintentos, sesión expirada y recuperación manual de WebSocket.
- [x] Añadir pruebas responsive de lobby, configuración y mundo abierto a 390×844.
- [x] Verificar interacciones táctiles del mapa mediante emulación Chromium.
- [ ] Completar revisión visual/manual en navegador y dispositivos reales.
- [ ] Terminar la revisión de consistencia de idioma y comprobar que el tutorial explica mapa, controles, reinos, crónica y League.

### P1 — Validación E2E y experiencia

- [x] Añadir pruebas reales de navegador para el recorrido crítico (19 pruebas en `e2e/test_playable_flow.py`).
- [x] Añadir pruebas de regresión de generación determinista para los tres tamaños del lobby (120×60, 200×80 y 320×128); CI #47731584383 pasó (`test_worldgen.py`). Esta cobertura es de motor, no un recorrido E2E de navegador.
- [x] Probar mundos pausados/en ejecución y reapertura tras reinicio del servidor.
- [x] Probar privacidad HTTP/WS: propietario, tercero en mundo público y tercero en mundo privado.
- [x] Cubrir League: creación, claim y standings; [ ] completar predicción, chat y fin de temporada si permanecen en el alcance de VJ-0.1.
- [x] Probar errores visibles y recuperación de conexiones WebSocket.

### P2 — Calidad de simulación y balance

- Ejecutar campañas deterministas largas con múltiples seeds y tamaños.
- Medir si población, expansión, guerras, tecnología y colapsos generan historias legibles y variadas.
- Detectar estrategias dominantes, estancamiento, extinciones prematuras y límites artificiales.
- Ajustar balance solo con evidencia reproducible y pruebas de regresión.
- Mejorar legibilidad de crónica y causalidad: que el usuario pueda entender por qué sucedió cada cambio importante.

### P3 — Criterios de aceptación de VJ-0.1

La primera versión jugable se considera candidata cuando:

- El recorrido crítico E2E funciona de principio a fin.
- No hay defectos críticos abiertos en creación, simulación, persistencia, mapa o reapertura.
- El mundo avanza de forma autónoma mientras el servidor está activo.
- El usuario puede comprender el estado y los cambios de un reino sin inspeccionar JSON ni logs.
- Los modos Single y League tienen objetivos y resultados claramente explicados.
- La suite de regresión relevante pasa y los fallos conocidos quedan explícitamente registrados.

## 6. Decisiones de gestión del proyecto

1. La prioridad inmediata es VJ-0.1, no cerrar toda la infraestructura F7-G.
2. F7-G queda conservada en su estado actual; no se revierte código ni evidencia.
3. No iniciar G.2–G.6 hasta que la prioridad jugable lo justifique.
4. No activar el coordinador global ni desplegar infraestructura de producción como requisito de VJ-0.1.
5. No modificar DEC19.
6. No reabrir F7-A–F7-F ni mezclar su alcance con este trabajo.
7. Los cambios de jugabilidad deben implementarse en una rama separada del PR #5 de confiabilidad.
8. No fusionar PRs ni activar producción sin autorización explícita.

## 7. Dictamen final

**Estado actual:** prototipo avanzado de simulación, con una base jugable de observación y competición, pero sin control estratégico directo del jugador y sin recorrido E2E de navegador demostrado.

**Siguiente trabajo autorizado:** completar P0 y P1 de VJ-0.1, corregir los defectos reales encontrados y después realizar campañas de balance P2. La infraestructura avanzada se retoma después de alcanzar una versión jugable estable.
