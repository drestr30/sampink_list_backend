import argparse
import json
import sys
from datetime import datetime, timezone

import psycopg2

from db_operations import connect_db


def utc_date(value: str):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("Timezone required")
        return result.astimezone(timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError("Use an ISO 8601 date with timezone") from None


def get_report(date_from=None, date_to=None, tenant=None, provider=None):
    conn = connect_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT t.code AS tenant, p.code AS provider, q.legacy,
                          count(*) AS consultas,
                          count(*) FILTER (WHERE q.charged IS TRUE) AS descontadas,
                          count(*) FILTER (WHERE q.charged IS FALSE) AS sin_descuento,
                          count(*) FILTER (WHERE q.charged IS NULL) AS desconocidas,
                          count(*) FILTER (WHERE q.estimated_credits = 1) AS creditos_estimados,
                          count(*) FILTER (WHERE q.estimated_credits = 0) AS estimadas_sin_descuento,
                          count(*) FILTER (WHERE q.estimated_credits IS NULL) AS estimaciones_desconocidas,
                          count(*) FILTER (WHERE q.status = 'pendiente_saldo') AS pendientes_saldo
                   FROM public.backgroundcheck_requests q
                   JOIN public.ew_tenants t ON t.id = q.tenant_id
                   JOIN public.ew_providers p ON p.id = q.provider_id
                   WHERE (%s::text IS NULL OR t.code = %s)
                     AND (%s::text IS NULL OR p.code = %s)
                     AND (%s::timestamptz IS NULL OR
                          CASE WHEN q.legacy THEN q.timestamp AT TIME ZONE 'UTC'
                               ELSE q.requested_at END >= %s::timestamptz)
                     AND (%s::timestamptz IS NULL OR
                          CASE WHEN q.legacy THEN q.timestamp AT TIME ZONE 'UTC'
                               ELSE q.requested_at END < %s::timestamptz)
                   GROUP BY t.code, p.code, q.legacy
                   ORDER BY t.code, p.code, q.legacy""",
                (tenant, tenant, provider, provider, date_from, date_from, date_to, date_to),
            )
            return cursor.fetchall()
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Authorized administrative consumption report")
    parser.add_argument("--from", dest="date_from", type=utc_date)
    parser.add_argument("--to", dest="date_to", type=utc_date)
    parser.add_argument("--tenant")
    parser.add_argument("--provider")
    args = parser.parse_args()
    if args.date_from and args.date_to and args.date_from >= args.date_to:
        parser.error("--from must precede --to")
    for name in ("tenant", "provider"):
        value = getattr(args, name)
        if value is not None:
            value = value.strip()
            if not value:
                parser.error(f"--{name} must not be empty")
            setattr(args, name, value)
    try:
        rows = get_report(args.date_from, args.date_to, args.tenant, args.provider)
    except (psycopg2.Error, OSError, KeyError):
        print("Administrative consumption report unavailable", file=sys.stderr)
        return 1
    print(json.dumps({
        "groups": rows,
        "historical_timezone_assumption": "UTC",
        "conciliacion": {
            "disponible": False,
            "motivo": "Los snapshots no identifican la cuenta ni delimitan un periodo comparable.",
        },
    }, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
