import json
import logging
import os

from pydantic import ValidationError

from db_operations import connect_db
from launch_estimation import reserve_launch, reuse_window_hours
from models import BackgroundCheckRequest
from tusdatos_client import BalanceError, LaunchOutcome, get_balance, launch_verify


def _load_alert_threshold():
    value = os.environ.get("TUSDATOS_LOW_BALANCE_THRESHOLD")
    if value is None or not value.isascii() or not value.isdecimal():
        logging.error("TUSDATOS_LOW_BALANCE_THRESHOLD is missing or invalid; balance alerts disabled")
        return None
    try:
        return int(value)
    except ValueError:
        logging.error("TUSDATOS_LOW_BALANCE_THRESHOLD is invalid; balance alerts disabled")
        return None


LOW_BALANCE_THRESHOLD = _load_alert_threshold()


def _send_alert(provider: str, amount: int, threshold: int):
    connection = os.environ.get("ACS_EMAIL_CONNECTION_STRING")
    sender = os.environ.get("ACS_EMAIL_SENDER")
    recipient = os.environ.get("ACS_EMAIL_RECIPIENT")
    if not all(value and value.strip() for value in (connection, sender, recipient)):
        logging.warning("ACS email configuration is incomplete; balance alert skipped")
        return False

    from azure.communication.email import EmailClient

    client = EmailClient.from_connection_string(connection)
    poller = client.begin_send({
        "senderAddress": sender,
        "recipients": {"to": [{"address": recipient}]},
        "content": {
            "subject": "Alerta de saldo de proveedor",
            "plainText": f"Proveedor: {provider}\nSaldo: {amount}\nUmbral: {threshold}",
        },
    })
    result = poller.result()
    if result.get("status") != "Succeeded":
        raise RuntimeError("ACS did not accept the email")
    return True


def _update_alert(provider_id: int, amount: int):
    threshold = LOW_BALANCE_THRESHOLD
    if threshold is None:
        return
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT name, code FROM public.ew_providers WHERE id=%s", (provider_id,))
                provider = cursor.fetchone()
                if provider is None:
                    raise RuntimeError("Provider not found")
                if provider["code"] != "tus-datos":
                    return
                cursor.execute(
                    "INSERT INTO public.ew_alert_state(provider_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (provider_id,),
                )
                cursor.execute(
                    "SELECT low, notified_at FROM public.ew_alert_state WHERE provider_id=%s FOR UPDATE",
                    (provider_id,),
                )
                state = cursor.fetchone()
                if amount > threshold:
                    cursor.execute(
                        "UPDATE public.ew_alert_state SET low=false, notified_at=NULL WHERE provider_id=%s",
                        (provider_id,),
                    )
                else:
                    if not state["low"]:
                        cursor.execute(
                            """UPDATE public.ew_alert_state SET low=true, episode=episode+1,
                               notified_at=NULL WHERE provider_id=%s""", (provider_id,),
                        )
                    if not state["low"] or state["notified_at"] is None:
                        try:
                            sent = _send_alert(provider["name"], amount, threshold)
                        except Exception as exc:
                            logging.error("Balance alert failed: %s", type(exc).__name__)
                        else:
                            if sent:
                                cursor.execute(
                                    "UPDATE public.ew_alert_state SET notified_at=now() WHERE provider_id=%s",
                                    (provider_id,),
                                )
    finally:
        conn.close()


def observe_balance(provider_id: int):
    lock_conn = connect_db()
    try:
        with lock_conn.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(1936028774, %s)", (provider_id,))
        lock_conn.commit()
        return _observe_balance_locked(provider_id)
    finally:
        lock_conn.close()


def _observe_balance_locked(provider_id: int):
    try:
        balance = get_balance()
    except BalanceError as exc:
        logging.warning("Provider balance lookup failed: reason=%s http_code=%s", exc, exc.http_code)
        conn = connect_db()
        try:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO public.ew_provider_balance(provider_id,outcome,http_code) VALUES (%s,%s,%s)",
                        (provider_id, str(exc), exc.http_code),
                    )
        finally:
            conn.close()
        raise
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO public.ew_provider_balance
                       (provider_id,amount,purchase_amount,purchase_date,outcome,http_code)
                       VALUES (%s,%s,%s,%s,'success',200)""",
                    (provider_id, balance.amount, balance.purchase_amount, balance.purchase_date),
                )
    finally:
        conn.close()
    try:
        _update_alert(provider_id, balance.amount)
    except Exception as exc:
        logging.error("Balance alert state failed: %s", type(exc).__name__)
    return balance


def pending_for_tenant(tenant_id: int):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT q.id FROM public.backgroundcheck_requests q
                   JOIN public.ew_pending_balance p ON p.request_id=q.id
                   WHERE q.tenant_id=%s AND p.state IN ('waiting','sending')
                   ORDER BY q.id""", (tenant_id,),
            )
            return [row["id"] for row in cursor.fetchall()]
    finally:
        conn.close()


def process_queue():
    reuse_window_hours()
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(1936028773, 4) AS acquired")
            if not cursor.fetchone()["acquired"]:
                return
        conn.commit()
        while True:
            with conn.cursor() as cursor:
                cursor.execute(
                    """SELECT p.request_id, q.tenant_id, q.provider_id, q.payload
                       FROM public.ew_pending_balance p
                       JOIN public.backgroundcheck_requests q ON q.id=p.request_id
                       JOIN public.ew_tenants t ON t.id=q.tenant_id
                       JOIN public.ew_tenant_providers tp
                         ON tp.tenant_id=q.tenant_id AND tp.provider_id=q.provider_id
                       JOIN public.ew_providers v ON v.id=q.provider_id
                       WHERE p.state='waiting' AND p.next_attempt_at<=now()
                         AND t.active AND tp.enabled AND v.active AND v.code='tus-datos'
                       ORDER BY p.next_attempt_at, p.request_id LIMIT 1"""
                )
                row = cursor.fetchone()
            conn.commit()
            if row is None:
                break
            try:
                balance = observe_balance(row["provider_id"])
            except BalanceError as exc:
                logging.warning("Queued balance lookup failed: %s", str(exc))
                balance = None
            if balance is None or balance.amount == 0:
                with conn:
                    with conn.cursor() as cursor:
                        cursor.execute(
                            """UPDATE public.ew_pending_balance SET next_attempt_at=now()+interval '24 hours'
                               WHERE request_id=%s AND state='waiting'""", (row["request_id"],),
                        )
                continue
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """UPDATE public.ew_pending_balance SET state='sending'
                           WHERE request_id=%s AND state='waiting' RETURNING request_id""",
                        (row["request_id"],),
                    )
                    claimed = cursor.fetchone()
            if claimed is None:
                continue
            try:
                payload = row["payload"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                check = BackgroundCheckRequest.model_validate(payload)
            except (ValueError, TypeError, ValidationError):
                outcome = LaunchOutcome("error", None, None, None, "invalid stored payload")
            else:
                check = check.model_copy(update={"force": check.force is True})
                try:
                    with conn:
                        with conn.cursor() as cursor:
                            cursor.execute(
                                """UPDATE public.backgroundcheck_requests SET payload=%s
                                   WHERE id=%s AND tenant_id=%s AND status='pendiente_saldo'""",
                                (json.dumps(check.model_dump(exclude_none=True)),
                                 row["request_id"], row["tenant_id"]),
                            )
                            if cursor.rowcount != 1:
                                raise RuntimeError("Queued payload could not be persisted")
                    with reserve_launch(row["provider_id"], row["tenant_id"], row["request_id"],
                                        check, queued=True) as reservation:
                        try:
                            outcome = launch_verify(check)
                        except Exception as exc:
                            logging.error("Queued launch uncertain: %s", type(exc).__name__)
                            outcome = LaunchOutcome("lanzamiento_incierto", None, None, None, type(exc).__name__)
                        reservation.finish(outcome)
                except Exception as exc:
                    logging.error("Queued launch persistence failed: %s", type(exc).__name__)
                continue
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """UPDATE public.backgroundcheck_requests SET status=%s, jobid=%s, result_id=%s,
                           response_code=%s, response_content=%s, estimated_credits=0
                           WHERE id=%s AND tenant_id=%s AND status='pendiente_saldo'""",
                        (outcome.status, outcome.job_id, outcome.result_id, outcome.http_code,
                         outcome.evidence, row["request_id"], row["tenant_id"]),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("Queued launch state could not be persisted")
                    if outcome.status == "lanzamiento_incierto":
                        cursor.execute(
                            "UPDATE public.ew_pending_balance SET state='uncertain' WHERE request_id=%s",
                            (row["request_id"],),
                        )
                    else:
                        cursor.execute("DELETE FROM public.ew_pending_balance WHERE request_id=%s", (row["request_id"],))
    finally:
        conn.close()
