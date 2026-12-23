BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.ew_provider_balance (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 provider_id bigint NOT NULL REFERENCES public.ew_providers(id),
 observed_at timestamptz NOT NULL DEFAULT now(),
 amount integer CHECK (amount >= 0),
 purchase_amount integer CHECK (purchase_amount >= 0),
 purchase_date text,
 outcome text NOT NULL,
 http_code integer
);
CREATE INDEX ew_balance_latest ON public.ew_provider_balance(provider_id, observed_at DESC, id DESC);

CREATE TABLE public.ew_alert_state (
 provider_id bigint PRIMARY KEY REFERENCES public.ew_providers(id),
 low boolean NOT NULL DEFAULT false,
 episode bigint NOT NULL DEFAULT 0,
 notified_at timestamptz
);

CREATE TABLE public.ew_pending_balance (
 request_id integer PRIMARY KEY REFERENCES public.backgroundcheck_requests(id),
 queued_at timestamptz NOT NULL DEFAULT now(),
 next_attempt_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
 state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting','sending','uncertain'))
);
CREATE INDEX ew_pending_balance_due ON public.ew_pending_balance(next_attempt_at) WHERE state = 'waiting';

INSERT INTO public.ew_schema_migrations (name) VALUES ('004_balance_queue.sql');

COMMIT;
