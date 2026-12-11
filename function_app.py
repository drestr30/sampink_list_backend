import json
import logging
import os

import azure.functions as func

from auth import TenantContext, require_tenant
from db_operations import get_check, get_check_results, get_outdated_results, get_processing_status
from tusdatos_client import launch_report_html, launch_report_pdf, sync_pending_checks, update_pending_results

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
    return func.HttpResponse("Check creation is unavailable until phase 3", status_code=503)


@app.route(route="backgroundCheckSyncStatus", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
@require_tenant
def backgroundCheckSyncStatus(req: func.HttpRequest, tenant: TenantContext) -> func.HttpResponse:
    try:
        needs_sync = get_processing_status(tenant.tenant_id)
        changed = sync_pending_checks(tenant.tenant_id) if needs_sync else False
        if changed or get_outdated_results(tenant.tenant_id):
            update_pending_results(tenant.tenant_id)
        return func.HttpResponse(
            json.dumps({"status": "success", "processing": needs_sync}),
            mimetype="application/json",
        )
    except Exception:
        logging.exception("Tenant synchronization failed")
        return func.HttpResponse("Synchronization unavailable", status_code=503)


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
