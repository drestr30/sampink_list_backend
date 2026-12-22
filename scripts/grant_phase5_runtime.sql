-- Ejecutar solo con rol administrador y -v runtime_role=NOMBRE.
BEGIN;
GRANT SELECT, INSERT, UPDATE ON public.ew_reuse_windows TO :"runtime_role";
GRANT SELECT (estimated_credits), UPDATE (estimated_credits, payload)
    ON public.backgroundcheck_requests TO :"runtime_role";
COMMIT;
