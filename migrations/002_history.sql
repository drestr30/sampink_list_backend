-- Las divergencias solo en response_payload se resuelven con el timestamp mas
-- reciente y, en caso de empate, el ID mayor. Si falta algun timestamp o
-- difieren otros campos, se requiere una eleccion explicita y validada.
BEGIN;
SET LOCAL lock_timeout='5s';
CREATE TEMP TABLE IF NOT EXISTS ew_result_resolutions (
 checkid integer PRIMARY KEY,
 result_id integer UNIQUE NOT NULL
) ON COMMIT DROP;
LOCK TABLE public.backgroundcheck_user,public.backgroundcheck_requests,public.backgroundcheck_results IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
IF EXISTS(SELECT 1 FROM public.backgroundcheck_requests WHERE userid IS NULL OR status='procesando') OR EXISTS(SELECT 1 FROM public.backgroundcheck_results WHERE checkid IS NULL) THEN RAISE EXCEPTION 'Revisar pendientes o relaciones'; END IF;
IF EXISTS(SELECT 1 FROM public.backgroundcheck_user WHERE nullif(trim(provider),'') IS NOT NULL AND provider <> 'tus-datos') THEN RAISE EXCEPTION 'Proveedor historico no confirmado'; END IF;
IF EXISTS(SELECT 1 FROM pg_temp.ew_result_resolutions m LEFT JOIN public.backgroundcheck_results b ON b.checkid=m.checkid AND b.id=m.result_id WHERE b.id IS NULL) THEN RAISE EXCEPTION 'Resolucion de resultado invalida'; END IF;
END $$;
INSERT INTO pg_temp.ew_result_resolutions (checkid, result_id)
SELECT DISTINCT ON (b.checkid) b.checkid, b.id
FROM public.backgroundcheck_results b
JOIN (
 SELECT checkid
 FROM public.backgroundcheck_results
 GROUP BY checkid
 HAVING count(DISTINCT jsonb_build_array(document,jobid,hallazgos_altos,hallazgos_medios,hallazgos_bajos))=1
    AND count(DISTINCT jsonb_build_array(response_payload))>1
    AND count(*) FILTER (WHERE timestamp IS NULL)=0
) eligible ON eligible.checkid=b.checkid
ORDER BY b.checkid, b.timestamp DESC, b.id DESC
ON CONFLICT (checkid) DO NOTHING;

INSERT INTO public.ew_reference_users(tenant_id,identity_kind,identity_value,display_name)
SELECT t.id,'legacy',u.id::text,u.username FROM public.backgroundcheck_user u CROSS JOIN public.ew_tenants t WHERE t.code='sampi';
INSERT INTO public.ew_legacy_mapping SELECT u.id,r.tenant_id,r.id FROM public.backgroundcheck_user u JOIN public.ew_reference_users r ON r.identity_kind='legacy' AND r.identity_value=u.id::text JOIN public.ew_tenants t ON t.id=r.tenant_id AND t.code='sampi';
UPDATE public.backgroundcheck_requests q SET tenant_id=m.tenant_id,reference_user_id=m.reference_user_id,provider_id=p.id,legacy=true FROM public.ew_legacy_mapping m CROSS JOIN public.ew_providers p WHERE q.userid=m.legacy_user_id AND p.code='tus-datos';
-- No convertir timestamps legacy ni imputar cobro.
DO $$ BEGIN
IF EXISTS(SELECT 1 FROM public.backgroundcheck_results b WHERE NOT EXISTS(SELECT 1 FROM pg_temp.ew_result_resolutions m WHERE m.checkid=b.checkid) GROUP BY b.checkid HAVING count(DISTINCT jsonb_build_array(b.document,b.jobid,b.hallazgos_altos,b.hallazgos_medios,b.hallazgos_bajos,b.response_payload))>1) THEN RAISE EXCEPTION 'Resultados divergentes: revisar manualmente'; END IF;
END $$;
CREATE TABLE public.ew_duplicate_results_archive AS SELECT * FROM public.backgroundcheck_results WITH NO DATA;
WITH ranked AS (SELECT b.id,row_number() OVER(PARTITION BY b.checkid ORDER BY (b.id=m.result_id) DESC NULLS LAST,b.timestamp ASC NULLS LAST,b.id) AS rn FROM public.backgroundcheck_results b LEFT JOIN pg_temp.ew_result_resolutions m ON m.checkid=b.checkid), moved AS (DELETE FROM public.backgroundcheck_results b USING ranked r WHERE b.id=r.id AND r.rn>1 RETURNING b.*) INSERT INTO public.ew_duplicate_results_archive SELECT * FROM moved;
ALTER TABLE public.backgroundcheck_results ALTER COLUMN checkid SET NOT NULL, ADD UNIQUE(checkid);
ALTER TABLE public.backgroundcheck_requests ALTER COLUMN tenant_id SET NOT NULL, ALTER COLUMN reference_user_id SET NOT NULL, ALTER COLUMN provider_id SET NOT NULL, ADD CHECK(legacy OR requested_at IS NOT NULL);
CREATE INDEX ew_requests_tenant_date ON public.backgroundcheck_requests(tenant_id,requested_at DESC,id DESC);
CREATE INDEX ew_requests_provider_date ON public.backgroundcheck_requests(provider_id,requested_at);
CREATE INDEX ew_requests_reference ON public.backgroundcheck_requests(tenant_id,reference_user_id);
DO $$ BEGIN
IF EXISTS(SELECT 1 FROM public.backgroundcheck_requests q WHERE status='finalizado' AND (nullif(trim(result_id),'') IS NULL OR NOT EXISTS(SELECT 1 FROM public.backgroundcheck_results b WHERE b.checkid=q.id))) THEN RAISE EXCEPTION 'Historial incompleto'; END IF;
END $$;

INSERT INTO public.ew_schema_migrations (name) VALUES ('002_history.sql');

COMMIT;
