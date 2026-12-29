"""Create an API key row and print the plaintext key once.

Usage: python scripts/create_api_key.py --tenant acme_corp --sub svc-ingest --roles hr_admin
The tenant row is created if it does not exist yet (api_keys.tenant_id is a foreign key).
"""

from __future__ import annotations

import argparse
from datetime import timedelta

from sqlalchemy import text

from app.auth.api_keys import generate_api_key
from app.db.models import ApiKey
from app.db.session_sync import session_scope


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--sub", required=True)
    parser.add_argument("--roles", required=True, help="comma-separated, e.g. employee,legal")
    parser.add_argument("--ttl-days", type=int, default=None, help="omit for a non-expiring key")
    args = parser.parse_args()

    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    ttl = timedelta(days=args.ttl_days) if args.ttl_days is not None else None
    key = generate_api_key(args.tenant, args.sub, roles, ttl)

    with session_scope() as session:
        session.execute(
            text("INSERT INTO tenants (id, name) VALUES (:id, :id) ON CONFLICT DO NOTHING"),
            {"id": key.tenant_id},
        )
        session.flush()
        session.add(
            ApiKey(
                tenant_id=key.tenant_id,
                sub=key.sub,
                roles=key.roles,
                key_prefix=key.key_prefix,
                key_hash=key.key_hash,
                expires_at=key.expires_at,
            )
        )
    print(key.plaintext)


if __name__ == "__main__":
    main()
