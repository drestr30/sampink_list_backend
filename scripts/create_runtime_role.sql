-- Ejecutar solo con rol administrador y -v runtime_role=NOMBRE.
-- El rol se crea a nivel del servidor, sin contrasena; asignarla por canal seguro.
BEGIN;

CREATE ROLE :"runtime_role" LOGIN;
GRANT USAGE ON SCHEMA public TO :"runtime_role";
GRANT SELECT (id, active) ON public.ew_tenants TO :"runtime_role";
GRANT SELECT (tenant_id, key_prefix, secret_hash, revoked_at)
    ON public.ew_api_keys TO :"runtime_role";
GRANT SELECT (id, tenant_id, document, typedoc, jobid, status, result_id),
      UPDATE (status, status_response, result_id)
    ON public.backgroundcheck_requests TO :"runtime_role";
GRANT SELECT (checkid, response_payload),
      INSERT (checkid, document, jobid, hallazgos_altos, hallazgos_medios,
              hallazgos_bajos, response_payload, timestamp)
    ON public.backgroundcheck_results TO :"runtime_role";
SELECT format('GRANT USAGE ON SEQUENCE %s TO %I',
              pg_get_serial_sequence('public.backgroundcheck_results', 'id'),
              :'runtime_role') \gexec

COMMIT;
