import hashlib
import hmac
import logging
import re
from dataclasses import dataclass

import azure.functions as func
import psycopg2

from db_operations import get_api_key


_KEY_PATTERN = re.compile(r"ew_([0-9a-f]{32})\.([A-Za-z0-9_-]{43})\Z", re.ASCII)


@dataclass(frozen=True)
class TenantContext:
    tenant_id: int


class AuthenticationError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def authenticate(req: func.HttpRequest) -> TenantContext:
    match = _KEY_PATTERN.fullmatch(req.headers.get("X-API-Key", ""))
    if not match:
        raise AuthenticationError(401, "Invalid API key")

    prefix, secret = match.groups()
    try:
        row = get_api_key(prefix)
    except (psycopg2.Error, OSError, KeyError):
        logging.error("API key authentication database unavailable")
        raise AuthenticationError(503, "Authentication unavailable") from None

    digest = hashlib.sha256(secret.encode("ascii")).digest()
    if row is None or not hmac.compare_digest(digest, bytes(row["secret_hash"])) or row["revoked_at"] is not None:
        raise AuthenticationError(401, "Invalid API key")
    if not row["active"]:
        raise AuthenticationError(403, "Tenant disabled")
    return TenantContext(tenant_id=row["tenant_id"])


def require_tenant(handler):
    def wrapped(req: func.HttpRequest) -> func.HttpResponse:
        try:
            tenant = authenticate(req)
        except AuthenticationError as exc:
            return func.HttpResponse(exc.message, status_code=exc.status_code)
        return handler(req, tenant)
    wrapped.__name__ = handler.__name__
    return wrapped
