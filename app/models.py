"""Tables for S2-CRM-038: company, opportunity, interaction, lead and contract.

Only the columns this ticket reasons about are modelled; columns owned by other
tickets keep the platform-wide seven columns (id / org_id / site_id / created_at /
created_by / updated_at / deleted_at) so that the merge and the duplicate check
never lose the audit trail.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base, TenantMixin

OPEN_STAGES: tuple[str, ...] = ("discovery", "site_visit", "proposal", "negotiation")
ALL_STAGES: tuple[str, ...] = (*OPEN_STAGES, "won", "lost")

# ""推进最远"" is an ordering, not a timestamp comparison: a proposal created
# yesterday is ahead of a negotiation created today, because the pipeline order is
# what the sales director reads.
STAGE_ORDER: dict[str, int] = {stage: position for position, stage in enumerate(ALL_STAGES)}

# Default win probability per stage, used when a merge moves the master forward.
DEFAULT_WIN_PROBABILITY: dict[str, int] = {
    "discovery": 10,
    "site_visit": 30,
    "proposal": 55,
    "negotiation": 75,
    "won": 100,
    "lost": 0,
}

# Columns a merge may take from field_choices. Stage and win probability are
# derived from the pipeline, never chosen by the caller.
MERGE_CHOICE_FIELDS: tuple[str, ...] = (
    "expected_first_year_amount_fen",
    "membership_tier",
    "space_type",
    "seats_needed",
    "area_sqm",
)


class Company(TenantMixin, Base):
    __tablename__ = "crm_company"

    name: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (Index("ix_crm_company_org_name", "org_id", "name"),)


class Opportunity(TenantMixin, Base):
    __tablename__ = "crm_opportunity"

    company_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_company.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="discovery")
    space_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    owner_user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    win_probability: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    expected_first_year_amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    membership_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seats_needed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    area_sqm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_move_in_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_close_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    lost_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Added by this ticket: the justification kept when a conflict was forced.
    force_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Set on the rows a merge absorbed; the row itself is soft-deleted.
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_opportunity.id"), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "stage IN ('discovery', 'site_visit', 'proposal', 'negotiation', 'won', 'lost')",
            name="ck_crm_opportunity_stage",
        ),
        CheckConstraint(
            "win_probability >= 0 AND win_probability <= 100", name="ck_crm_opportunity_win_probability"
        ),
        CheckConstraint(
            "force_reason IS NULL OR char_length(force_reason) BETWEEN 5 AND 200",
            name="ck_crm_opportunity_force_reason_length",
        ),
        Index(
            "ix_crm_opportunity_org_company_stage",
            "org_id",
            "company_id",
            "stage",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_crm_opportunity_org_owner", "org_id", "owner_user_id"),
    )


class Interaction(TenantMixin, Base):
    """Meeting note attached to an opportunity; a merge re-points opportunity_id."""

    __tablename__ = "crm_interaction"

    opportunity_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_opportunity.id"), nullable=True
    )
    contact_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False, default="meeting")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_crm_interaction_org_opportunity", "org_id", "opportunity_id"),)


class Lead(TenantMixin, Base):
    """Source lead; converted_opportunity_id is re-pointed to the merge master."""

    __tablename__ = "crm_lead"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    converted_opportunity_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_opportunity.id"), nullable=True
    )

    __table_args__ = (Index("ix_crm_lead_org_converted", "org_id", "converted_opportunity_id"),)


class Contract(TenantMixin, Base):
    """Any live contract blocks a merge: money already flows on that record."""

    __tablename__ = "crm_contract"

    opportunity_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_opportunity.id"), nullable=False
    )
    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    __table_args__ = (
        Index(
            "uq_crm_contract_org_no",
            "org_id",
            "contract_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )
