import requests
import base64
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from models import BackgroundCheckRequest
from db_operations import (
    get_check,
    get_outdated_results,
    get_pending_checks,
    save_backgroundCheck_result,
    update_check_result_id,
    update_check_status,
    update_status_response,
)
import logging
import json
logging.basicConfig(level=logging.INFO)

# from dotenv import load_dotenv
# load_dotenv(".env")

# Configuration - should be moved to environment variables
TUSDATOS_API_BASE_URL = os.environ.get("TUSDATOS_API_BASE_URL", "https://docs.tusdatos.co/api")
TUSDATOS_API_USERNAME = os.environ.get("TUSDATOS_API_USERNAME", "")
TUSDATOS_API_PASSWORD = os.environ.get("TUSDATOS_API_PASSWORD", "")


def validate_provider_configuration():
    if not TUSDATOS_API_BASE_URL or not TUSDATOS_API_USERNAME or not TUSDATOS_API_PASSWORD:
        raise RuntimeError("Provider credentials are not configured")
    try:
        f"{TUSDATOS_API_USERNAME}:{TUSDATOS_API_PASSWORD}".encode("ascii")
    except UnicodeEncodeError:
        raise RuntimeError("Provider credentials are not supported") from None


def get_headers():
    validate_provider_configuration()
    auth_str = f"{TUSDATOS_API_USERNAME}:{TUSDATOS_API_PASSWORD}"
    base64_auth = base64.b64encode(auth_str.encode('ascii')).decode('ascii')
    return {"Authorization": f"Basic {base64_auth}", "Content-Type": "application/json"}

@dataclass(frozen=True)
class LaunchOutcome:
    status: str
    job_id: str | None
    result_id: str | None
    http_code: int | None
    evidence: str
    definitive_no_execution: bool = False
    rejection_reason: str | None = None


@dataclass(frozen=True)
class Balance:
    amount: int
    purchase_amount: int
    purchase_date: str


class BalanceError(Exception):
    def __init__(self, reason: str, http_code: int | None = None):
        super().__init__(reason)
        self.http_code = http_code


def get_balance() -> Balance:
    base_url = TUSDATOS_API_BASE_URL.rstrip("/")
    if not base_url.endswith("/api"):
        base_url += "/api"
    try:
        response = requests.get(
            f"{base_url}/plans/",
            params={"exclude": "checks"}, headers=get_headers(), timeout=(5, 30),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise BalanceError(type(exc).__name__) from None
    if response.status_code != 200:
        raise BalanceError("http_error", response.status_code)
    try:
        data = response.json()
        if isinstance(data, list):
            if not data:
                raise ValueError("No plans available")
            data = data[0]
        if not isinstance(data, dict):
            raise ValueError("Invalid balance")
        amount = data["amount"]
        purchase_amount = data["purchase_amount"]
        purchase_date = data["purchase_date"]
        if isinstance(purchase_date, dict) and type(purchase_date.get("$date")) is int:
            purchase_date = (
                datetime(1970, 1, 1, tzinfo=timezone.utc)
                + timedelta(milliseconds=purchase_date["$date"])
            ).date().isoformat()
        if (type(amount) is not int or type(purchase_amount) is not int
                or not 0 <= amount <= 2147483647 or not 0 <= purchase_amount <= 2147483647
                or not isinstance(purchase_date, str)):
            raise ValueError("Invalid balance fields")
        date.fromisoformat(purchase_date)
    except (ValueError, KeyError, TypeError, OverflowError):
        raise BalanceError("invalid_response", response.status_code) from None
    return Balance(amount, purchase_amount, purchase_date)


def _provider_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    result = str(value).strip()
    return result if result and len(result) <= 100 else None


def launch_verify(request_data: BackgroundCheckRequest) -> LaunchOutcome:
    payload = request_data.model_dump(exclude_none=True)
    payload["force"] = request_data.force is True
    try:
        response = requests.post(
            f"{TUSDATOS_API_BASE_URL}/launch",
            headers=get_headers(),
            json=payload,
            timeout=(5, 30),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logging.warning("Provider launch outcome uncertain: %s", type(exc).__name__)
        return LaunchOutcome("lanzamiento_incierto", None, None, None, type(exc).__name__)

    if response.status_code == 200:
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            job_id = _provider_id(data.get("jobid"))
            result_id = _provider_id(data.get("id"))
            if job_id:
                return LaunchOutcome("procesando", job_id, None, response.status_code, "accepted_job")
            if result_id:
                return LaunchOutcome("finalizado", None, result_id, response.status_code, "accepted_result")
        return LaunchOutcome("lanzamiento_incierto", None, None, response.status_code, "invalid_success_response")

    if response.status_code in {403, 422}:
        try:
            data = response.json()
        except ValueError:
            data = None
        if (response.status_code == 403 and isinstance(data, dict)
                and data.get("error") == "La consulta no se puede realizar por instruccion del titular de los datos."):
            return LaunchOutcome("error", None, None, 403, "holder_restriction", True, "holder_restriction")
        if response.status_code == 422 and isinstance(data, dict):
            details = data.get("detail")
            if (isinstance(details, list) and details
                    and all(isinstance(item, dict) and isinstance(item.get("loc"), list)
                            and isinstance(item.get("msg"), str) and isinstance(item.get("type"), str)
                            for item in details)):
                return LaunchOutcome("error", None, None, 422, "validation", True, "validation")
    return LaunchOutcome("lanzamiento_incierto", None, None, response.status_code, "unconfirmed_http_response")


def get_job_status(job_id):
    """
    Function to get the status of a job using its job ID.
    """
    # Assuming TUSDATOS_API_BASE_URL and get_headers() are defined elsewhere
    # mocked_jobid = "6460fc34-4154-43db-9438-8c5a059304c0"
    response = requests.get(
        f"{TUSDATOS_API_BASE_URL}/results/{job_id}", headers=get_headers(), timeout=(5, 30)
    )
    response.raise_for_status()
    return response.json()

def sync_pending_checks(tenant_id: int):
    """
    Function to sync the check status of a user.
    """
    checks_list = get_pending_checks(tenant_id)
    if not checks_list:
        return False
    
    _state_changed = False
    for check in checks_list:
        check_id = check['id']
        job_id = check['jobid']
        c_state = check['status']
        # Assuming TUSDATOS_API_BASE_URL and get_headers() are defined elsewhere
        max_retries = 3
        retry_count = 0
        status_data = None

        while retry_count < max_retries:
            status_data = get_job_status(job_id)
            if status_data is not None:
                break
            retry_count += 1
            logging.warning(f"Retry {retry_count}/{max_retries} for check_id {check_id} with job_id {job_id}")
        
        if status_data is None:
            error_text = f"Failed to fetch status for check_id {check_id} with job_id {job_id} after {max_retries} retries."
            update_status_response(tenant_id, check_id, error_text)
            update_check_status(tenant_id, check_id, 'procesando')
            logging.error(error_text)
            continue

        if not isinstance(status_data, dict) or status_data.get("estado") not in {"procesando", "finalizado", "error"}:
            raise ValueError("Invalid provider status response")
        result_id = _provider_id(status_data.get("id"))
        if status_data["estado"] == "finalizado" and result_id is None:
            raise ValueError("Finalized provider status has no result ID")
        update_status_response(tenant_id, check_id, json.dumps(status_data))
        if status_data["estado"] == "finalizado":
            update_check_result_id(tenant_id, check_id, result_id)
        if status_data["estado"] != c_state:
            update_check_status(tenant_id, check_id, status_data["estado"])
            _state_changed = True
    return _state_changed

def launch_check_results(job_id):
    """
    Function to get the results of a check using its check ID.
    """

    # Assuming TUSDATOS_API_BASE_URL and get_headers() are defined elsewhere
    try:
        response = requests.get(f"{TUSDATOS_API_BASE_URL}/report_json/{job_id}", headers=get_headers())
        response.raise_for_status()
        return response
    except requests.RequestException as e:
        logging.error(f"Error fetching check results for job_id {job_id}: {e}")
        return None
    
def launch_report_pdf(result_id, type_doc):
    """
    Function to get the PDF report of a check using its result ID.
    """

    # Assuming TUSDATOS_API_BASE_URL and get_headers() are defined elsewhere
    try:
        if type_doc.lower() == 'nit' :
            report_endpoint = 'report_nit_pdf'
        else:
            report_endpoint = 'report_pdf'

        response = requests.get(f"{TUSDATOS_API_BASE_URL}/v2/{report_endpoint}/{result_id}", headers=get_headers())
        response.raise_for_status()
        return response  # Return raw PDF bytes
    except requests.RequestException as e:
        logging.error(f"Error fetching PDF report for result_id {result_id}: {e}")
        return None
    
def launch_report_html(result_id):
    """
    Function to get the HTML report of a check using its result ID.
    """

    # Assuming TUSDATOS_API_BASE_URL and get_headers() are defined elsewhere
    try:
        response = requests.get(f"{TUSDATOS_API_BASE_URL}/v2/report/{result_id}", headers=get_headers())
        response.raise_for_status()
        return response  # Return raw HTML bytes
    except requests.RequestException as e:
        logging.error(f"Error fetching HTML report for result_id {result_id}: {e}")
        return None

def update_pending_results(tenant_id: int):
    check_ids = get_outdated_results(tenant_id)

    for check_id in check_ids:
        check = get_check(tenant_id, check_id)
        if check is None:
            raise RuntimeError("Tenant check disappeared during synchronization")

        job_id = check['result_id']   

        results_response = launch_check_results(job_id) #get_check_results(check_id)

        if results_response is None:
            raise RuntimeError("Provider results unavailable")
        results_data = results_response.json()
        # Save data to db
        save_backgroundCheck_result(tenant_id, check_id,
                                altos=len(results_data['dict_hallazgos']['altos']) if 'dict_hallazgos' in results_data else 0,
                                medios=len(results_data['dict_hallazgos']['medios']) if 'dict_hallazgos' in results_data else 0,
                                bajos=len(results_data['dict_hallazgos']['bajos']) if 'dict_hallazgos' in results_data else 0,
                                payload=results_data)