from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.params import Depends as DependsParam
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_auth
from app.config import get_settings
from app.core.context import AuthContext
from app.db.session_async import get_session
from app.retrieval.schemas import RetrievalMode, RetrievalResult
from app.retrieval.service import RetrievalService, repo_factory_from_session

router = APIRouter(prefix="/retrieval", tags=["retrieval"])

# Hook for P2-T05: append the rate-limit dependency (RATE_COST_SEARCH) here. It may read
# get_auth_context(): AuthContextMiddleware has already rejected unauthenticated requests.
SEARCH_DEPENDENCIES: list[DependsParam] = []


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: RetrievalMode = RetrievalMode.hybrid_rerank
    top_k: int = Field(default=5, ge=1, le=50)
    use_cache: bool = True


def get_retrieval_service(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> RetrievalService:
    state = request.app.state
    return RetrievalService(
        embedder=state.embedder,
        reranker=state.reranker,
        repo_factory=repo_factory_from_session(session),
        cache=getattr(state, "retrieval_cache", None),  # P2-T04 sets app.state.retrieval_cache
        settings=get_settings(),
    )


@router.post("/search", response_model=RetrievalResult, dependencies=SEARCH_DEPENDENCIES)
async def search(
    body: SearchRequest,
    _ctx: AuthContext = Depends(require_auth),  # noqa: B008
    service: RetrievalService = Depends(get_retrieval_service),  # noqa: B008
) -> RetrievalResult:
    return await service.search(body.query, body.mode, body.top_k, body.use_cache)
