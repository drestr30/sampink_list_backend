BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.ew_schema_migrations (
    name text PRIMARY KEY,
    applied_at timestamptz DEFAULT now()
);

CREATE TABLE public.ew_tenants(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL, active boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO public.ew_tenants(code,name,active) VALUES ('sampi','Sampi',true),('veltia','Veltia',false),('stablix','Stablix',false);
CREATE TABLE public.ew_providers(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL, active boolean NOT NULL DEFAULT true, alert_threshold integer CHECK(alert_threshold>=0));
INSERT INTO public.ew_providers(code,name) VALUES ('tus-datos','TusDatos');
CREATE TABLE public.ew_tenant_providers(tenant_id bigint REFERENCES public.ew_tenants(id), provider_id bigint REFERENCES public.ew_providers(id), enabled boolean NOT NULL DEFAULT false, PRIMARY KEY(tenant_id,provider_id));
INSERT INTO public.ew_tenant_providers SELECT t.id,p.id,t.code='sampi' FROM public.ew_tenants t CROSS JOIN public.ew_providers p;
CREATE TABLE public.ew_reference_users(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, tenant_id bigint NOT NULL REFERENCES public.ew_tenants(id), identity_kind text NOT NULL CHECK(identity_kind IN ('external_id','email','legacy')), identity_value text NOT NULL, display_name text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(tenant_id,identity_kind,identity_value), UNIQUE(tenant_id,id));
CREATE TABLE public.ew_legacy_mapping(legacy_user_id integer PRIMARY KEY REFERENCES public.backgroundcheck_user(id), tenant_id bigint NOT NULL, reference_user_id bigint NOT NULL, FOREIGN KEY(tenant_id,reference_user_id) REFERENCES public.ew_reference_users(tenant_id,id));
ALTER TABLE public.backgroundcheck_requests ADD COLUMN tenant_id bigint, ADD COLUMN reference_user_id bigint, ADD COLUMN provider_id bigint, ADD COLUMN requested_at timestamptz, ADD COLUMN charged boolean, ADD COLUMN charge_evidence text, ADD COLUMN legacy boolean NOT NULL DEFAULT false, ALTER COLUMN jobid DROP NOT NULL;
ALTER TABLE public.backgroundcheck_requests ADD FOREIGN KEY(tenant_id,reference_user_id) REFERENCES public.ew_reference_users(tenant_id,id), ADD FOREIGN KEY(tenant_id,provider_id) REFERENCES public.ew_tenant_providers(tenant_id,provider_id);
ALTER TABLE public.backgroundcheck_results ALTER COLUMN jobid DROP NOT NULL;

INSERT INTO public.ew_schema_migrations (name) VALUES ('001_model.sql');

COMMIT;
