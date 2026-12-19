import json
import os

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

load_dotenv(".env")


def connect_db():
    return psycopg2.connect(
        host=os.environ["PGHOST"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        dbname=os.environ["PGDATABASE"],
        sslmode=os.environ.get("PGSSLMODE", "require"),
        cursor_factory=RealDictCursor,
    )


def get_api_key(prefix: str):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT k.tenant_id, k.secret_hash, k.revoked_at, t.active
                   FROM public.ew_api_keys k
                   JOIN public.ew_tenants t ON t.id = k.tenant_id
                   WHERE k.key_prefix = %s""",
                (prefix,),
            )
            return cursor.fetchone()
    finally:
        conn.close()


def get_providers(tenant_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT p.code, p.name FROM public.ew_providers p
                   JOIN public.ew_tenant_providers tp ON tp.provider_id = p.id
                   WHERE tp.tenant_id = %s AND tp.enabled AND p.active
                   ORDER BY p.code""",
                (tenant_id,),
            )
            return cursor.fetchall()
    finally:
        conn.close()


def get_enabled_provider(tenant_id: int, code: str):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT p.id, p.code FROM public.ew_providers p
                   JOIN public.ew_tenant_providers tp ON tp.provider_id = p.id
                   WHERE tp.tenant_id = %s AND tp.enabled AND p.active AND p.code = %s""",
                (tenant_id, code),
            )
            return cursor.fetchone()
    finally:
        conn.close()


def get_reference_users(tenant_id: int, identity_kind: str | None, search: str | None,
                        limit: int, offset: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT id, identity_kind, identity_value, created_at
                   FROM public.ew_reference_users
                   WHERE tenant_id = %s
                     AND (%s::text IS NULL OR identity_kind = %s)
                     AND (%s::text IS NULL OR position(lower(%s) in lower(identity_value)) > 0)
                   ORDER BY id LIMIT %s OFFSET %s""",
                (tenant_id, identity_kind, identity_kind, search, search, limit, offset),
            )
            return cursor.fetchall()
    finally:
        conn.close()


def create_check(tenant_id: int, provider_id: int, identity_kind: str, identity_value: str, payload: dict,
                 pending_balance: bool = False):
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO public.ew_reference_users (tenant_id, identity_kind, identity_value)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (tenant_id, identity_kind, identity_value) DO NOTHING
                       RETURNING id""",
                    (tenant_id, identity_kind, identity_value),
                )
                reference = cursor.fetchone()
                if reference is None:
                    cursor.execute(
                        """SELECT id FROM public.ew_reference_users
                           WHERE tenant_id = %s AND identity_kind = %s AND identity_value = %s""",
                        (tenant_id, identity_kind, identity_value),
                    )
                    reference = cursor.fetchone()
                if reference is None:
                    raise RuntimeError("Reference user could not be resolved")
                cursor.execute(
                    """INSERT INTO public.backgroundcheck_requests
                       (tenant_id, reference_user_id, provider_id, requested_at,
                        document, typedoc, payload, jobid, status)
                       VALUES (%s, %s, %s, now(), %s, %s, %s, NULL, %s)
                       RETURNING id""",
                    (tenant_id, reference["id"], provider_id, str(payload["doc"]),
                     payload["typedoc"], json.dumps(payload),
                     "pendiente_saldo" if pending_balance else "lanzando"),
                )
                check_id = cursor.fetchone()["id"]
                if pending_balance:
                    cursor.execute("INSERT INTO public.ew_pending_balance(request_id) VALUES (%s)", (check_id,))
                return check_id
    finally:
        conn.close()


def save_launch_outcome(tenant_id: int, check_id: int, outcome):
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """UPDATE public.backgroundcheck_requests
                       SET status = %s, jobid = %s, result_id = %s,
                           response_code = %s, response_content = %s
                       WHERE tenant_id = %s AND id = %s AND status = 'lanzando'""",
                    (outcome.status, outcome.job_id, outcome.result_id,
                     outcome.http_code, outcome.evidence, tenant_id, check_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Launch state could not be persisted")
    finally:
        conn.close()


def get_consumption(tenant_id: int, date_from, date_to, user_id, provider):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT r.id AS reference_user_id, r.identity_kind, r.identity_value,
                          p.code AS provider, q.legacy, count(*) AS consultas,
                          count(*) FILTER (WHERE q.charged IS TRUE) AS descontadas,
                          count(*) FILTER (WHERE q.charged IS FALSE) AS sin_descuento,
                          count(*) FILTER (WHERE q.charged IS NULL) AS desconocidas,
                          count(*) FILTER (WHERE q.estimated_credits = 1) AS creditos_estimados,
                          count(*) FILTER (WHERE q.estimated_credits = 0) AS estimadas_sin_descuento,
                          count(*) FILTER (WHERE q.estimated_credits IS NULL) AS estimaciones_desconocidas
                   FROM public.backgroundcheck_requests q
                   JOIN public.ew_reference_users r
                     ON r.tenant_id = q.tenant_id AND r.id = q.reference_user_id
                   JOIN public.ew_providers p ON p.id = q.provider_id
                   WHERE q.tenant_id = %s
                     AND (%s::text IS NULL OR (r.identity_kind = 'external_id' AND r.identity_value = %s))
                     AND (%s::text IS NULL OR p.code = %s)
                     AND (%s::timestamptz IS NULL OR
                          CASE WHEN q.legacy THEN q.timestamp AT TIME ZONE 'UTC'
                               ELSE q.requested_at END >= %s::timestamptz)
                     AND (%s::timestamptz IS NULL OR
                          CASE WHEN q.legacy THEN q.timestamp AT TIME ZONE 'UTC'
                               ELSE q.requested_at END < %s::timestamptz)
                   GROUP BY r.id, r.identity_kind, r.identity_value, p.code, q.legacy
                   ORDER BY r.id, p.code, q.legacy""",
                (tenant_id, user_id, user_id, provider, provider,
                 date_from, date_from, date_to, date_to),
            )
            return cursor.fetchall()
    finally:
        conn.close()


def get_check(tenant_id: int, check_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT id, document, typedoc, jobid, status, result_id
                   FROM public.backgroundcheck_requests
                   WHERE tenant_id = %s AND id = %s""",
                (tenant_id, check_id),
            )
            return cursor.fetchone()
    finally:
        conn.close()


def get_check_results(tenant_id: int, check_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT r.response_payload
                   FROM public.backgroundcheck_results r
                   JOIN public.backgroundcheck_requests q ON q.id = r.checkid
                   WHERE q.tenant_id = %s AND q.id = %s""",
                (tenant_id, check_id),
            )
            return cursor.fetchone()
    finally:
        conn.close()


def get_pending_checks(tenant_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT id, jobid, status FROM public.backgroundcheck_requests
                   WHERE tenant_id = %s AND status = 'procesando'""",
                (tenant_id,),
            )
            return cursor.fetchall()
    finally:
        conn.close()


def get_processing_status(tenant_id: int) -> bool:
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT EXISTS(SELECT 1 FROM public.backgroundcheck_requests
                   WHERE tenant_id = %s AND status = 'procesando') AS processing""",
                (tenant_id,),
            )
            return cursor.fetchone()["processing"]
    finally:
        conn.close()


def get_outdated_results(tenant_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT q.id FROM public.backgroundcheck_requests q
                   WHERE q.tenant_id = %s AND q.status = 'finalizado'
                   AND q.result_id IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM public.backgroundcheck_results r
                                   WHERE r.checkid = q.id)""",
                (tenant_id,),
            )
            return [row["id"] for row in cursor.fetchall()]
    finally:
        conn.close()


def _update_check(tenant_id: int, check_id: int, column: str, value):
    queries = {
        "status": "UPDATE public.backgroundcheck_requests SET status = %s WHERE tenant_id = %s AND id = %s",
        "status_response": "UPDATE public.backgroundcheck_requests SET status_response = %s WHERE tenant_id = %s AND id = %s",
        "result_id": "UPDATE public.backgroundcheck_requests SET result_id = %s WHERE tenant_id = %s AND id = %s",
    }
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(queries[column], (value, tenant_id, check_id))
            updated = cursor.rowcount == 1
        conn.commit()
        return updated
    finally:
        conn.close()


def update_check_status(tenant_id: int, check_id: int, status: str):
    return _update_check(tenant_id, check_id, "status", status)


def update_status_response(tenant_id: int, check_id: int, status_response: str):
    return _update_check(tenant_id, check_id, "status_response", status_response)


def update_check_result_id(tenant_id: int, check_id: int, result_id: str):
    return _update_check(tenant_id, check_id, "result_id", result_id)


def save_backgroundCheck_result(tenant_id: int, check_id: int, altos: int, medios: int, bajos: int, payload: dict):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """INSERT INTO public.backgroundcheck_results
                   (checkid, document, jobid, hallazgos_altos, hallazgos_medios,
                    hallazgos_bajos, response_payload, timestamp)
                   SELECT id, document, jobid, %s, %s, %s, %s, NOW()
                   FROM public.backgroundcheck_requests WHERE tenant_id = %s AND id = %s
                   ON CONFLICT (checkid) DO NOTHING RETURNING id""",
                (altos, medios, bajos, json.dumps(payload), tenant_id, check_id),
            )
            if cursor.fetchone() is None:
                cursor.execute(
                    """SELECT r.document, r.jobid, r.hallazgos_altos, r.hallazgos_medios,
                              r.hallazgos_bajos, r.response_payload, q.document AS expected_document,
                              q.jobid AS expected_jobid
                       FROM public.backgroundcheck_results r
                       JOIN public.backgroundcheck_requests q ON q.id = r.checkid
                       WHERE q.tenant_id = %s AND q.id = %s""",
                    (tenant_id, check_id),
                )
                existing = cursor.fetchone()
                if existing is None:
                    raise ValueError("Check not found for tenant")
                try:
                    same_payload = json.loads(existing["response_payload"]) == payload
                except (TypeError, ValueError):
                    same_payload = False
                if (not same_payload or existing["document"] != existing["expected_document"]
                        or existing["jobid"] != existing["expected_jobid"]
                        or (existing["hallazgos_altos"], existing["hallazgos_medios"],
                            existing["hallazgos_bajos"]) != (altos, medios, bajos)):
                    raise ValueError("Existing result differs; manual review required")
        conn.commit()
    finally:
        conn.close()
