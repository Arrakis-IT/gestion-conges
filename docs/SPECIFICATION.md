# Especificación: Arrakis IT - Gestion des congés

Documento de referencia del proyecto. Las decisiones posteriores a la versión inicial están
incorporadas en las secciones correspondientes (en particular 2, 4, 12 y 17).

Aplicación web multi-consultorio para gestionar las vacaciones y ausencias del personal de
consultorios médicos en Luxemburgo. La app hermana `Arrakis-IT/planificateur-gardes` es la
referencia de arquitectura, estructura, autenticación, emails, PDF, Docker, CI, estilo visual y
documentación. Si algo de allí contradice este documento, manda este documento.

**Convenciones**

- Conventional Commits. Los commits terminan con `Co-Authored-By: Claude <noreply@anthropic.com>`.
- Licencia AGPL-3.0-or-later y cabeceras SPDX en los ficheros Python nuevos.
- Código, nombres de tablas y comentarios en inglés. Interfaz, emails e informes en francés.
- El repositorio es público: nunca incluyas secretos, IP, datos reales de personas ni de
  consultorios. Los datos de ejemplo son ficticios.

## 1. Identidad

| Elemento | Valor |
|---|---|
| Nombre visible | Arrakis IT - Gestion des congés |
| URL | `https://conges.arrakis.lu` |
| Repositorio | `Arrakis-IT/gestion-conges` |
| Remitente | `conges@conges.arrakis.lu`, por MailerSend (SMTP) |
| Zona horaria | `Europe/Luxembourg` |

## 2. Stack

FastAPI, HTMX, Jinja2, PostgreSQL en contenedor propio, Alembic, Poetry, Docker Compose e imagen
publicada en ghcr.io. Web adaptada a móvil e instalable como PWA.

- **Traducciones:** todos los textos (pantallas, emails, PDF, Excel, errores) pasan por un sistema
  de traducción desde el primer día. Solo se entrega francés, pero añadir un idioma no debe exigir
  cambios en el código.
- **Tareas programadas:** un comando diario idempotente. Ejecutarlo dos veces no duplica avisos ni
  borrados.
- **Horas:** `Decimal` y `NUMERIC`, nunca `float`. Conserva la precisión en los cálculos y redondea
  a 2 decimales solo al mostrar.
- **Emails:** envío por SMTP (MailerSend), reutilizando el código de la app hermana.

## 3. Roles

| Rol | Puede | No puede |
|---|---|---|
| **Superadmin (Arrakis)** | Crear, suspender y reactivar consultorios; crear o sustituir a su administrador; ver número de empleados y última actividad | Ver fichas, saldos o ausencias de empleados |
| **Administrador** (uno por consultorio) | Configurar el consultorio, gestionar empleados, validar solicitudes, registrar ausencias, cerrar el año, sacar informes | Tener saldo o solicitudes propias; ver otros consultorios |
| **Empleado** | Ver su saldo, solicitudes e historial; pedir vacaciones y permisos; declarar enfermedad | Ver saldos o tipos de ausencia de compañeros |

- Hay exactamente un administrador activo por consultorio. Sustituirlo desactiva al anterior,
  cierra sus sesiones y conserva su nombre en el historial.
- Un email corresponde a una sola cuenta en toda la plataforma.
- El primer superadmin se crea por línea de comandos.

**Aislamiento:** toda consulta a datos de un consultorio se filtra por consultorio en una capa
común, no pantalla a pantalla. Incluye pruebas que intenten acceder a datos de otro consultorio
cambiando identificadores en cada ruta, informes y descargas incluidos. La respuesta debe ser 404.

## 4. Acceso

- Email y contraseña, con hash Argon2id. Sin registro abierto.
- Al dar de alta a alguien, recibe un enlace para crear su contraseña. El administrador nunca la
  conoce. El mismo mecanismo sirve para recuperarla.
- Los enlaces son de un solo uso y caducan: 7 días el de alta, 1 hora el de recuperación. Se guarda
  solo el hash del token. Abrir el enlace muestra una página con un botón; el token se consume al
  enviar el formulario (POST), para que los filtros de correo no lo gasten.
- La recuperación responde igual exista o no la cuenta.
- Sesiones en servidor, revocables: 90 días para empleados y 30 para administradores. Opción
  «cerrar todas las sesiones». Cambiar la contraseña cierra las demás.
- Superadmin: TOTP obligatorio, códigos de recuperación y sesión de 12 horas.
- Límite de intentos por cuenta y por IP. La app va detrás de Cloudflare y de un proxy inverso:
  obtén la IP real solo de proxies de confianza configurados.
- **Cloudflare Turnstile** en el inicio de sesión y en la recuperación de contraseña (solo ahí),
  además de los límites de intentos.
- **Condiciones generales de uso (CGU):** aceptación obligatoria, como en la app hermana. Se guardan
  por usuario la versión aceptada y la fecha; si cambia la versión, se vuelve a pedir la aceptación
  antes de seguir usando la app. El texto está marcado como pendiente de redactar.
- Protección CSRF, cookies `Secure`, `HttpOnly` y `SameSite=Lax`, CSP y cabeceras de seguridad
  habituales.

## 5. Datos que se configuran

**Consultorio:** nombre, puestos, días anuales por defecto (26), método de festivos a tiempo
parcial (6.3), visibilidad entre compañeros (sección 9), plazo de conservación (sección 12).

**Puesto:** nombre y, opcionalmente, mínimo de personas presentes.

**Empleado:**

- Nombre, email y puesto.
- Fecha de contratación y, en su caso, de fin de contrato.
- Días de vacaciones al año: por defecto los del consultorio, modificable por empleado.
- Horario semanal, con fecha de inicio de vigencia. Se guarda el histórico; un cambio de contrato
  crea un horario nuevo y nunca altera el pasado.
- Fecha de arranque en la app y saldos iniciales (sección 8).

**Horario:** horas de lunes a domingo y, para cada día trabajado, presencia en jornada completa,
solo mañana o solo tarde. El porcentaje de jornada se calcula solo (horas semanales / 40) y es
informativo. Diseña el modelo para poder añadir semanas alternas A/B más adelante, pero no las
implementes.

## 6. Motor de cálculo

Implementa el motor como módulo puro, sin base de datos ni web, con pruebas exhaustivas. Todos los
saldos van en **horas**. En pantalla se muestran también en días equivalentes de 8 h: «104 h (13
jours de 8 h)».

### 6.1 Derecho anual

- `derecho anual = días anuales × horas semanales / 5`. Con 26 días: 208 h a 40 h/semana, 104 h a
  20 h/semana.
- Se devenga 1/12 por mes. En los meses de alta y de baja, el mes cuenta entero si hay más de 15
  días naturales de contrato; si no, no cuenta.
- El permiso parental a tiempo completo no devenga: se aplica la misma regla de más de 15 días
  activos en el mes. El parental a tiempo parcial se registra como un cambio de horario.
- Enfermedad, maternidad, acogida y permisos extraordinarios sí devengan.
- Si el horario cambia durante un mes, usa la media de horas semanales de ese mes, ponderada por
  días naturales.
- El derecho del año está disponible desde el 1 de enero. Durante los 3 primeros meses de contrato,
  muestra al administrador un aviso al validar (la ley exige 3 meses de trabajo salvo acuerdo), sin
  bloquear.

### 6.2 Festivos legales

Se calculan en la app, sin API externa. Son 11:

- **Fijos:** 1 de enero, 1 de mayo, 9 de mayo, 23 de junio, 15 de agosto, 1 de noviembre, 25 y 26
  de diciembre.
- **Según la Pascua:** lunes de Pascua (+1 día), Ascensión (+39) y lunes de Pentecostés (+50).

Define cada festivo con año de inicio y de fin de vigencia, para poder adaptar un cambio legal en un
solo sitio. Dos festivos pueden coincidir el mismo día (9 de mayo de 2024): conserva siempre las 11
entradas.

### 6.3 Días compensatorios

Para cada festivo dentro del contrato, con `media = horas semanales vigentes ese día / 5`:

| Situación del empleado ese día | Compensatorio generado |
|---|---|
| No trabaja (fin de semana o día libre) | `media` |
| Trabaja más de 4 h | Nada; día libre pagado |
| Trabaja 4 h o menos | `media / 2` |
| Segundo festivo el mismo día, trabaja más de 4 h | `media` |
| Segundo festivo el mismo día, trabaja 4 h o menos | `media / 2` |
| Segundo festivo el mismo día, no trabaja | `media` (dos en total) |

**Tope para tiempo parcial** (menos de 40 h semanales), método de la ITM:

1. `cupo anual` = suma de `media` para cada festivo del contrato en ese año. En un año completo
   equivale a 11 × horas semanales / 5.
2. Resta las horas de los festivos del año que caen en días trabajados. Un mismo día solo se resta
   una vez.
3. Lo que queda (mínimo 0) se reparte por orden cronológico entre los compensatorios hasta
   agotarlo. El último puede ser parcial.

El consultorio puede elegir entre **con tope (ITM)**, por defecto, y **sin tope**, más favorable.
A 40 h o más nunca hay tope.

**Cambio de horario durante el año (decisión por defecto, sección 17):** los compensatorios de los
festivos anteriores a la fecha de vigencia del nuevo horario quedan congelados; solo se recalculan
los posteriores, con el cupo restante. El tope se aplica a los festivos de los días con menos de
40 h semanales.

**Uso y caducidad**

- Se pueden gastar desde el día del festivo y durante 3 meses.
- El administrador puede ampliar el plazo, indicando motivo: hasta el 31 de diciembre, o hasta el
  31 de marzo del año siguiente si el festivo es de noviembre o diciembre.
- No se generan durante un permiso parental a tiempo completo. Sí durante enfermedad o maternidad.

### 6.4 Consumo

- Solo se descuentan días que el empleado trabajaría. Los festivos dentro de unas vacaciones no
  descuentan.
- Un día completo gasta las horas de ese día; medio día, la mitad. En días con presencia solo de
  mañana o de tarde, solo se puede pedir el día completo.
- Los saldos son bolsas con periodo de validez: derecho anual (1 de enero a 31 de diciembre),
  traspasos y compensatorios. Cada día de vacaciones se cubre con bolsas válidas **en esa fecha**,
  primero la que antes caduca.
- Un mismo día puede combinar bolsas. Ejemplo: media jornada de 4 h = 2,4 h de compensatorio +
  1,6 h de vacaciones.
- Las solicitudes pendientes reservan saldo; las aprobadas lo descuentan.
- Muestra siempre el desglose por bolsa, con su caducidad.

### 6.5 Casos de prueba obligatorios

**Festivos** (día/mes)

| Año | Lunes de Pascua | Ascensión | Lunes de Pentecostés |
|---|---|---|---|
| 2024 | 01/04 | 09/05 | 20/05 |
| 2026 | 06/04 | 14/05 | 25/05 |
| 2027 | 29/03 | 06/05 | 17/05 |
| 2028 | 17/04 | 25/05 | 05/06 |
| 2029 | 02/04 | 10/05 | 21/05 |

**Compensatorios en un año completo**

| Año | Horario | Derecho | Con tope | Sin tope |
|---|---|---|---|---|
| 2026 | L-V 8 h | 208 | 32 | 32 |
| 2027 | L-V 8 h | 208 | 40 | 40 |
| 2024 | L-V 8 h | 208 | 16 | 16 |
| 2027 | L-J 10 h | 208 | 48 | 48 |
| 2027 | L 8, M 8, J 4 | 104 | 16 | 30 |
| 2027 | M-V 8 h | 166,4 | 46,4 | 51,2 |
| 2024 | M-V 8 h | 166,4 | 22,4 | 32 |
| 2027 | L 8, X 4 | 62,4 | 0 | 18 |
| 2027 | L-V 4 h | 104 | 20 | 32 |

Reparto exacto con tope para comprobar el orden (M = martes, X = miércoles):

- 2024, M-V 8 h: 01/01 → 6,4; 01/04 → 6,4; 09/05 → 6,4; 20/05 → 3,2; 23/06 → 0.
- 2027, L 8, M 8, J 4: 01/01 → 4; 01/05 → 4; 06/05 → 2; 09/05 → 4; 23/06 → 2; resto → 0.

**Prorrateo a 40 h:** contratación el 10/03 → 10 meses, 173,33 h. El 16/03 → 10 meses. El 17/03 →
9 meses, 156 h.

Además: cambio de horario a mitad de año, baja a mitad de año, parental a tiempo completo,
vacaciones a caballo entre dos años, bolsa que caduca en mitad de unas vacaciones y años
bisiestos.

## 7. Ausencias y solicitudes

### 7.1 Tipos

| Tipo | Quién la introduce | ¿Descuenta vacaciones? |
|---|---|---|
| Vacaciones (incluye compensatorios) | Empleado pide y administrador valida; o administrador directamente | Sí |
| Permiso extraordinario (boda, mudanza, fallecimiento…) | Empleado pide y administrador valida; o administrador | No |
| Enfermedad o accidente | Empleado declara y administrador confirma; o administrador | No |
| Maternidad, acogida, parental | Solo administrador | No |

No hay contadores legales de permisos extraordinarios ni adjuntos. No se guardan diagnósticos ni
certificados.

### 7.2 Vacaciones

- Se pide un periodo, con opción de media jornada (mañana o tarde) en el primer y el último día.
  Antes de enviar, el empleado ve las horas que gasta y el saldo restante.
- Estados: pendiente, aprobada, rechazada, anulada. El rechazo exige un motivo, visible para el
  empleado.
- El empleado anula libremente una solicitud pendiente. Anular una aprobada requiere la validación
  del administrador.
- El empleado no puede enviar una solicitud sin saldo suficiente ni solapada con otra suya. El
  administrador puede registrar un saldo negativo si lo confirma expresamente.
- Revalida saldo y solapamientos al aprobar, dentro de una transacción.

### 7.3 Pantalla de validación

Es la pantalla más importante para el administrador: debe ver de un vistazo, también en el móvil,
si procede aprobar. Muestra:

- Días pedidos, horas, saldo restante y fecha de envío.
- Compañeros **del mismo puesto** ausentes o con solicitud en esas fechas, día por día,
  distinguiendo «validée» y «en attente», con la fecha de envío de cada solicitud.
- Un semáforo por día y para el conjunto:
  - **Verde:** nadie del mismo puesto coincide.
  - **Ámbar:** alguien coincide, pero se respeta el mínimo, o el puesto no tiene mínimo
    configurado.
  - **Rojo:** al aprobarla, quedarían menos personas que el mínimo del puesto.
- El color va acompañado de texto o icono.

Reglas:

- El semáforo se calcula por media jornada: mañana y tarde no se solapan.
- El mínimo se compara con quienes trabajan ese día según su horario, descontando ausencias
  aprobadas de cualquier tipo y enfermedades declaradas. Las vacaciones pendientes cuentan como
  coincidencia, pero no como ausencia.
- Nunca bloquea: decide el administrador.
- Si hay coincidencia, el rechazo propone un motivo editable: «Autre absence au même poste du X au
  Y». No nombra al compañero ni el tipo.

### 7.4 Enfermedad

- El empleado indica inicio y fin prevista. El administrador la confirma, corrige o amplía. No es
  una aprobación: usa «confirmer», no «approuver».
- La pantalla avisa, de forma visible, de que declararla aquí **no sustituye** el aviso al
  empleador ni el envío del certificado médico.
- Cuando se confirma una enfermedad que coincide con vacaciones aprobadas, esos días se devuelven
  al saldo.

### 7.5 Historial

Registra quién hizo qué y cuándo: solicitudes, decisiones, cambios de horario, saldos,
ampliaciones, cierres y descargas. No se puede editar desde la app.

## 8. Arranque, cierre de año y salida

### 8.1 Arranque

Al dar de alta a un empleado que ya trabajaba, el administrador indica la fecha de arranque y:

- Horas de vacaciones traspasadas del año anterior, con fecha límite.
- Horas compensatorias pendientes, cada una con su caducidad.
- Horas de vacaciones ya tomadas ese año antes del arranque, si no arranca el 1 de enero.

La app genera compensatorios solo para festivos a partir de esa fecha, pero calcula el tope de la
sección 6.3 con el año completo. Las vacaciones ya acordadas se registran como aprobadas.

### 8.2 Cierre y traspaso

- El 1 de diciembre, email al empleado y al administrador con el saldo pendiente.
- Desde el 1 de enero, el administrador ve una propuesta por empleado con horas, motivo y fecha
  límite. **Nada se traspasa ni se pierde sin su confirmación.** Mientras tanto, esas horas
  aparecen como «en attente de décision» y no se pueden gastar.

| Motivo propuesto | Se detecta por | Límite |
|---|---|---|
| Primer año de trabajo | Contratado en el año que se cierra; requiere petición del empleado, que puede hacerla en la app | 31 de diciembre |
| Maternidad, acogida o parental | Ausencia registrada en el año | 31 de marzo |
| Enfermedad o accidente | Ausencia registrada en el año | Sin fecha legal fija: la indica el administrador |
| Necesidades del servicio o deseos de otros empleados | Solicitudes rechazadas en el año | 31 de marzo |
| Ninguno | — | El administrador decide si lo concede y hasta cuándo |

- Si concurren varios motivos, muéstralos todos y propone el más favorable para el empleado.
- El administrador puede corregir horas, motivo y fecha. La decisión queda en el historial y el
  empleado recibe un email.
- Un año cerrado queda congelado. Corregirlo exige un ajuste explícito y motivado.

### 8.3 Fin de contrato

El administrador indica la fecha. La app recalcula el derecho, muestra el saldo final (horas por
compensar o tomadas de más), avisa de ausencias posteriores y desactiva el acceso al terminar ese
día. No calcula importes.

## 9. Qué ven los compañeros

Configurable por consultorio:

- **Aviso anónimo** (por defecto): al elegir fechas, el empleado ve «ya hay una ausencia en tu
  puesto esos días», sin nombres.
- **Calendario del equipo:** nombres y fechas de ausencias aprobadas o confirmadas.
- **Nada.**

En ningún caso se muestra el tipo de ausencia: solo «absent(e)». Compruébalo también en el HTML y
en las respuestas parciales de HTMX, no solo en lo visible.

## 10. Emails

- Alta y recuperación de contraseña.
- Solicitud nueva, al administrador. Decisión, al empleado. Anulación, a quien corresponda.
- Enfermedad declarada, al administrador.
- Saldo que caduca: 30 y 7 días antes, al empleado; agrupa varios saldos en un solo email.
- Saldo de fin de año, resultado del cierre y borrado próximo de datos.

Los emails **no mencionan** enfermedad ni ningún tipo de ausencia salvo vacaciones: en esos casos
dicen «une absence» y enlazan a la app. Un fallo de envío no debe deshacer la operación; se
reintenta y queda visible para el administrador.

## 11. Informes (solo administrador)

- **Ficha anual por empleado, PDF:** derecho, traspasos, compensatorios, días tomados y saldo, con
  espacio para firmas.
- **Resumen del equipo, Excel:** por mes o por año, horas por empleado y tipo de ausencia.

Cada descarga queda en el historial. En el Excel, neutraliza los textos que puedan interpretarse
como fórmulas.

## 12. Protección de datos

- Una baja por enfermedad es un dato de salud. Solo ven el tipo el administrador y el propio
  empleado.
- Los registros técnicos no contienen nombres, emails, tipos de ausencia ni tokens.
- Al terminar el contrato, la ficha se archiva. Pasado el plazo del consultorio (3 años por
  defecto, contados desde el fin de contrato) se borra automáticamente, incluidos sus datos en el
  historial.
- 30 días antes del borrado, email al administrador con opción de descargar la ficha en PDF.
- Página de información sobre el tratamiento de datos y CGU, con los textos legales marcados como
  pendientes de redactar. No los inventes.
- Sin analítica ni fuentes externas. Únicos servicios de terceros, igual que en la app de las
  guardias:
  - **Cloudflare Turnstile**, solo en el inicio de sesión y la recuperación de contraseña. Es el
    único origen externo que autoriza la CSP (script e iframe), y solo cuando está activado.
  - **Sentry** (opcional, desactivado si `SENTRY_DSN` está vacío), solo en el servidor y en la
    **región UE** (la app rechaza un DSN de otra región). Con sentry-sdk 3, la opción
    `data_collection` sustituye a `send_default_pii` e `include_local_variables` y por defecto lo
    recoge todo, así que se configura **todo desactivado**: sin datos de usuario, cookies,
    cabeceras, parámetros de consulta, cuerpos de petición, variables locales, líneas de código,
    datos de consultas SQL ni cargas de colas, GraphQL, IA o MCP; sin trazas ni perfiles. Además,
    `before_send` elimina petición, usuario y servidor, y filtra cualquier email, IP, token,
    nombre (valores entre comillas, detalles de PostgreSQL y el nombre y email del usuario de la
    petición) o tipo de ausencia (en cualquier idioma del catálogo), y descarta las migas de
    consultas SQL. Una prueba verifica la configuración efectiva del cliente y que un error real
    con datos personales en la petición no envía ninguno. Si Sentry no puede iniciarse, la app
    arranca igualmente sin él. Sin SDK de navegador: la CSP no cambia.

## 13. Interfaz

- Móvil primero para el empleado: saldo y botón «Demander un congé» visibles al abrir.
- El administrador entra a lo pendiente: solicitudes, enfermedades por confirmar, saldos por
  caducar y cierres.
- Calendario mensual del equipo para el administrador, filtrable por puesto, con los festivos.
- Coherente con la app de las guardias. Contraste suficiente, uso con teclado y ningún dato
  transmitido solo por color.
- La PWA no guarda en caché páginas con datos personales.

## 14. Fases

1. **Base:** estructura, Docker, CI, modelo de datos, traducciones.
2. **Motor de cálculo** con todas las pruebas de la sección 6.5. No sigas hasta que pasen.
3. **Acceso y panel de Arrakis:** cuentas, TOTP, consultorios, aislamiento.
4. **Consultorio y empleados:** puestos, horarios, saldos iniciales.
5. **Solicitudes y ausencias:** flujo completo, semáforo, emails, calendario.
6. **Cierre de año, caducidades y fin de contrato.**
7. **Informes, conservación de datos y PWA.**
8. **Entrega:** revisión de seguridad, documentación y versión etiquetada.

## 15. Entregables

- Código con pruebas y CI en verde.
- `docker-compose.yml` de producción que usa la imagen de ghcr.io, sin publicar PostgreSQL, con
  comprobaciones de estado y contenedor sin root.
- `.env.example` comentado.
- `README`, `CHANGELOG` y guía de despliegue: variables, proxy inverso, migraciones, creación del
  superadmin, tarea diaria, copia y restauración de la base de datos, y actualización.
- Comando para cargar un consultorio ficticio de demostración, bloqueado en producción.

## 16. Fuera de alcance en esta versión

Semanas alternas o turnos variables, horas sueltas, sincronización con calendarios, importación
desde Excel, adjuntos, varios administradores por consultorio, cálculo de nóminas, recargos por
trabajar en festivo y contadores legales de permisos extraordinarios.

## 17. Decisiones tomadas por defecto

No proceden de la ley ni de una petición expresa. Se mantienen fáciles de cambiar y se recogen en
el README:

- Media ponderada por días cuando el horario cambia a mitad de mes.
- `media / 2` como valor de la media jornada compensatoria. La ITM reconoce la media jornada, pero
  en el ejemplo consultado no se vio su equivalencia en horas.
- «Primer año de trabajo» interpretado como el año natural de contratación.
- Horas pendientes de decisión bloqueadas hasta el cierre.
- Anulación de vacaciones aprobadas sujeta a validación.
- Duración de los enlaces y de la sesión del superadmin.
- Tope ITM con cambio de horario durante el año: compensatorios de festivos anteriores a la fecha
  de vigencia del cambio congelados; solo se recalculan los posteriores con el cupo restante. El
  tope se aplica a los festivos de días con menos de 40 h semanales.
- Validez de los compensatorios: desde el festivo hasta la misma fecha tres meses después,
  inclusive (1 de enero → 1 de abril; ajustada a fin de mes).
- Festivos durante un permiso parental a tiempo completo: no generan compensatorio y no
  cuentan en el cupo ITM.
- Semáforo: el rojo (por debajo del mínimo) prevalece aunque ningún compañero coincida.
- Bolsas que caducan el mismo día: primero compensatorios, luego traspasos, luego derecho anual.
- Media mensual de horas semanales: ponderada sobre los días activos del mes (en contrato y sin
  parental a tiempo completo) que tienen horario.
- Los emails con enlace (alta, recuperación) se envían directamente y no pasan por la cola de
  envío, donde el token quedaría en claro en la base de datos. Una invitación fallida queda
  visible para el superadmin, que puede reenviarla.
- Las CGU se piden a administradores y empleados, no al superadmin.
- Las páginas de otro rol responden 404, igual que los datos de otro consultorio.
- Horarios: la primera versión empieza en la fecha de contratación. Una versión solo se puede
  corregir o borrar mientras ninguna ausencia pendiente o aprobada caiga en su periodo y ningún
  año cerrado la cubra (errores de alta); después solo se añaden versiones nuevas.
- Fecha de arranque: obligatoria si la contratación es anterior al día en que se da de alta al
  empleado en la app (propuesta: 1 de enero del año en curso, editable, nunca anterior a la
  contratación). Si la contratación es ese día o posterior, el arranque es la contratación y no
  se pide. Así la app nunca calcula años que no ha seguido. Los empleados creados antes sin
  arranque recibieron por migración el 1 de enero del año en curso (o la contratación si es
  posterior, o si ya tenían saldos iniciales, que se introdujeron respecto a ella) y su ficha
  muestra un aviso hasta que el administrador la guarda.
- Saldos iniciales: utilizables desde la fecha de arranque. Las vacaciones ya tomadas exigen un
  arranque posterior al 1 de enero y a la contratación. El traspaso
  corresponde al año anterior al arranque; las vacaciones ya tomadas se restan del derecho del
  año de arranque y solo se admiten si el arranque no es el 1 de enero. La fecha de arranque no
  se puede cambiar mientras existan saldos iniciales.
- Antes del año de arranque no se calcula derecho anual ni compensatorios: solo cuentan los
  saldos iniciales. Con un arranque futuro, el disponible de hoy es 0 y la ficha indica desde
  cuándo se hace el seguimiento. En el año de arranque el derecho es el del año completo (menos
  las vacaciones ya tomadas) y los compensatorios cuentan desde el arranque, con el tope ITM
  calculado sobre el año completo.
- Selector de año en la ficha y en la pantalla de inicio: desde el año de arranque hasta el año siguiente al actual, sin límite hacia atrás (lo acota la
  conservación de datos). Años pasados en solo consulta, con el saldo al 31 de diciembre. Sin
  selector si solo hay un año; botones hasta 4 años y desplegable a partir de 5. Un año fuera
  del rango muestra el año actual; si el actual tampoco está (arranque en un año futuro), el
  de arranque, con el disponible de hoy a 0.
- Borrado de un empleado: solo si nunca ha activado su cuenta y no tiene ninguna solicitud ni
  ausencia, de ningún estado (alta por error). Queda en el historial sin datos personales,
  invalida la invitación y elimina horarios y saldos iniciales. En los demás casos, fin de
  contrato.
- Los parámetros del consultorio (días por defecto, método de festivos) se aplican a todos los
  años no cerrados; los cerrados conservan su instantánea. Cambiarlos pide una confirmación que
  avisa del recálculo y de posibles saldos negativos.
- «Última actividad» del panel de Arrakis: la última página vista por cualquier cuenta del
  consultorio. «Número de empleados»: fichas no archivadas.
- Solicitudes del empleado: vacaciones y permisos desde hoy (antes de enviar ve las horas y el
  saldo restante el primer día); la enfermedad, cualquier día del contrato. Medias jornadas en
  todos los tipos. Una ausencia dura como máximo tres años. Las vacaciones anteriores al
  arranque son saldo inicial, no ausencias; un año cerrado no admite ausencias nuevas.
- Solapamientos: nunca dos ausencias del mismo empleado en la misma media jornada, salvo una
  enfermedad dentro de unas vacaciones (pendientes o aprobadas), que las devuelve al
  confirmarse.
- Anulaciones: el empleado anula una solicitud pendiente o una enfermedad declarada y pide la
  anulación de vacaciones o permisos aprobados que no han terminado; una enfermedad confirmada
  o un permiso familiar solo los anula el administrador, que puede anular cualquier ausencia
  aprobada.
- Ausencias registradas por el administrador (cualquier tipo, también fechas pasadas): quedan
  aprobadas (la enfermedad, confirmada) y el empleado recibe un email. Aprobar o registrar por
  encima del saldo exige marcar la casilla de saldo negativo. El saldo tras aprobar no cuenta
  las demás solicitudes pendientes del empleado; la pantalla de validación las muestra al lado
  (número, horas y saldo si se aprobaran todas), solo como información.
- Compañeros: en el modo «aviso anónimo», el aviso («Il y a déjà une absence ou une demande à
  votre poste ces jours-là») cuenta las ausencias aprobadas o confirmadas y las solicitudes
  pendientes o enfermedades declaradas de compañeros del mismo puesto. En el modo «calendario
  del equipo», el calendario (todo el equipo, con nombres, solo «absent(e)») muestra solo
  ausencias aprobadas o confirmadas.
- Cola de emails: los emails de ausencias se guardan en la misma transacción y los envía un
  proceso de la app cada 30 s (`OUTBOX_INTERVAL_SECONDS`; `python -m app.cli send-emails` hace
  una pasada). Reintentos a 1 min, 5 min, 15 min, 1 h, 3 h, 6 h y luego cada 12 h, hasta
  `MAIL_MAX_ATTEMPTS` (8); después aparece como fallido en el inicio del administrador, con
  «Renvoyer».
- Selector de fechas: el empleado puede elegir desde hoy (solicitudes) o desde el 1 de enero
  del año anterior (enfermedad); el administrador, desde el 1 de enero del año anterior;
  siempre dentro del contrato y hasta 18 meses después del mes en curso. Los días no
  laborables no pueden ser primer ni último día, pero sí quedar dentro del tramo. Los días
  trabajados solo por la mañana o por la tarde se marcan (no admiten media jornada). Sin
  JavaScript, los campos de fecha de siempre (sin estos límites en el navegador; el servidor
  aplica las mismas reglas).
- Un día con varias ausencias del mismo empleado (una enfermedad dentro de unas vacaciones)
  muestra una sola, en este orden: aprobada (o enfermedad confirmada) antes que pendiente;
  después la enfermedad antes que cualquier otro tipo; después la más antigua. Se aplica a
  los calendarios, a los compañeros de la pantalla de validación y se aplicará a la ficha
  anual y al Excel (fase 7) (`app/engine/display.py`).
- Anulación directa por el administrador: solo desde la ficha del empleado, con
  confirmación. La pantalla de una petición de anulación solo ofrece aceptarla o rechazarla.
- Récapitulatif en vivo: se recalcula al cambiar fechas, medias jornadas o tipo, y el botón de
  envío solo envía lo último que se ha calculado; si no coincide, se muestra el nuevo
  récapitulatif sin enviar nada.

## 18. Fuentes legales

- Festivos: <https://guichet.public.lu/fr/entreprises/ressources-humaines/conditions-travail/gestion/travail-jours-feries.html>
- Festivos a tiempo parcial (ITM): <https://itm.public.lu/fr/questions-reponses/droit-travail/jours-feries-legaux/a/a12.html>
- Vacaciones anuales: <https://guichet.public.lu/fr/entreprises/ressources-humaines/conges/annuel/conge-annuel.html>
