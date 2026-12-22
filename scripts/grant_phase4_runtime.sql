-- Ejecutar solo con rol administrador y -v runtime_role=NOMBRE.
BEGIN;
GRANT SELECT (alert_threshold) ON public.ew_providers TO :"runtime_role";
GRANT SELECT (payload) ON public.backgroundcheck_requests TO :"runtime_role";
GRANT SELECT, INSERT ON public.ew_provider_balance TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE ON public.ew_alert_state TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON public.ew_pending_balance TO :"runtime_role";
SELECT format('GRANT USAGE ON SEQUENCE %s TO %I',
              pg_get_serial_sequence('public.ew_provider_balance', 'id'),
              :'runtime_role') \gexec
COMMIT;
