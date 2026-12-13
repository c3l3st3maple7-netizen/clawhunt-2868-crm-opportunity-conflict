"""Fixtures: a real PostgreSQL 16 schema, tenant seeds and a client factory."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError(
        "DATABASE_URL must point at a PostgreSQL 16 database; run `sh scripts/test.sh` "
        "or export a DSN such as postgresql+psycopg://user:pass@127.0.0.1:5432/db"
    )

from app import core  # noqa: E402
from app.changelog import RECORDER  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Company, Contract, Interaction, Lead, Opportunity  # noqa: E402

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_ORG_ID = uuid.UUID("99999999-9999-4999-8999-999999999999")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
NOW = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)

TABLES = (
    "crm_contract",
    "crm_lead",
    "crm_interaction",
    "crm_opportunity",
    "crm_company",
)


@pytest.fixture(autouse=True)
def _reset_recorder() -> None:
    RECORDER.reset()


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    engine = core.get_engine()
    core.Base.metadata.create_all(engine)
    yield engine


@pytest.fixture()
def truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture()
def session(engine: Engine, truncate_all: None) -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client(session: Session) -> Iterator[TestClient]:  # noqa: ARG001 - ordering via session
    with TestClient(app, headers={"X-User-Id": "sales-a", "X-Org-Id": str(ORG_ID)}) as test_client:
        yield test_client


def headers(
    *,
    user: str = "sales-a",
    permissions: tuple[str, ...] = (),
    org_id: uuid.UUID = ORG_ID,
) -> dict[str, str]:
    return {
        "X-User-Id": user,
        "X-Org-Id": str(org_id),
        "X-Permissions": ",".join(permissions),
    }


def make_company(session: Session, org_id: uuid.UUID = ORG_ID, name: str = "虚构会员企业甲") -> Company:
    company = Company(org_id=org_id, site_id=SITE_ID, name=name, created_by="seed")
    session.add(company)
    session.commit()
    return company


def make_opportunity(
    session: Session,
    company: Company,
    *,
    name: str = "商机A",
    stage: str = "discovery",
    space_type: str | None = "private_office",
    owner: str | None = "sales-b",
    amount_fen: int = 12_000_00,
    tier: str | None = "gold",
    seats: int | None = 12,
    area_sqm: int | None = 120,
) -> Opportunity:
    from app.models import DEFAULT_WIN_PROBABILITY

    row = Opportunity(
        org_id=company.org_id,
        site_id=SITE_ID,
        created_by="seed",
        company_id=company.id,
        name=name,
        stage=stage,
        space_type=space_type,
        owner_user_id=owner,
        win_probability=DEFAULT_WIN_PROBABILITY[stage],
        expected_first_year_amount_fen=amount_fen,
        membership_tier=tier,
        seats_needed=seats,
        area_sqm=area_sqm,
        expected_move_in_date=None,
        expected_close_date=None,
    )
    session.add(row)
    session.commit()
    return row


def make_interaction(session: Session, opportunity: Opportunity, summary: str = "初次拜访纪要") -> Interaction:
    row = Interaction(
        org_id=opportunity.org_id,
        site_id=SITE_ID,
        created_by="seed",
        opportunity_id=opportunity.id,
        type="meeting",
        occurred_at=NOW,
        summary=summary,
    )
    session.add(row)
    session.commit()
    return row


def make_lead(session: Session, opportunity: Opportunity, name: str = "线索甲") -> Lead:
    row = Lead(
        org_id=opportunity.org_id,
        site_id=SITE_ID,
        created_by="seed",
        name=name,
        converted_opportunity_id=opportunity.id,
    )
    session.add(row)
    session.commit()
    return row


def make_contract(session: Session, opportunity: Opportunity, number: str = "HT-2026-001") -> Contract:
    row = Contract(
        org_id=opportunity.org_id,
        site_id=SITE_ID,
        created_by="seed",
        opportunity_id=opportunity.id,
        contract_no=number,
        amount_fen=12_000_00,
    )
    session.add(row)
    session.commit()
    return row


def fetch(session: Session, model: type, row_id: uuid.UUID):  # noqa: ANN201 - test helper
    session.expire_all()
    table = getattr(model, "__table__")  # noqa: B009 - the helper is generic on purpose
    return session.execute(select(model).where(table.c.id == row_id)).scalar_one()
