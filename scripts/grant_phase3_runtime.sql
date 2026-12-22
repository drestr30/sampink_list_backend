-- Ejecutar solo con rol administrador y -v runtime_role=NOMBRE.
BEGIN;

GRANT SELECT (id, code, name, active) ON public.ew_providers TO :"runtime_role";
GRANT SELECT (tenant_id, provider_id, enabled) ON public.ew_tenant_providers TO :"runtime_role";
GRANT SELECT (id, tenant_id, identity_kind, identity_value, created_at),
      INSERT (tenant_id, identity_kind, identity_value)
    ON public.ew_reference_users TO :"runtime_role";
GRANT SELECT (reference_user_id, provider_id, requested_at, legacy, charged, timestamp),
      INSERT (tenant_id, reference_user_id, provider_id, requested_at,
              document, typedoc, payload, jobid, status),
      UPDATE (jobid, response_code, response_content)
    ON public.backgroundcheck_requests TO :"runtime_role";
GRANT SELECT (id, document, jobid, hallazgos_altos, hallazgos_medios, hallazgos_bajos)
    ON public.backgroundcheck_results TO :"runtime_role";
SELECT format('GRANT USAGE ON SEQUENCE %s TO %I',
              pg_get_serial_sequence('public.ew_reference_users', 'id'),
              :'runtime_role') \gexec
SELECT format('GRANT USAGE ON SEQUENCE %s TO %I',
              pg_get_serial_sequence('public.backgroundcheck_requests', 'id'),
              :'runtime_role') \gexec

COMMIT;
