import json
import logging
import os
from datetime import datetime, timezone

import azure.functions as func
from pydantic import ValidationError

from auth import TenantContext, require_tenant
from balance_queue import observe_balance, pending_for_tenant, process_queue
from db_operations import (
    create_check, get_check, get_check_results, get_consumption, get_enabled_provider,
    get_outdated_results, get_processing_status, get_providers, get_reference_users,
)
from launch_estimation import reserve_launch, reuse_window_hours
from models import LaunchRequest
from tusdatos_client import (
    LaunchOutcome, launch_report_html, launch_report_pdf, launch_verify,
    sync_pending_checks, update_pending_results, validate_provider_configuration,
)

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


@app.function_name(name="swagger_json")
@app.route(route="swagger.json", auth_level=func.AuthLevel.ANONYMOUS)
def swagger_json(req: func.HttpRequest) -> func.HttpResponse:
    path = os.path.join(os.path.dirname(__file__), "swagger.json")
    with open(path, encoding="utf-8") as file:
        return func.HttpResponse(file.read(), mimetype="application/json")


@app.function_name(name="swagger_ui")
@app.route(route="docs", auth_level=func.AuthLevel.ANONYMOUS)
def swagger_ui(req: func.HttpRequest) -> func.HttpResponse:
    path = os.path.join(os.path.dirname(__file__), "docs.html")
    with open(path, encoding="utf-8") as file:
        return func.HttpResponse(file.read(), mimetype="text/html")


def _check_id(req: func.HttpRequest):
    value = req.route_params.get("check_id", "")
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        return None
    result = int(value)
    return result if 0 < result <= 2147483647 else None


@app.route(route="backgroundCheck", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def backgroundCheck(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        body = LaunchRequest.model_validate(req.get_json())
    except (ValueError, ValidationError):
        return func.HttpResponse("Invalid request", status_code=400)

    provider_code = body.provider.strip()
    try:
        provider = get_enabled_provider(tenant.tenant_id, provider_code)
    except Exception:
        logging.exception("Provider lookup failed")
        return func.HttpResponse("Provider lookup unavailable", status_code=503)
    if provider is None or provider_code != "tus-datos":
        return func.HttpResponse("Provider not enabled", status_code=403)
    try:
        validate_provider_configuration()
        reuse_window_hours()
    except (RuntimeError, ValueError):
        logging.error("Provider configuration unavailable")
        return func.HttpResponse("Provider unavailable", status_code=503)

    identity_kind = "external_id" if body.user_id is not None else "email"
    identity_value = str(body.user_id if body.user_id is not None else body.email).strip()
    results = []
    messages = {
        "procesando": "Consulta aceptada",
        "finalizado": "Consulta finalizada",
        "error": "Consulta rechazada",
        "lanzamiento_incierto": "Lanzamiento incierto; no relanzar automaticamente",
        "pendiente_saldo": "Consulta pendiente por falta de saldo",
    }
    for index, check in enumerate(body.checks):
        check = check.model_copy(update={"force": check.force is True})
        payload = check.model_dump(exclude_none=True)
        try:
            balance = observe_balance(provider["id"])
        except Exception:
            logging.exception("Balance lookup unavailable")
            return func.HttpResponse(
                json.dumps({"status": "partial" if results else "failed", "request_ids": results,
                            "unprocessed": len(body.checks) - index}),
                status_code=503, mimetype="application/json",
            )
        try:
            check_id = create_check(tenant.tenant_id, provider["id"], identity_kind, identity_value, payload,
                                    pending_balance=balance.amount == 0)
        except Exception:
            logging.exception("Could not persist check before launch")
            return func.HttpResponse(
                json.dumps({"status": "partial" if results else "failed", "request_ids": results,
                            "unprocessed": len(body.checks) - index}),
                status_code=503, mimetype="application/json",
            )
        if balance.amount == 0:
            results.append({"id": check_id, "doc": check.doc, "status": "pendiente_saldo",
                            "response": messages["pendiente_saldo"]})
            continue
        try:
            with reserve_launch(provider["id"], tenant.tenant_id, check_id, check) as reservation:
                try:
                    outcome = launch_verify(check)
                except Exception as exc:
                    logging.error("Provider launch outcome uncertain: %s", type(exc).__name__)
                    outcome = LaunchOutcome("lanzamiento_incierto", None, None, None, type(exc).__name__)
                reservation.finish(outcome)
        except Exception:
            logging.exception("Could not persist launch outcome for check %s", check_id)
            results.append({"id": check_id, "doc": check.doc, "status": "lanzamiento_incierto",
                            "response": messages["lanzamiento_incierto"]})
            return func.HttpResponse(
                json.dumps({"status": "partial", "request_ids": results,
                            "unprocessed": len(body.checks) - index - 1}),
                status_code=503, mimetype="application/json",
            )
        rejection_messages = {"holder_restriction": "Consulta restringida por el titular",
                              "validation": "Consulta rechazada por validacion"}
        results.append({"id": check_id, "doc": check.doc, "status": outcome.status,
                        "response": rejection_messages.get(outcome.rejection_reason, messages[outcome.status])})

    status = "partial" if any(item["status"] in {"error", "lanzamiento_incierto"} for item in results) else "success"
    return func.HttpResponse(json.dumps({"status": status, "request_ids": results}), mimetype="application/json")


@app.route(route="providers", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def providers(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        rows = get_providers(tenant.tenant_id)
        return func.HttpResponse(json.dumps({"providers": [dict(row) for row in rows]}), mimetype="application/json")
    except Exception:
        logging.exception("Tenant provider lookup failed")
        return func.HttpResponse("Provider lookup unavailable", status_code=503)


@app.route(route="referenceUsers", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def referenceUsers(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        if set(req.params) - {"identity_kind", "search", "limit", "offset"}:
            raise ValueError("Invalid filters")
        kind = req.params.get("identity_kind")
        search = req.params.get("search")
        if kind is not None and kind not in {"external_id", "email", "legacy"}:
            raise ValueError("Invalid identity kind")
        if search is not None:
            search = search.strip()
            if not search or len(search) > 200:
                raise ValueError("Invalid search")
        limit = req.params.get("limit", "50")
        offset = req.params.get("offset", "0")
        if (not limit.isascii() or not limit.isdecimal() or len(limit) > 3
                or not offset.isascii() or not offset.isdecimal() or len(offset) > 10):
            raise ValueError("Invalid pagination")
        limit, offset = int(limit), int(offset)
        if not 1 <= limit <= 100 or offset > 2147483647:
            raise ValueError("Invalid pagination")
    except ValueError:
        return func.HttpResponse("Invalid reference user filters", status_code=400)
    try:
        rows = get_reference_users(tenant.tenant_id, kind, search, limit, offset)
        users = [
            {"id": row["id"], "identity_kind": row["identity_kind"],
             "identity_value": row["identity_value"], "created_at": row["created_at"].isoformat()}
            for row in rows
        ]
        return func.HttpResponse(
            json.dumps({"reference_users": users, "limit": limit, "offset": offset}),
            mimetype="application/json",
        )
    except Exception:
        logging.exception("Reference user lookup failed")
        return func.HttpResponse("Reference users unavailable", status_code=503)


def _utc_filter(value: str | None):
    if value is None:
        return None
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Timezone is required")
    return result.astimezone(timezone.utc)


@app.route(route="consumption", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def consumption(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        date_from = _utc_filter(req.params.get("from"))
        date_to = _utc_filter(req.params.get("to"))
        user_id = req.params.get("user_id")
        provider = req.params.get("provider")
        if (date_from and date_to and date_from >= date_to) or (
            user_id is not None and not user_id.strip()
        ) or (provider is not None and not provider.strip()):
            raise ValueError("Invalid filters")
    except ValueError:
        return func.HttpResponse("Invalid consumption filters", status_code=400)
    try:
        rows = get_consumption(
            tenant.tenant_id, date_from, date_to,
            user_id.strip() if user_id is not None else None,
            provider.strip() if provider is not None else None,
        )
        result = {"current": [], "historical": [], "historical_timezone_assumption": "UTC"}
        for row in rows:
            entry = dict(row)
            historical = entry.pop("legacy")
            result["historical" if historical else "current"].append(entry)
        return func.HttpResponse(json.dumps(result), mimetype="application/json")
    except Exception:
        logging.exception("Tenant consumption lookup failed")
        return func.HttpResponse("Consumption unavailable", status_code=503)


@app.route(route="backgroundCheckSyncStatus", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def backgroundCheckSyncStatus(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        needs_sync = get_processing_status(tenant.tenant_id)
        changed = sync_pending_checks(tenant.tenant_id) if needs_sync else False
        if changed or get_outdated_results(tenant.tenant_id):
            update_pending_results(tenant.tenant_id)
        return func.HttpResponse(
            json.dumps({"status": "success", "processing": needs_sync,
                        "pending_balance": pending_for_tenant(tenant.tenant_id)}),
            mimetype="application/json",
        )
    except Exception:
        logging.exception("Tenant synchronization failed")
        return func.HttpResponse("Synchronization unavailable", status_code=503)


@app.function_name(name="balance_queue")
@app.timer_trigger(schedule=os.environ.get("BALANCE_QUEUE_SCHEDULE", "0 0 * * * *"),
                   arg_name="timer", run_on_startup=False, use_monitor=True)
def balance_queue(timer: func.TimerRequest) -> None:
    enabled = os.environ.get("BALANCE_QUEUE_ENABLED", "false").lower()
    if enabled != "true":
        if enabled != "false":
            logging.error("Invalid BALANCE_QUEUE_ENABLED setting")
        return
    try:
        process_queue()
    except Exception:
        logging.exception("Balance queue processing failed")


@app.route(route="backgroundCheckResults/{check_id}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def backgroundCheckResults(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    check_id = _check_id(req)
    if check_id is None:
        return func.HttpResponse("Invalid check ID", status_code=400)
    try:
        result = get_check_results(tenant.tenant_id, check_id)
        if result is None:
            return func.HttpResponse("Check or result not found", status_code=404)
        return func.HttpResponse(result["response_payload"], mimetype="application/json")
    except Exception:
        logging.exception("Tenant result lookup failed")
        return func.HttpResponse("Results unavailable", status_code=503)


def _report(req: func.HttpRequest, tenant: TenantContext, pdf: bool) -> func.HttpResponse:
    check_id = _check_id(req)
    if check_id is None:
        return func.HttpResponse("Invalid check ID", status_code=400)
    try:
        check = get_check(tenant.tenant_id, check_id)
        if check is None:
            return func.HttpResponse("Check not found", status_code=404)
        if check["status"] != "finalizado" or not check["result_id"]:
            return func.HttpResponse("Check is not finalized", status_code=400)
        response = (
            launch_report_pdf(check["result_id"], check["typedoc"])
            if pdf else launch_report_html(check["result_id"])
        )
        if response is None:
            return func.HttpResponse("Report unavailable", status_code=503)
        return func.HttpResponse(response.content, mimetype="application/pdf" if pdf else "text/html")
    except Exception:
        logging.exception("Tenant report lookup failed")
        return func.HttpResponse("Report unavailable", status_code=503)


@app.route(route="getCheckReport_pdf/{check_id}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def getCheckReport_pdf(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    return _report(req, tenant, pdf=True)


@app.route(route="getCheckReport_html/{check_id}", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def getCheckReport_html(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    return _report(req, tenant, pdf=False)
