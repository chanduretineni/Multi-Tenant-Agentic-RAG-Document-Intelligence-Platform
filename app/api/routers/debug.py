from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth.deps import require_auth
from app.core.context import AuthContext

router = APIRouter(prefix="/api/v1", tags=["debug"])


@router.get("/whoami")
async def whoami(ctx: AuthContext = Depends(require_auth)) -> dict[str, object]:  # noqa: B008
    return {"sub": ctx.sub, "tenant_id": ctx.tenant_id, "roles": sorted(ctx.roles)}
