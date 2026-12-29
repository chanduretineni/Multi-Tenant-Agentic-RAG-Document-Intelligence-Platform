"""Print a signed HS256 JWT for local development.

Usage: python scripts/issue_token.py --tenant acme_corp --sub alice --roles employee,legal
"""

from __future__ import annotations

import argparse

from app.auth.jwt_auth import issue_jwt
from app.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--sub", required=True)
    parser.add_argument("--roles", required=True, help="comma-separated, e.g. employee,legal")
    parser.add_argument("--ttl-minutes", type=int, default=60)
    args = parser.parse_args()

    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    print(
        issue_jwt(
            sub=args.sub,
            tenant_id=args.tenant,
            roles=roles,
            ttl_minutes=args.ttl_minutes,
            settings=get_settings(),
        )
    )


if __name__ == "__main__":
    main()
