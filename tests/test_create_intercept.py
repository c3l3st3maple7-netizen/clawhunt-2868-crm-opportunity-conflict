"""AC1/AC2 surface: creation is blocked on a foreign conflict unless forced with a reason."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Opportunity
from tests.conftest import headers, make_company, make_opportunity

CREATE = "/api/crm/opportunities"
FORCE = ("crm.opportunity.force_create",)


def _payload(company_id, **overrides):  # noqa: ANN001, ANN202 - test helper
    body = {
        "company_id": str(company_id),
        "name": "新商机",
        "space_type": "private_office",
        "expected_first_year_amount_fen": 18_000_00,
        "membership_tier": "gold",
        "seats_needed": 20,
        "area_sqm": 200,
    }
    body.update(overrides)
    return body


def _count(session: Session) -> int:
    return int(session.execute(select(func.count()).select_from(Opportunity)).scalar_one())


def test_create_is_refused_409_with_the_conflicting_id(client: TestClient, session: Session) -> None:
    company = make_company(session)
    existing = make_opportunity(session, company, owner="sales-b")

    response = client.post(CREATE, json=_payload(company.id), headers=headers())

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "CRM_OPPORTUNITY_CONFLICT"
    assert error["details"]["conflicts"][0]["id"] == str(existing.id)
    assert _count(session) == 1


def test_create_is_allowed_when_the_current_user_owns_the_conflict(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    make_opportunity(session, company, owner="sales-a")

    response = client.post(CREATE, json=_payload(company.id), headers=headers(user="sales-a"))

    assert response.status_code == 201
    assert response.json()["owner_user_id"] == "sales-a"


def test_force_without_the_permission_is_403_and_creates_nothing(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    make_opportunity(session, company, owner="sales-b")

    response = client.post(
        CREATE,
        json=_payload(company.id, force=True, force_reason="客户点名要求本人跟进"),
        headers=headers(),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CRM_FORCE_CREATE_FORBIDDEN"
    assert response.json()["error"]["details"]["required_permission"] == "crm.opportunity.force_create"
    assert _count(session) == 1


def test_force_with_a_short_reason_is_422(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, owner="sales-b")

    response = client.post(
        CREATE,
        json=_payload(company.id, force=True, force_reason="四个字符"),
        headers=headers(permissions=FORCE),
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "CRM_FORCE_REASON_INVALID"
    assert error["details"]["min_length"] == 5
    assert _count(session) == 1


def test_force_with_a_201_character_reason_is_422(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, owner="sales-b")

    response = client.post(
        CREATE,
        json=_payload(company.id, force=True, force_reason="强" * 201),
        headers=headers(permissions=FORCE),
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"]["max_length"] == 200


def test_force_with_permission_persists_the_reason(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, owner="sales-b")

    response = client.post(
        CREATE,
        json=_payload(company.id, force=True, force_reason="客户指定由我承接，原负责人已交接"),
        headers=headers(permissions=FORCE),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["force_reason"] == "客户指定由我承接，原负责人已交接"
    stored = session.execute(select(Opportunity).where(Opportunity.id == body["id"])).scalar_one()
    assert stored.force_reason == "客户指定由我承接，原负责人已交接"


def test_reason_without_force_is_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE,
        json=_payload(company.id, force_reason="没有 force 的原因不落库"),
        headers=headers(permissions=FORCE),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_FORCE_REASON_WITHOUT_FORCE"


def test_a_closed_stage_is_not_a_duplicate(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, stage="won", owner="sales-b")

    response = client.post(CREATE, json=_payload(company.id, stage="won"), headers=headers())

    assert response.status_code == 201


def test_a_different_space_type_is_not_a_duplicate(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_opportunity(session, company, space_type="private_office", owner="sales-b")

    response = client.post(CREATE, json=_payload(company.id, space_type="coworking"), headers=headers())

    assert response.status_code == 201


def test_default_win_probability_follows_the_stage(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(CREATE, json=_payload(company.id, stage="negotiation"), headers=headers())

    assert response.status_code == 201
    assert response.json()["win_probability"] == 75


def test_create_is_tenant_scoped(client: TestClient, session: Session) -> None:
    from tests.conftest import OTHER_ORG_ID

    company = make_company(session, org_id=OTHER_ORG_ID)

    response = client.post(CREATE, json=_payload(company.id), headers=headers())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_COMPANY_NOT_FOUND"
