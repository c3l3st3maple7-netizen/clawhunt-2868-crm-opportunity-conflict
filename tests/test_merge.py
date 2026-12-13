"""AC3 surface: merge re-points interactions and leads, soft-deletes duplicates."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.changelog import RECORDER
from app.models import Interaction, Lead, Opportunity
from tests.conftest import (
    OTHER_ORG_ID,
    fetch,
    headers,
    make_company,
    make_contract,
    make_interaction,
    make_lead,
    make_opportunity,
)

MERGE = "/api/crm/opportunities/merge"
MERGE_PERM = ("crm.opportunity.merge",)


def _merge_body(master: Opportunity, duplicates: list[Opportunity], **overrides):  # noqa: ANN202
    body = {
        "master_id": str(master.id),
        "duplicate_ids": [str(row.id) for row in duplicates],
        "confirm": True,
    }
    body.update(overrides)
    return body


def test_merge_repoints_interactions_and_leads_to_the_master(
    client: TestClient, session: Session
) -> None:
    """AC3: 合并后被合并商机的互动与来源线索均指向主记录（测试断言）."""
    company = make_company(session)
    master = make_opportunity(session, company, name="主记录", stage="discovery")
    first = make_opportunity(session, company, name="重复一", stage="proposal")
    second = make_opportunity(session, company, name="重复二", stage="site_visit")
    note_one = make_interaction(session, first)
    note_two = make_interaction(session, second)
    lead = make_lead(session, second)

    response = client.post(MERGE, json=_merge_body(master, [first, second]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repointed"] == {"interactions": 2, "leads": 1}
    session.expire_all()
    assert session.get(Interaction, note_one.id).opportunity_id == master.id  # type: ignore[union-attr]
    assert session.get(Interaction, note_two.id).opportunity_id == master.id  # type: ignore[union-attr]
    assert session.get(Lead, lead.id).converted_opportunity_id == master.id  # type: ignore[union-attr]


def test_merge_takes_the_furthest_stage_and_its_default_win_rate(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_opportunity(session, company, stage="discovery", amount_fen=1_000_000)
    duplicate = make_opportunity(session, company, stage="proposal")

    response = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 200
    body = response.json()
    assert body["stage"] == "proposal"
    assert body["win_probability"] == 55
    assert fetch(session, Opportunity, master.id).stage == "proposal"


def test_merge_applies_field_choices_and_keeps_the_master_otherwise(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_opportunity(
        session, company, stage="discovery", amount_fen=1_000_000, tier="gold", seats=10, area_sqm=100
    )
    duplicate = make_opportunity(session, company, stage="site_visit", amount_fen=9_000_000, tier="platinum")

    response = client.post(
        MERGE,
        json=_merge_body(
            master,
            [duplicate],
            field_choices={"expected_first_year_amount_fen": 2_500_000, "membership_tier": "diamond"},
        ),
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 200
    stored = fetch(session, Opportunity, master.id)
    assert stored.expected_first_year_amount_fen == 2_500_000
    assert stored.membership_tier == "diamond"
    # Not chosen => the master value stands, never the duplicate's larger amount.
    assert stored.seats_needed == 10
    assert stored.area_sqm == 100
    assert stored.space_type == "private_office"


def test_merge_soft_deletes_duplicates_with_merged_into_id(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 200
    absorbed = fetch(session, Opportunity, duplicate.id)
    assert absorbed.deleted_at is not None
    assert absorbed.merged_into_id == master.id
    assert fetch(session, Opportunity, master.id).deleted_at is None


def test_records_one_change_row_per_record_sharing_the_operation_id(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    first = make_opportunity(session, company)
    second = make_opportunity(session, company)

    response = client.post(
        MERGE, json=_merge_body(master, [first, second]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 200
    calls = RECORDER.calls
    assert len(calls) == 3
    assert {call.action for call in calls} == {"merge"}
    assert len({call.operation_id for call in calls}) == 1
    assert {call.object_id for call in calls} == {master.id, first.id, second.id}
    assert calls[0].actor == "sales-a"


def test_merge_refuses_records_of_different_companies(client: TestClient, session: Session) -> None:
    company = make_company(session)
    other = make_company(session, name="虚构会员企业乙")
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, other)

    response = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CRM_MERGE_NOT_SAME_COMPANY"


def test_merge_refuses_a_closed_duplicate(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company, stage="won")

    response = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_NOT_OPEN"
    assert str(duplicate.id) in error["details"]["not_open_ids"]


def test_merge_refuses_a_record_with_a_contract(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)
    make_contract(session, duplicate)

    response = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_HAS_CONTRACT"
    assert error["details"]["contracted_ids"] == [str(duplicate.id)]
    assert fetch(session, Opportunity, duplicate.id).deleted_at is None


def test_merge_needs_confirm(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], confirm=False),
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_CONFIRM_REQUIRED"


def test_merge_accepts_at_most_five_duplicates(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicates = [make_opportunity(session, company) for _ in range(6)]

    response = client.post(
        MERGE, json=_merge_body(master, duplicates), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_DUPLICATE_COUNT_INVALID"


def test_master_cannot_appear_among_duplicates(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], duplicate_ids=[str(duplicate.id), str(master.id)]),
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_MASTER_IN_DUPLICATES"


def test_merge_requires_its_permission_code(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(MERGE, json=_merge_body(master, [duplicate]), headers=headers())

    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.opportunity.merge"
    assert fetch(session, Opportunity, duplicate.id).deleted_at is None


def test_merge_cannot_reach_another_organisations_record(client: TestClient, session: Session) -> None:
    foreign_company = make_company(session, org_id=OTHER_ORG_ID)
    mine = make_company(session)
    master = make_opportunity(session, mine)
    foreign = make_opportunity(session, foreign_company)

    response = client.post(
        MERGE, json=_merge_body(master, [foreign]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_OPPORTUNITY_NOT_FOUND"


def test_after_merge_the_duplicate_check_is_clean(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company, stage="discovery")
    duplicate = make_opportunity(session, company, stage="negotiation")

    merged = client.post(
        MERGE, json=_merge_body(master, [duplicate]), headers=headers(permissions=MERGE_PERM)
    )
    assert merged.status_code == 200

    check = client.post(
        "/api/crm/opportunities/duplicate-check",
        json={"company_id": str(company.id), "space_type": "private_office"},
        headers=headers(),
    )
    assert check.status_code == 200
    ids = {row["id"] for row in check.json()["conflicts"]}
    assert ids == {str(master.id)}


def test_unknown_opportunity_is_404(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json={"master_id": str(master.id), "duplicate_ids": [str(uuid.uuid4())], "confirm": True},
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_OPPORTUNITY_NOT_FOUND"


def test_unknown_field_choice_is_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={"stage": "won"}),
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_FIELD_CHOICES_INVALID"
    assert session.execute(select(Opportunity).where(Opportunity.stage == "won")).first() is None
