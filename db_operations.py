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
                   ON CONFLICT (checkid) DO NOTHING""",
                (altos, medios, bajos, json.dumps(payload), tenant_id, check_id),
            )
        conn.commit()
    finally:
        conn.close()
