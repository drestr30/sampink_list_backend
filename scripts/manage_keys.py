import argparse
import hashlib
import json
import secrets
import sys

import psycopg2

from db_operations import connect_db


def issue(tenant_code: str):
    prefix = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    digest = hashlib.sha256(secret.encode("ascii")).digest()
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO public.ew_api_keys (tenant_id, key_prefix, secret_hash)
                       SELECT id, %s, %s FROM public.ew_tenants WHERE code = %s
                       RETURNING id""",
                    (prefix, digest, tenant_code),
                )
                row = cursor.fetchone()
                if row is None:
                    raise ValueError("Tenant not found")
        return row["id"], f"ew_{prefix}.{secret}"
    finally:
        conn.close()


def revoke(tenant_code: str, key_id: int):
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """UPDATE public.ew_api_keys k SET revoked_at = now()
                       FROM public.ew_tenants t
                       WHERE k.tenant_id = t.id AND t.code = %s AND k.id = %s
                       AND k.revoked_at IS NULL RETURNING k.id""",
                    (tenant_code, key_id),
                )
                if cursor.fetchone() is None:
                    raise ValueError("Active key not found for tenant")
    finally:
        conn.close()


def list_keys(tenant_code: str):
    conn = connect_db()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT id FROM public.ew_tenants WHERE code = %s", (tenant_code,))
                if cursor.fetchone() is None:
                    raise ValueError("Tenant not found")
                cursor.execute(
                    """SELECT k.id, k.key_prefix, k.created_at, k.revoked_at
                       FROM public.ew_api_keys k
                       JOIN public.ew_tenants t ON t.id = k.tenant_id
                       WHERE t.code = %s ORDER BY k.id""",
                    (tenant_code,),
                )
                return cursor.fetchall()
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Manage tenant API keys using an authorized database role")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("issue", "list", "revoke"):
        command = actions.add_parser(action)
        command.add_argument("tenant", help="Tenant code")
        if action == "revoke":
            command.add_argument("key_id", type=int)
    args = parser.parse_args()

    try:
        if args.action == "issue":
            key_id, key = issue(args.tenant)
            print(f"Key ID: {key_id}\nAPI key (shown once): {key}")
        elif args.action == "list":
            print(json.dumps(list_keys(args.tenant), default=str))
        else:
            revoke(args.tenant, args.key_id)
            print("Key revoked")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (psycopg2.Error, OSError, KeyError):
        print("Key management database operation failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
