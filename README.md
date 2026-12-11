# Entity Watcher Backend

Backend de Azure Functions, PostgreSQL y TusDatos. La fase 2 autentica las rutas de negocio mediante `X-API-Key` y limita las lecturas y la sincronización al tenant. Las rutas legacy de usuarios y la sincronización global fueron retiradas.

La creación de consultas responde 503 hasta implementar la fase 3. No desplegar como reemplazo funcional hasta completar el corte.

## Configuración

Configurar las variables de [.env.example](.env.example). La conexión PostgreSQL exige SSL por defecto; `PGSSLMODE=disable` es una excepción explícita solo para pruebas locales. Ejecutar las migraciones manualmente en orden, con respaldo probado y escritores detenidos; la fase 2 añade [003_auth.sql](migrations/003_auth.sql).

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

La interfaz Swagger está disponible en `/api/docs`. La [documentación integral](DOCUMENTACION.md) describe el sistema legacy y debe leerse como referencia histórica hasta completar la fase 3.
