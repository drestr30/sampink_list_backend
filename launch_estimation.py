import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from db_operations import connect_db
from tusdatos_client import TUSDATOS_API_BASE_URL, TUSDATOS_API_USERNAME


def reuse_window_hours():
    value = os.environ.get("TUSDATOS_REUSE_WINDOW_HOURS", "6")
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Invalid TUSDATOS_REUSE_WINDOW_HOURS")
    try:
        hours = int(value)
        if hours < 1:
            raise ValueError("Invalid TUSDATOS_REUSE_WINDOW_HOURS")
        datetime.now(timezone.utc) + timedelta(hours=hours)
    except (ValueError, OverflowError):
        raise ValueError("Invalid TUSDATOS_REUSE_WINDOW_HOURS") from None
    return hours


def estimate_accepted(force, state, finished_at, hours):
    earliest = state["window_start_earliest"]
    latest = state["window_start_latest"]
    uncertain = state["uncertain"]
    estimate = None
    if force:
        estimate = 1
    elif not uncertain:
        if earliest is None or state["started_at"] >= latest + timedelta(hours=hours):
            estimate = 1
        elif finished_at < earliest + timedelta(hours=hours):
            estimate = 0
        else:
            uncertain = True
    if estimate == 1:
        earliest = state["started_at"]
        latest = finished_at
    return estimate, earliest, latest, uncertain


@contextmanager
def reserve_launch(provider_id, tenant_id, check_id, check, queued=False):
    hours = reuse_window_hours()
    account = hashlib.sha256(
        json.dumps([TUSDATOS_API_BASE_URL.rstrip("/"), TUSDATOS_API_USERNAME],
                   ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    key = (provider_id, account, check.typedoc, str(check.doc))
    lock_key = json.dumps(key, ensure_ascii=True)
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 385742))", (lock_key,))
        conn.commit()
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO public.ew_reuse_windows
                       (provider_id, account_hash, typedoc, document)
                       VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""", key,
                )
                cursor.execute(
                    """UPDATE public.ew_reuse_windows
                       SET uncertain = uncertain OR inflight_request_id IS NOT NULL,
                           inflight_request_id = %s
                       WHERE provider_id=%s AND account_hash=%s AND typedoc=%s AND document=%s
                       RETURNING window_start_earliest, window_start_latest, uncertain,
                                 clock_timestamp() AS started_at""", (check_id, *key),
                )
                state = cursor.fetchone()
        yield LaunchReservation(conn, key, tenant_id, check_id, check, queued, hours, state)
    finally:
        conn.close()


class LaunchReservation:
    def __init__(self, conn, key, tenant_id, check_id, check, queued, hours, state):
        self.conn = conn
        self.key = key
        self.tenant_id = tenant_id
        self.check_id = check_id
        self.check = check
        self.queued = queued
        self.hours = hours
        self.state = state

    def finish(self, outcome):
        with self.conn:
            with self.conn.cursor() as cursor:
                cursor.execute("SELECT clock_timestamp() AS finished_at")
                finished_at = cursor.fetchone()["finished_at"]
                estimate = None
                earliest = self.state["window_start_earliest"]
                latest = self.state["window_start_latest"]
                uncertain = self.state["uncertain"]
                accepted = outcome.status in {"procesando", "finalizado"}
                if outcome.definitive_no_execution:
                    estimate = 0
                elif accepted:
                    estimate, earliest, latest, uncertain = estimate_accepted(
                        self.check.force, self.state, finished_at, self.hours,
                    )
                else:
                    uncertain = True
                cursor.execute(
                    """UPDATE public.backgroundcheck_requests
                       SET status=%s, jobid=%s, result_id=%s, response_code=%s,
                           response_content=%s, estimated_credits=%s
                       WHERE tenant_id=%s AND id=%s AND status=%s""",
                    (outcome.status, outcome.job_id, outcome.result_id, outcome.http_code,
                     outcome.evidence, estimate, self.tenant_id, self.check_id,
                     "pendiente_saldo" if self.queued else "lanzando"),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Launch state could not be persisted")
                if self.queued:
                    if outcome.status == "lanzamiento_incierto":
                        cursor.execute(
                            "UPDATE public.ew_pending_balance SET state='uncertain' WHERE request_id=%s AND state='sending'",
                            (self.check_id,),
                        )
                    else:
                        cursor.execute(
                            "DELETE FROM public.ew_pending_balance WHERE request_id=%s AND state='sending'",
                            (self.check_id,),
                        )
                    if cursor.rowcount != 1:
                        raise RuntimeError("Queued launch state could not be persisted")
                cursor.execute(
                    """UPDATE public.ew_reuse_windows
                       SET window_start_earliest=%s, window_start_latest=%s, uncertain=%s,
                           inflight_request_id=NULL
                       WHERE provider_id=%s AND account_hash=%s AND typedoc=%s AND document=%s
                         AND inflight_request_id=%s""",
                    (earliest, latest, uncertain, *self.key, self.check_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Reuse reservation could not be persisted")
