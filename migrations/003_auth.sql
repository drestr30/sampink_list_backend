BEGIN;

CREATE TABLE public.ew_api_keys (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id bigint NOT NULL REFERENCES public.ew_tenants(id),
    key_prefix text UNIQUE NOT NULL,
    secret_hash bytea NOT NULL CHECK(octet_length(secret_hash)=32),
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

INSERT INTO public.ew_schema_migrations (name) VALUES ('003_auth.sql');

COMMIT;
