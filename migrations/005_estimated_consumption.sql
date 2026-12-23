BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.backgroundcheck_requests
    ADD COLUMN estimated_credits smallint CHECK (estimated_credits IN (0, 1));

CREATE TABLE public.ew_reuse_windows (
    provider_id bigint NOT NULL REFERENCES public.ew_providers(id),
    account_hash text NOT NULL,
    typedoc text NOT NULL,
    document text NOT NULL,
    window_start_earliest timestamptz,
    window_start_latest timestamptz,
    uncertain boolean NOT NULL DEFAULT false,
    inflight_request_id integer REFERENCES public.backgroundcheck_requests(id),
    PRIMARY KEY (provider_id, account_hash, typedoc, document),
    CHECK ((window_start_earliest IS NULL) = (window_start_latest IS NULL)),
    CHECK (window_start_earliest <= window_start_latest)
);

INSERT INTO public.ew_schema_migrations (name) VALUES ('005_estimated_consumption.sql');

COMMIT;
