"""Read-only tenant statistics. Fixed parameterized SQL per metric; no text-to-SQL.

Tenant and roles come strictly from ``get_auth_context()``; the caller (LLM) supplies only a
``StatsMetric`` member.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schemas import StatsMetric
from app.cache.retrieval_cache import RetrievalCache
from app.config import Settings
from app.core.context import get_auth_context
from app.core.errors import Forbidden, ValidationFailed

_SQL: dict[StatsMetric, str] = {
    StatsMetric.document_count: (
        "SELECT count(*) FROM documents "
        "WHERE tenant_id = :tenant_id AND allowed_roles && CAST(:roles AS text[])"
    ),
    StatsMetric.chunk_count: (
        "SELECT count(*) FROM chunks "
        "WHERE tenant_id = :tenant_id AND allowed_roles && CAST(:roles AS text[])"
    ),
    StatsMetric.documents_by_type: (
        "SELECT content_type, count(*) FROM documents "
        "WHERE tenant_id = :tenant_id AND allowed_roles && CAST(:roles AS text[]) "
        "GROUP BY content_type ORDER BY content_type"
    ),
    StatsMetric.recent_documents: (
        "SELECT slug, title, created_at FROM documents "
        "WHERE tenant_id = :tenant_id AND allowed_roles && CAST(:roles AS text[]) "
        "ORDER BY created_at DESC, id LIMIT 5"
    ),
    StatsMetric.ingestion_job_status_counts: (
        "SELECT status, count(*) FROM ingestion_jobs WHERE tenant_id = :tenant_id "
        "GROUP BY status ORDER BY status"
    ),
}


async def tenant_stats(
    session: AsyncSession,
    metric: StatsMetric,
    settings: Settings,
    cache: RetrievalCache | None = None,
) -> dict[str, Any]:
    if not isinstance(metric, StatsMetric):
        raise ValidationFailed("Unknown stats metric")
    ctx = get_auth_context()

    cacheable = metric is not StatsMetric.ingestion_job_status_counts
    if not cacheable and not ctx.roles.intersection(settings.UPLOAD_ROLES):
        raise Forbidden("Ingestion job statistics require an upload role")

    if cacheable and cache is not None:
        cached = await cache.get_stats(ctx.tenant_id, ctx.roles, metric.value)
        if cached is not None:
            return {"metric": metric.value, "value": cached}

    params: dict[str, Any] = {"tenant_id": ctx.tenant_id}
    if cacheable:
        params["roles"] = sorted(ctx.roles)
    rows = (await session.execute(text(_SQL[metric]), params)).all()

    value: Any
    if metric in (StatsMetric.document_count, StatsMetric.chunk_count):
        value = int(rows[0][0])
    elif metric is StatsMetric.recent_documents:
        value = [{"slug": r[0], "title": r[1], "created_at": r[2].isoformat()} for r in rows]
    else:
        value = {str(r[0]): int(r[1]) for r in rows}

    if cacheable and cache is not None:
        await cache.set_stats(ctx.tenant_id, ctx.roles, metric.value, value)
    return {"metric": metric.value, "value": value}
