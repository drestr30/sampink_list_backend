# Entity Watcher Backend

Backend de Azure Functions, PostgreSQL y TusDatos. Las rutas de negocio requieren `X-API-Key` y limitan las lecturas, consultas y sincronización al tenant. Las rutas legacy de usuarios y la sincronización global fueron retiradas.

La creación de consultas puede generar llamadas y cargos reales en TusDatos. No desplegar como reemplazo funcional hasta completar el corte y confirmar el contrato del proveedor.

## Consultas y consumo

`POST /api/backgroundCheck` requiere `provider`, `checks` y exactamente uno de `user_id` o `email`. Se valida todo el lote antes de llamar al proveedor. Antes de cada consulta se comprueba el saldo: si es cero se guarda como `pendiente_saldo` y se encola con el mismo ID; si no se puede validar, se responde 503 sin lanzar ni encolar esa consulta. Cada lanzamiento se guarda antes de llamar al proveedor; una respuesta `partial` identifica los elementos procesados. El rechazo 403 específico por instrucción del titular y el 422 con detalle de validación son definitivos; otros 403 y respuestas ambiguas quedan inciertos. Ningún 403 se encola automáticamente: conservar el ID incierto y conciliarlo manualmente. El cobro confirmado permanece desconocido sin evidencia individual.

La lectura de saldo de TusDatos consulta `/plans/` sin seguir redirecciones y, si el proveedor devuelve una lista, utiliza únicamente el primer plan. Una lista vacía o datos inválidos se consideran un error; no se lanza la consulta. La fecha del plan en milisegundos se interpreta en UTC. Los fallos de saldo registran el motivo y el código HTTP, sin registrar credenciales.

Todos los lanzamientos envían y registran `force` explícito, `false` por defecto. La estimación separada usa una ventana compartida por cuenta, proveedor, tipo y documento, para todos los tenants y tipos de documento; `TUSDATOS_REUSE_WINDOW_HOURS` es un entero positivo y por defecto vale 6. Una aceptación forzada estima un crédito y reinicia la ventana; una reutilización no la extiende. Cada lanzamiento sigue llegando al proveedor y nunca reutiliza resultados locales de otros tenants. Las ventanas se coordinan entre instancias con un bloqueo de sesión y una reserva persistente; no se mantiene una transacción abierta durante HTTP. La cuenta se identifica por el hash de la URL base y el usuario configurados: todas las instancias que compartan cuenta deben usar los mismos valores y base de datos. Si un lanzamiento previo o el límite temporal son inciertos, se conserva la incertidumbre en lugar de inventar una estimación; una reserva interrumpida requiere conciliación administrativa. El historial previo y consultas externas pueden hacer que la estimación difiera del consumo real.

El timer revisa las solicitudes en espera una vez transcurridas 24 horas desde su encolamiento o última revisión. Si hay saldo vuelve a comprobarlo antes de cada lanzamiento y conserva el ID original. Una caída durante el envío deja la fila en `sending`; un resultado ambiguo la deja en `uncertain`. Ninguna se reintenta automáticamente: requieren conciliación interna. `GET /api/backgroundCheckSyncStatus` incluye `pending_balance` con los IDs en espera o envío del tenant. No hay monitoreo de saldo independiente de las consultas o la cola.

`GET /api/providers` solo devuelve los proveedores habilitados para el tenant. `GET /api/referenceUsers` lista todos sus actores, también los que no tienen consultas; acepta `identity_kind`, `search` literal insensible a mayúsculas, `limit` (1–100, por defecto 50) y `offset` (por defecto 0). `GET /api/consumption` acepta `from`, `to`, `user_id` y `provider`; las fechas deben incluir zona horaria, con inicio inclusivo y fin exclusivo. Conserva los campos de cobro confirmado y agrega `creditos_estimados`, `estimadas_sin_descuento` y `estimaciones_desconocidas`, que no son cargos confirmados. El consumo actual e histórico se devuelve separado; el historial no se recalcula. Por decisión operativa, las fechas históricas sin zona se interpretan como UTC para filtrar, sin modificar los valores originales; esta suposición debe confirmarse antes de producción. `user_id` filtra identidades externas, sin fusionarlas con identidades legacy.

Para conciliación global, un operador autorizado con permisos de lectura administrativa puede ejecutar `python -m scripts.consumption_report --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z --tenant sampi --provider tus-datos`. Todos los filtros son opcionales; las fechas requieren zona y forman el intervalo `[from,to)`. El resultado agrupa por tenant, proveedor e indicador `legacy`, y cuenta consultas, estados de cobro, estimaciones y `pendientes_saldo`. Este último cuenta el estado de solicitud, no prueba que un envío interrumpido no se haya ejecutado. No hay endpoint global. `purchase_amount - amount` es consumo observado del plan del proveedor; los snapshots actuales no identifican cuenta ni delimitan un período comparable, por lo que el reporte indica conciliación no disponible. No atribuir diferencias a un tenant.

## Configuración

Configurar las variables de [.env.example](.env.example). La conexión PostgreSQL exige SSL por defecto; `PGSSLMODE=disable` es una excepción explícita solo para pruebas locales. Ejecutar las migraciones manualmente en orden, con respaldo probado y escritores detenidos; la fase 2 añade [003_auth.sql](migrations/003_auth.sql).

La primera migración crea `public.ew_schema_migrations` y cada archivo registra su nombre dentro de la misma transacción que sus cambios. Consultar el historial antes de ejecutar migraciones:

```sql
SELECT name, applied_at FROM public.ew_schema_migrations ORDER BY name;
```

La tabla no ejecuta ni omite migraciones automáticamente; no volver a ejecutar archivos registrados. Ante un error, detenerse e investigarlo. Los scripts de permisos se ejecutan por separado y no aparecen en este historial.

Si una base ya tenía migraciones aplicadas antes de contar con esta tabla, no volver a ejecutar `001_model.sql`. Con escritores detenidos y después de verificar manualmente qué migraciones se aplicaron por completo, un administrador debe crear la tabla y registrar **solo** las migraciones verificadas. Por ejemplo, si se verificaron únicamente las dos primeras:

```sql
BEGIN;
CREATE TABLE public.ew_schema_migrations (
    name text PRIMARY KEY,
    applied_at timestamptz DEFAULT now()
);
INSERT INTO public.ew_schema_migrations (name, applied_at) VALUES
    ('001_model.sql', NULL),
    ('002_history.sql', NULL);
COMMIT;
```

El ejemplo solo se usa si la tabla aún no existe; adaptar la lista a la evidencia de esa base. `NULL` significa que se desconoce la fecha real de aplicación. Luego ejecutar en orden las migraciones pendientes, deteniéndose ante cualquier error.

Un administrador debe aplicar los permisos adicionales de [grant_phase3_runtime.sql](scripts/grant_phase3_runtime.sql) al rol runtime: `psql -X -v ON_ERROR_STOP=1 -v runtime_role=NOMBRE -f scripts\grant_phase3_runtime.sql`. Si ya se aplicó una versión anterior, volver a aplicar el script para otorgar lectura de `created_at` al listado. Configurar explícitamente las credenciales de TusDatos antes de lanzar consultas.

Para fase 4, aplicar [004_balance_queue.sql](migrations/004_balance_queue.sql) y después [grant_phase4_runtime.sql](scripts/grant_phase4_runtime.sql) con el mismo rol. Configurar `BALANCE_QUEUE_SCHEDULE` en el entorno del host (por defecto `0 0 * * * *`, cada hora), `AzureWebJobsStorage`, `BALANCE_QUEUE_ENABLED=false` y `AzureWebJobs.balance_queue.Disabled=true` hasta completar la configuración y las pruebas. Para habilitar, cambiar a `BALANCE_QUEUE_ENABLED=true` y `AzureWebJobs.balance_queue.Disabled=false`. La frecuencia del timer solo comprueba vencimientos, no acorta las 24 horas. Una configuración explícita de `BALANCE_QUEUE_SCHEDULE` prevalece sobre el valor por defecto.

Para estimaciones, ensayar y aplicar manualmente [005_estimated_consumption.sql](migrations/005_estimated_consumption.sql) y [grant_phase5_runtime.sql](scripts/grant_phase5_runtime.sql), en orden, antes de desplegar esta versión. Sin la migración y permisos, el lanzamiento y la consulta de consumo no funcionarán correctamente. Configurar `TUSDATOS_REUSE_WINDOW_HOURS` si se desea cambiar las 6 horas; un valor inválido impide lanzar y procesar la cola. La reserva de ventanas contiene documentos y debe protegerse con permisos de base de datos. No hay operación `/retry` implementada: no se registra una estimación de retry hasta que exista ese flujo.

Las alertas son opcionales: configurar `TUSDATOS_LOW_BALANCE_THRESHOLD` como entero no negativo en el entorno del host, junto con `ACS_EMAIL_CONNECTION_STRING`, `ACS_EMAIL_SENDER` y `ACS_EMAIL_RECIPIENT`, mediante configuración segura, no en Git. Si el umbral falta o es inválido, se registra el error y las consultas siguen funcionando sin alertas; reiniciar el proceso al modificarlo. Si falta alguna variable de ACS o está vacía, se omite el correo y se registra una advertencia; la alerta queda pendiente para la siguiente lectura. Para TusDatos se usa exclusivamente la variable, no `ew_providers.alert_threshold`. Se alerta cuando el saldo es **menor o igual** al umbral y el episodio termina solo cuando es mayor. ACS requiere un remitente de dominio verificado. Se envía una alerta por episodio; si falla se reintenta en la siguiente lectura. Una caída después del envío puede duplicarla. El estado `Succeeded` de ACS indica aceptación para procesamiento, no entrega al destinatario. No incluir datos personales de consultas en el correo.

Gestionar las claves con un rol autorizado distinto del runtime. En la copia local sin SSL:

```powershell
.\.venv\Scripts\Activate.ps1
$env:PGSSLMODE = "disable"
python -m scripts.manage_keys issue sampi
python -m scripts.manage_keys list sampi
python -m scripts.manage_keys revoke sampi <id>
Remove-Item Env:\PGSSLMODE
```

La emisión muestra el secreto una sola vez: entregarlo por canal seguro, sin guardarlo en logs ni argumentos. El listado no muestra hashes ni secretos. El rol runtime no debe poder consultar contraseñas legacy ni el archivo de duplicados.

Para crear un rol runtime nuevo sin contraseña, un administrador puede ejecutar `psql -X -v ON_ERROR_STOP=1 -v runtime_role=NOMBRE -f scripts\create_runtime_role.sql` sobre la base seleccionada. El rol se crea en el servidor completo, pero los permisos se otorgan en esa base; asignar su contraseña por un canal seguro y configurar sus credenciales en el runtime. Este rol cubre la fase 2 y requerirá permisos adicionales para fases posteriores.

Para Azure Functions local, los valores de `local.settings.json` prevalecen sobre `.env` en el proceso de la aplicación. Mantener ambos archivos fuera de Git y reservar las credenciales administrativas para la gestión de claves y migraciones.

Para iniciar el host local con el entorno virtual activado, ejecutar `func start`.

Para entregar la integración a un tenant, comparte la URL de su entorno terminada en `/api/docs` y entrega su `X-API-Key` por un canal seguro aparte. La guía Swagger cubre descubrimiento de proveedores, lanzamiento, seguimiento, descarga de resultados y consumo; solo los GET se pueden ejecutar desde la interfaz, para evitar lanzamientos accidentales. La especificación OpenAPI para importar en un cliente está en `/api/swagger.json`. En local, abre [Swagger](http://localhost:7071/api/docs) después de `func start`. La [documentación integral](DOCUMENTACION.md) describe el sistema legacy y debe leerse como referencia histórica.

## Ensayo y corte

Las pruebas de integración crean y eliminan una base local desechable; requieren credenciales administrativas locales en `.env`, credenciales runtime en `local.settings.json` y `psql`. No apuntarlas a producción. Para bloquear HTTP externo durante todo el ensayo:

```powershell
$env:EW_PHASE4_INTEGRATION = "1"
$env:EW_TEST_PSQL = "C:\Program Files\PostgreSQL\16\bin\psql.exe"
@'
import unittest
from unittest.mock import patch
with patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP forbidden")):
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestLoader().discover("tests"))
raise SystemExit(not result.wasSuccessful())
'@ | .\.venv\Scripts\python.exe -
Remove-Item Env:\EW_PHASE4_INTEGRATION, Env:\EW_TEST_PSQL
```

Para el corte real, coordinar primero la pausa y el drenaje con el consumidor, comprobar que no haya escritores, y crear y restaurar un respaldo reciente. Capturar los conteos e IDs reales antes de aplicar los SQL en orden. Si `002_history.sql` detecta resultados divergentes, detenerse y aprobar cada selección en esa misma base; las decisiones usadas en una copia de ensayo no autorizan decisiones en producción. Verificar los conteos, la conservación de IDs y el aislamiento antes de abrir tráfico. Mantener el timer deshabilitado hasta verificar el contrato y configurar ACS. Si ya hubo escrituras nuevas, conciliarlas antes de cualquier restauración; no relanzar consultas inciertas.
