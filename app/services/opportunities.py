"""Duplicate interception and same-company opportunity merge (S2-CRM-038)."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.changelog import record_change
from app.core import DomainError, utcnow
from app.iam import Principal, require
from app.models import (
    DEFAULT_WIN_PROBABILITY,
    MERGE_CHOICE_FIELDS,
    OPEN_STAGES,
    STAGE_ORDER,
    Company,
    Contract,
    Interaction,
    Lead,
    Opportunity,
)
from app.schemas import (
    INT4_MAX,
    INT8_MAX,
    ConflictOut,
    DuplicateCheckOut,
    MergeOut,
    OpportunityCreate,
    OpportunityOut,
    RepointedOut,
)

MAX_MERGE_DUPLICATES = 5
FORCE_CREATE_PERMISSION = "crm.opportunity.force_create"
MERGE_PERMISSION = "crm.opportunity.merge"


def find_conflicts(
    session: Session,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    space_type: str | None,
) -> list[Opportunity]:
    """Open opportunities of one company that the new record would collide with.

    A filled ``space_type`` compares on the pair (company, space_type); an empty one
    falls back to the company alone, exactly as the ticket defines it.
    """
    stmt = (
        select(Opportunity)
        .where(
            Opportunity.org_id == org_id,
            Opportunity.company_id == company_id,
            Opportunity.deleted_at.is_(None),
        )
        .order_by(Opportunity.updated_at.desc(), Opportunity.id)
    )
    if space_type is None:
        stmt = stmt.where(Opportunity.stage.in_(OPEN_STAGES))
    else:
        stmt = stmt.where(Opportunity.stage.in_(OPEN_STAGES), Opportunity.space_type == space_type)
    return list(session.execute(stmt).scalars())


def duplicate_check(
    session: Session, principal: Principal, company_id: uuid.UUID, space_type: str | None
) -> DuplicateCheckOut:
    _require_company(session, principal.org_id, company_id)
    conflicts = find_conflicts(session, principal.org_id, company_id, space_type)
    return DuplicateCheckOut(
        company_id=company_id,
        space_type=space_type,
        conflicts=[ConflictOut.model_validate(row) for row in conflicts],
        count=len(conflicts),
    )


def _require_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = session.get(Company, company_id)
    if company is None or company.org_id != org_id or company.deleted_at is not None:
        raise DomainError(
            404,
            "CRM_COMPANY_NOT_FOUND",
            "company does not exist in this organisation",
            {"company_id": str(company_id)},
        )
    return company


def _advisory_key(org_id: uuid.UUID, company_id: uuid.UUID) -> int:
    """A stable 64-bit key for one (tenant, company) pair.

    The duplicate rule spans rows ("open opportunity of the same company and space
    type") and no unique index can express it, so two salespeople saving at the same
    instant could both see an empty conflict set and both insert. A transaction-scoped
    advisory lock on the company makes the check-and-insert atomic per company:
    the second request waits, re-reads, and gets its 409. The lock is released by the
    commit or the rollback, so a refused request never keeps the company blocked.
    """
    digest = hashlib.blake2b(f"{org_id}:{company_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def lock_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> None:
    session.execute(select(func.pg_advisory_xact_lock(_advisory_key(org_id, company_id))))


def _validate_force(payload: OpportunityCreate, principal: Principal) -> str | None:
    if not payload.force:
        if payload.force_reason is not None:
            raise DomainError(
                422,
                "CRM_FORCE_REASON_WITHOUT_FORCE",
                "force_reason is only accepted together with force=true",
                {"field": "force_reason"},
            )
        return None
    if not principal.can(FORCE_CREATE_PERMISSION):
        raise DomainError(
            403,
            "CRM_FORCE_CREATE_FORBIDDEN",
            "forcing past an opportunity owned by another user needs crm.opportunity.force_create",
            {"required_permission": FORCE_CREATE_PERMISSION},
        )
    reason = (payload.force_reason or "").strip()
    # 5–200 characters, counted the way PostgreSQL counts them (code points).
    if not 5 <= len(reason) <= 200:
        raise DomainError(
            422,
            "CRM_FORCE_REASON_INVALID",
            "force_reason must be 5-200 characters",
            {"field": "force_reason", "min_length": 5, "max_length": 200, "actual_length": len(reason)},
        )
    return reason


def create_opportunity(session: Session, principal: Principal, payload: OpportunityCreate) -> Opportunity:
    _require_company(session, principal.org_id, payload.company_id)
    force_reason = _validate_force(payload, principal)
    # Serialise creators of the same company before the conflict read (see
    # :func:`_advisory_key`); the transaction ends with the commit below.
    lock_company(session, principal.org_id, payload.company_id)

    conflicts = find_conflicts(session, principal.org_id, payload.company_id, payload.space_type)
    foreign = [row for row in conflicts if row.owner_user_id != principal.user_id]
    # The ticket defines a collision by the *existing* record's stage, not by the stage
    # of the record being created: back-filling a won/lost opportunity for a company
    # that already has an open one is still a collision and needs force=true.
    if foreign and not payload.force:
        raise DomainError(
            409,
            "CRM_OPPORTUNITY_CONFLICT",
            "an open opportunity for this company and space type already belongs to another user",
            {
                "company_id": str(payload.company_id),
                "space_type": payload.space_type,
                "conflicts": [ConflictOut.model_validate(row).model_dump(mode="json") for row in foreign],
            },
        )

    owner = payload.owner_user_id or principal.user_id
    stage = payload.stage
    opportunity = Opportunity(
        org_id=principal.org_id,
        site_id=None,
        created_by=principal.user_id,
        company_id=payload.company_id,
        name=payload.name,
        stage=stage,
        space_type=payload.space_type,
        owner_user_id=owner,
        win_probability=(
            payload.win_probability if payload.win_probability is not None else DEFAULT_WIN_PROBABILITY[stage]
        ),
        expected_first_year_amount_fen=payload.expected_first_year_amount_fen,
        membership_tier=payload.membership_tier,
        seats_needed=payload.seats_needed,
        area_sqm=payload.area_sqm,
        expected_move_in_date=payload.expected_move_in_date,
        expected_close_date=payload.expected_close_date,
        force_reason=force_reason,
    )
    session.add(opportunity)
    session.commit()
    return opportunity


def _choice_int(field: str, value: Any, maximum: int, *, nullable: bool) -> int | None:
    """Integer choices must fit the column they are written to.

    ``expected_first_year_amount_fen`` is NOT NULL, so an explicit null is refused
    instead of reaching PostgreSQL as an IntegrityError (a 500 the client cannot read).
    """
    if value is None:
        if nullable:
            return None
        raise DomainError(
            422,
            "CRM_MERGE_FIELD_CHOICES_INVALID",
            f"field_choices.{field} may not be null",
            {"field": field},
        )
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= maximum:
        raise DomainError(
            422,
            "CRM_MERGE_FIELD_CHOICES_INVALID",
            f"field_choices.{field} must be an integer between 0 and {maximum}",
            {"field": field, "min_value": 0, "max_value": maximum},
        )
    return value


def _choice_str(field: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DomainError(
            422,
            "CRM_MERGE_FIELD_CHOICES_INVALID",
            f"field_choices.{field} must be text",
            {"field": field},
        )
    cleaned = value.strip()
    if not 1 <= len(cleaned) <= 32:
        raise DomainError(
            422,
            "CRM_MERGE_FIELD_CHOICES_INVALID",
            f"field_choices.{field} must be 1-32 characters",
            {"field": field, "min_length": 1, "max_length": 32},
        )
    return cleaned


def _validated_choices(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Only the fields the ticket allows are accepted, with their column types."""
    choices = dict(raw or {})
    unknown = sorted(set(choices) - set(MERGE_CHOICE_FIELDS))
    if unknown:
        raise DomainError(
            422,
            "CRM_MERGE_FIELD_CHOICES_INVALID",
            "field_choices contains fields a merge may not set",
            {"unknown_fields": unknown, "allowed_fields": list(MERGE_CHOICE_FIELDS)},
        )
    cleaned: dict[str, Any] = {}
    for field, value in choices.items():
        if field == "expected_first_year_amount_fen":
            cleaned[field] = _choice_int(field, value, INT8_MAX, nullable=False)
        elif field in ("seats_needed", "area_sqm"):
            cleaned[field] = _choice_int(field, value, INT4_MAX, nullable=True)
        else:  # membership_tier / space_type
            cleaned[field] = _choice_str(field, value)
    return cleaned


def _snapshot(row: Opportunity) -> dict[str, Any]:
    return {
        "name": row.name,
        "stage": row.stage,
        "win_probability": row.win_probability,
        "owner_user_id": row.owner_user_id,
        "expected_first_year_amount_fen": row.expected_first_year_amount_fen,
        "membership_tier": row.membership_tier,
        "space_type": row.space_type,
        "seats_needed": row.seats_needed,
        "area_sqm": row.area_sqm,
        "expected_move_in_date": _iso(row.expected_move_in_date),
        "expected_close_date": _iso(row.expected_close_date),
    }


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def merge_opportunities(session: Session, principal: Principal, payload: Any) -> MergeOut:
    require(principal, MERGE_PERMISSION)
    if not payload.confirm:
        raise DomainError(
            422,
            "CRM_MERGE_CONFIRM_REQUIRED",
            "merge needs confirm=true: the absorbed records are soft-deleted",
            {"field": "confirm"},
        )
    duplicate_ids: list[uuid.UUID] = list(payload.duplicate_ids)
    if not 1 <= len(duplicate_ids) <= MAX_MERGE_DUPLICATES:
        raise DomainError(
            422,
            "CRM_MERGE_DUPLICATE_COUNT_INVALID",
            f"duplicate_ids must hold 1-{MAX_MERGE_DUPLICATES} records",
            {"count": len(duplicate_ids)},
        )
    if len(set(duplicate_ids)) != len(duplicate_ids):
        raise DomainError(422, "CRM_MERGE_DUPLICATE_IDS_INVALID", "duplicate_ids repeats a record")
    if payload.master_id in duplicate_ids:
        raise DomainError(
            422, "CRM_MERGE_MASTER_IN_DUPLICATES", "master_id cannot also be a duplicate"
        )
    choices = _validated_choices(payload.field_choices)

    wanted = [payload.master_id, *duplicate_ids]
    locked = list(
        session.execute(
            select(Opportunity)
            .where(
                Opportunity.org_id == principal.org_id,
                Opportunity.id.in_(wanted),
                Opportunity.deleted_at.is_(None),
            )
            # Deterministic lock order: two merges touching the same pair cannot
            # deadlock each other.
            .order_by(Opportunity.id)
            .with_for_update()
        ).scalars()
    )
    rows = {row.id: row for row in locked}
    missing = [str(item) for item in wanted if item not in rows]
    if missing:
        raise DomainError(
            404, "CRM_OPPORTUNITY_NOT_FOUND", "opportunity not found in this organisation", {"ids": missing}
        )
    master = rows[payload.master_id]
    duplicates = [rows[item] for item in duplicate_ids]
    records = [master, *duplicates]

    companies = {row.company_id for row in records}
    if len(companies) != 1:
        raise DomainError(
            409,
            "CRM_MERGE_NOT_SAME_COMPANY",
            "every record of a merge must belong to the same company",
            {"company_ids": sorted(str(item) for item in companies)},
        )
    closed = [str(row.id) for row in records if row.stage not in OPEN_STAGES]
    if closed:
        raise DomainError(
            409,
            "CRM_MERGE_NOT_OPEN",
            "only opportunities in an open stage can be merged",
            {"not_open_ids": closed},
        )
    contracted = list(
        session.execute(
            select(Contract.opportunity_id).where(
                Contract.org_id == principal.org_id,
                Contract.opportunity_id.in_([row.id for row in records]),
                Contract.deleted_at.is_(None),
            )
        ).scalars()
    )
    if contracted:
        raise DomainError(
            409,
            "CRM_MERGE_HAS_CONTRACT",
            "a merged opportunity already has a contract",
            {"contracted_ids": sorted(str(item) for item in contracted)},
        )

    before = {row.id: _snapshot(row) for row in records}

    # ""推进最远"" decides the stage, and the merged record then carries that
    # stage's default win rate rather than the master's stale number.
    furthest = max(records, key=lambda row: STAGE_ORDER[row.stage]).stage
    master.stage = furthest
    master.win_probability = DEFAULT_WIN_PROBABILITY[furthest]
    for field, value in choices.items():
        setattr(master, field, value)

    interactions_result = session.execute(
        update(Interaction)
        .where(Interaction.org_id == principal.org_id, Interaction.opportunity_id.in_(duplicate_ids))
        .values(opportunity_id=master.id)
    )
    leads_result = session.execute(
        update(Lead)
        .where(Lead.org_id == principal.org_id, Lead.converted_opportunity_id.in_(duplicate_ids))
        .values(converted_opportunity_id=master.id)
    )
    interactions = interactions_result.rowcount  # type: ignore[attr-defined]
    leads = leads_result.rowcount  # type: ignore[attr-defined]

    now = utcnow()
    for row in duplicates:
        row.merged_into_id = master.id
        row.deleted_at = now

    operation_id = uuid.uuid4()
    after = {row.id: _snapshot(row) for row in records}
    for row in records:
        record_change(
            session,
            "crm_opportunity",
            row.id,
            "merge",
            before[row.id],
            after[row.id],
            principal.user_id,
            reason=f"merged into {master.id}",
            operation_id=operation_id,
        )
    session.commit()

    return MergeOut(
        master=OpportunityOut.model_validate(master),
        merged_ids=duplicate_ids,
        stage=master.stage,
        win_probability=master.win_probability,
        operation_id=operation_id,
        repointed=RepointedOut(
            interactions=int(interactions or 0),
            leads=int(leads or 0),
        ),
    )
