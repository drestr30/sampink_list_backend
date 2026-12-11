# Entity Watcher Backend

Backend de Azure Functions, PostgreSQL y TusDatos. Las rutas de negocio requieren `X-API-Key` y limitan las lecturas, consultas y sincronización al tenant. Las rutas legacy de usuarios y la sincronización global fueron retiradas.

La creación de consultas puede generar llamadas y cargos reales en TusDatos. No desplegar como reemplazo funcional hasta completar el corte y confirmar el contrato del proveedor.

## Consultas y consumo

`POST /api/backgroundCheck` requiere `provider`, `checks` y exactamente uno de `user_id` o `email`. Se valida todo el lote antes de llamar al proveedor. Antes de cada consulta se comprueba el saldo: si es cero se guarda como `pendiente_saldo` y se encola con el mismo ID; si no se puede validar, se responde 503 sin lanzar ni encolar esa consulta. Cada lanzamiento se guarda antes de llamar al proveedor; una respuesta `partial` identifica los elementos procesados. Un 403 no se encola automáticamente, pues el contrato individual de falta de créditos no está confirmado. Si un lanzamiento queda incierto, conservar su ID y conciliarlo manualmente: no relanzarlo automáticamente. El cobro permanece desconocido sin evidencia confirmada.

El timer revisa las solicitudes en espera una vez transcurridas 24 horas desde su encolamiento o última revisión. Si hay saldo vuelve a comprobarlo antes de cada lanzamiento y conserva el ID original. Una caída durante el envío deja la fila en `sending`; un resultado ambiguo la deja en `uncertain`. Ninguna se reintenta automáticamente: requieren conciliación interna. `GET /api/backgroundCheckSyncStatus` incluye `pending_balance` con los IDs en espera o envío del tenant. No hay monitoreo de saldo independiente de las consultas o la cola.

`GET /api/providers` solo devuelve los proveedores habilitados para el tenant. `GET /api/consumption` acepta `from`, `to`, `user_id` y `provider`; las fechas deben incluir zona horaria, con inicio inclusivo y fin exclusivo. El consumo actual e histórico se devuelve separado. Por decisión operativa, las fechas históricas sin zona se interpretan como UTC para filtrar, sin modificar los valores originales; esta suposición debe confirmarse antes de producción. `user_id` filtra identidades externas, sin fusionarlas con identidades legacy.

## Configuración

Configurar las variables de [.env.example](.env.example). La conexión PostgreSQL exige SSL por defecto; `PGSSLMODE=disable` es una excepción explícita solo para pruebas locales. Ejecutar las migraciones manualmente en orden, con respaldo probado y escritores detenidos; la fase 2 añade [003_auth.sql](migrations/003_auth.sql).

Un administrador debe aplicar los permisos adicionales de [grant_phase3_runtime.sql](scripts/grant_phase3_runtime.sql) al rol runtime: `psql -X -v ON_ERROR_STOP=1 -v runtime_role=NOMBRE -f scripts\grant_phase3_runtime.sql`. Configurar explícitamente las credenciales de TusDatos antes de lanzar consultas.

Para fase 4, aplicar [004_balance_queue.sql](migrations/004_balance_queue.sql) y después [grant_phase4_runtime.sql](scripts/grant_phase4_runtime.sql) con el mismo rol. Configurar `BALANCE_QUEUE_SCHEDULE` en el entorno del host (por defecto `0 */5 * * * *`), `AzureWebJobsStorage`, `BALANCE_QUEUE_ENABLED=false` y `AzureWebJobs.balance_queue.Disabled=true` hasta completar la configuración y las pruebas. Para habilitar, cambiar a `BALANCE_QUEUE_ENABLED=true` y `AzureWebJobs.balance_queue.Disabled=false`. La frecuencia del timer solo comprueba vencimientos, no acorta las 24 horas.

Las alertas son opcionales: establecer `ew_providers.alert_threshold`, `ACS_EMAIL_CONNECTION_STRING`, `ACS_EMAIL_SENDER` y `ACS_EMAIL_RECIPIENT` mediante configuración segura, no en Git. ACS requiere un remitente de dominio verificado. Se envía una alerta por episodio bajo el umbral; si falla se reintenta en la siguiente lectura. Una caída después del envío puede duplicarla. El estado `Succeeded` de ACS indica aceptación para procesamiento, no entrega al destinatario. No incluir datos personales de consultas en el correo.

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

La interfaz Swagger está disponible en `/api/docs`. La [documentación integral](DOCUMENTACION.md) describe el sistema legacy y debe leerse como referencia histórica.
