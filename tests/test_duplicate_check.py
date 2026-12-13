"""AC1 surface: the duplicate check itself (open stage, space type, tenant, soft delete)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Opportunity
from tests.conftest import (
    ORG_ID,
    OTHER_ORG_ID,
    headers,
    make_company,
    make_opportunity,
)

CHECK = "/api/crm/opportunities/duplicate-check"


def test_duplicate_check_lists_open_opportunity_of_same_company_and_space_type(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    existing = make_opportunity(session, company, stage="proposal")

    response = client.post(
        CHECK,
        json={"company_id": str(company.id), "space_type": "private_office"},
        headers=headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    conflict = body["conflicts"][0]
    assert conflict["id"] == str(existing.id)
    assert conflict["stage"] == "proposal"
    assert conflict["owner_user_id"] == "sales-b"
    # The four fields the ticket asks for are present, nothing more is required.
    assert {"id", "name", "stage", "owner_user_id", "updated_at"} <= set(conflict)


def test_duplicate_check_ignores_a_different_space_type(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, space_type="private_office")

    response = client.post(
        CHECK,
        json={"company_id": str(company.id), "space_type": "coworking"},
        headers=headers(),
    )

    assert response.status_code == 200
    assert response.json()["conflicts"] == []


def test_duplicate_check_ignores_closed_stages(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, name="赢单", stage="won")
    make_opportunity(session, company, name="输单", stage="lost")

    response = client.post(
        CHECK,
        json={"company_id": str(company.id), "space_type": "private_office"},
        headers=headers(),
    )

    assert response.status_code == 200
    assert response.json()["count"] == 0


def test_duplicate_check_without_space_type_compares_the_company_only(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    first = make_opportunity(session, company, name="私享办公", space_type="private_office")
    second = make_opportunity(session, company, name="联合办公", space_type="coworking")

    response = client.post(CHECK, json={"company_id": str(company.id)}, headers=headers())

    assert response.status_code == 200
    assert {row["id"] for row in response.json()["conflicts"]} == {str(first.id), str(second.id)}


def test_duplicate_check_skips_soft_deleted_records(client: TestClient, session: Session) -> None:
    company = make_company(session)
    row = make_opportunity(session, company)
    row.deleted_at = row.updated_at
    session.commit()

    response = client.post(
        CHECK,
        json={"company_id": str(company.id), "space_type": "private_office"},
        headers=headers(),
    )

    assert response.status_code == 200
    assert response.json()["conflicts"] == []


def test_duplicate_check_does_not_leak_another_organisation(client: TestClient, session: Session) -> None:
    company = make_company(session)
    # Same company_id, but the row belongs to another tenant: a URL/query bug must
    # not surface it.
    stray = Opportunity(
        org_id=OTHER_ORG_ID,
        company_id=company.id,
        name="他租户商机",
        stage="proposal",
        space_type="private_office",
        owner_user_id="someone-else",
        win_probability=55,
        expected_first_year_amount_fen=0,
    )
    session.add(stray)
    session.commit()

    response = client.post(
        CHECK,
        json={"company_id": str(company.id), "space_type": "private_office"},
        headers=headers(),
    )

    assert response.status_code == 200
    assert response.json()["conflicts"] == []


def test_duplicate_check_unknown_company_is_404(client: TestClient, session: Session) -> None:
    response = client.post(CHECK, json={"company_id": str(uuid.uuid4())}, headers=headers())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_COMPANY_NOT_FOUND"


def test_duplicate_check_requires_a_tenant_header(client: TestClient) -> None:
    # A bare client: the fixture's default X-Org-Id would otherwise fill the gap.
    with TestClient(client.app) as bare:
        response = bare.post(CHECK, json={"company_id": str(uuid.uuid4())}, headers={"X-User-Id": "sales-a"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "ORG_REQUIRED"


def test_duplicate_check_reads_only_the_calling_organisation(client: TestClient, session: Session) -> None:
    company = make_company(session, org_id=OTHER_ORG_ID)
    make_opportunity(session, company, owner="sales-z")

    response = client.post(
        CHECK,
        json={"company_id": str(company.id)},
        headers=headers(org_id=ORG_ID),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_COMPANY_NOT_FOUND"
