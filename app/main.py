"""FastAPI surface for S2-CRM-038 (opportunity duplicate interception and merge)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import core
from app.core import DomainError
from app.iam import Principal, principal_from_headers
from app.models import Opportunity
from app.schemas import (
    DuplicateCheckOut,
    DuplicateCheckRequest,
    MergeOut,
    MergeRequest,
    OpportunityCreate,
    OpportunityOut,
)
from app.services import opportunities as service

app = FastAPI(title="member space · crm opportunity merge", version="1.0.0")


def get_session() -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(principal_from_headers)]


@app.exception_handler(DomainError)
def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    """One envelope for every refusal: ``{"error": {"code", "message", "details"}}``."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


@app.exception_handler(RequestValidationError)
def _request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Schema refusals use the same envelope as business refusals.

    FastAPI's default ``{"detail": [...]}`` would force an integrator to branch on the
    shape of a 422; here every 422 carries ``code`` = ``VALIDATION_ERROR`` and a list of
    ``{field, message, type}``, exactly like ``CRM_FORCE_REASON_INVALID`` and the rest.
    """
    errors = []
    for error in exc.errors():
        location = [str(part) for part in error.get("loc", ())]
        if location and location[0] in ("body", "query", "path", "header", "cookie"):
            location = location[1:]
        errors.append(
            {
                "field": ".".join(location) or "body",
                "message": str(error.get("msg", "invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "request failed validation",
                "details": {"errors": errors},
            }
        },
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/crm/opportunities/duplicate-check", response_model=DuplicateCheckOut)
def duplicate_check(
    payload: DuplicateCheckRequest, session: SessionDep, principal: PrincipalDep
) -> DuplicateCheckOut:
    return service.duplicate_check(session, principal, payload.company_id, payload.space_type)


@app.post("/api/crm/opportunities", response_model=OpportunityOut, status_code=201)
def create_opportunity(
    payload: OpportunityCreate, session: SessionDep, principal: PrincipalDep
) -> OpportunityOut:
    row = service.create_opportunity(session, principal, payload)
    return OpportunityOut.model_validate(row)


@app.get("/api/crm/opportunities/{opportunity_id}", response_model=OpportunityOut)
def get_opportunity(
    opportunity_id: uuid.UUID, session: SessionDep, principal: PrincipalDep
) -> OpportunityOut:
    row = session.get(Opportunity, opportunity_id)
    if row is None or row.org_id != principal.org_id or row.deleted_at is not None:
        raise DomainError(
            404, "CRM_OPPORTUNITY_NOT_FOUND", "opportunity not found", {"id": str(opportunity_id)}
        )
    return OpportunityOut.model_validate(row)


@app.post("/api/crm/opportunities/merge", response_model=MergeOut)
def merge_opportunities(payload: MergeRequest, session: SessionDep, principal: PrincipalDep) -> MergeOut:
    return service.merge_opportunities(session, principal, payload)
