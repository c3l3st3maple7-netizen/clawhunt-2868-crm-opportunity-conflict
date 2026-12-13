"""Regressions for the third-party adversarial QA round (see docs/qa-findings.md).

Each test names the defect it locks down: a 500 that used to escape to the client, a
blank value that used to defeat the duplicate rule, and the create race that used to
let two salespeople save the same opportunity at once.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.main import app
from app.models import Interaction, Opportunity
from tests.conftest import fetch, headers, make_company, make_interaction, make_opportunity

CREATE = "/api/crm/opportunities"
CHECK = "/api/crm/opportunities/duplicate-check"
MERGE = "/api/crm/opportunities/merge"
PERMS = ("crm.opportunity.force_create", "crm.opportunity.merge")


def _merge_body(master: Opportunity, duplicates: list[Opportunity], **overrides):  # noqa: ANN001, ANN202
    body = {
        "master_id": str(master.id),
        "duplicate_ids": [str(row.id) for row in duplicates],
        "confirm": True,
    }
    body.update(overrides)
    return body


def _live_opportunities(session: Session) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(Opportunity).where(Opportunity.deleted_at.is_(None))
        ).scalar_one()
    )


# --- D1: explicit null in field_choices crashed the merge with a 500 ---------


def test_merge_refuses_a_null_amount_choice(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company, stage="discovery", amount_fen=1_000_000)
    duplicate = make_opportunity(session, company, stage="proposal")

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={"expected_first_year_amount_fen": None}),
        headers=headers(permissions=PERMS),
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_FIELD_CHOICES_INVALID"
    assert error["details"]["field"] == "expected_first_year_amount_fen"
    # Nothing was half-applied: the master keeps its amount and the duplicate is alive.
    assert fetch(session, Opportunity, master.id).expected_first_year_amount_fen == 1_000_000
    assert fetch(session, Opportunity, duplicate.id).deleted_at is None


def test_merge_accepts_null_for_an_optional_choice(client: TestClient, session: Session) -> None:
    """Null is a real "clear this field" only where the column is nullable."""
    company = make_company(session)
    master = make_opportunity(session, company, tier="gold", seats=10)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={"membership_tier": None, "seats_needed": None}),
        headers=headers(permissions=PERMS),
    )

    assert response.status_code == 200, response.text
    stored = fetch(session, Opportunity, master.id)
    assert stored.membership_tier is None
    assert stored.seats_needed is None


# --- D2/D3/D8: numbers outside the column range used to be a 500 ------------


def test_create_seats_above_int4_is_a_422_not_a_500(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE,
        json={"company_id": str(company.id), "name": "超大同席位", "seats_needed": 10**12},
        headers=headers(),
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["errors"][0]["field"] == "seats_needed"
    assert _live_opportunities(session) == 0


def test_create_amount_above_int8_is_a_422_not_a_500(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE,
        json={
            "company_id": str(company.id),
            "name": "超大金额",
            "expected_first_year_amount_fen": 10**25,
        },
        headers=headers(),
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _live_opportunities(session) == 0


@pytest.mark.parametrize("field", ["seats_needed", "area_sqm"])
def test_merge_choices_above_int4_are_a_422_not_a_500(
    client: TestClient, session: Session, field: str
) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={field: 10**12}),
        headers=headers(permissions=PERMS),
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_FIELD_CHOICES_INVALID"
    assert error["details"]["max_value"] == 2_147_483_647
    assert fetch(session, Opportunity, duplicate.id).deleted_at is None


def test_merge_amount_choice_at_the_int8_bound_is_accepted(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company)
    duplicate = make_opportunity(session, company)
    bound = 9_223_372_036_854_775_807

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={"expected_first_year_amount_fen": bound}),
        headers=headers(permissions=PERMS),
    )

    assert response.status_code == 200, response.text
    assert fetch(session, Opportunity, master.id).expected_first_year_amount_fen == bound


# --- D4: a blank space_type must mean "not filled in" -----------------------


def test_blank_space_type_on_create_still_collides_on_the_company(
    client: TestClient, session: Session
) -> None:
    """``space_type: ""`` from a form is "unfilled", so the rule compares the company."""
    company = make_company(session)
    existing = make_opportunity(session, company, space_type="private_office", owner="sales-b")

    response = client.post(
        CREATE,
        json={"company_id": str(company.id), "name": "空空间类型", "space_type": ""},
        headers=headers(),
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_OPPORTUNITY_CONFLICT"
    assert error["details"]["conflicts"][0]["id"] == str(existing.id)


def test_blank_space_type_is_stored_as_null(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE,
        json={"company_id": str(company.id), "name": "空空间类型", "space_type": "   "},
        headers=headers(),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["space_type"] is None
    assert fetch(session, Opportunity, uuid.UUID(body["id"])).space_type is None


def test_blank_space_type_in_the_check_compares_the_company_only(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    first = make_opportunity(session, company, name="私享办公", space_type="private_office")
    second = make_opportunity(session, company, name="联合办公", space_type="coworking")

    response = client.post(
        CHECK, json={"company_id": str(company.id), "space_type": ""}, headers=headers()
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["space_type"] is None
    assert {row["id"] for row in body["conflicts"]} == {str(first.id), str(second.id)}


# --- D5: a whitespace-only name is not a name -------------------------------


def test_whitespace_only_name_is_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE, json={"company_id": str(company.id), "name": "   "}, headers=headers()
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["errors"][0]["field"] == "name"
    assert _live_opportunities(session) == 0


def test_name_is_stored_without_surrounding_spaces(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE, json={"company_id": str(company.id), "name": "  新商机  "}, headers=headers()
    )

    assert response.status_code == 201, response.text
    assert response.json()["name"] == "新商机"


# --- D6: concurrent creates must not both pass the conflict check -----------


def test_concurrent_creates_leave_exactly_one_opportunity(engine, session: Session) -> None:  # noqa: ANN001
    """Six salespeople press save at the same instant on the same company."""
    company = make_company(session)
    session.commit()
    statuses: list[int] = []
    lock = threading.Lock()

    def create_as(index: int) -> None:
        with TestClient(app) as thread_client:
            response = thread_client.post(
                CREATE,
                json={
                    "company_id": str(company.id),
                    "name": f"并发商机{index}",
                    "space_type": "private_office",
                },
                headers=headers(user=f"sales-{index}"),
            )
            with lock:
                statuses.append(response.status_code)

    threads = [threading.Thread(target=create_as, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(statuses) == [201] + [409] * 5, statuses
    assert _live_opportunities(session) == 1


# --- D7: schema refusals use the same envelope as business refusals ---------


def test_validation_errors_use_the_business_envelope(client: TestClient) -> None:
    response = client.post(CHECK, json={"space_type": "private_office"}, headers=headers())

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"]["errors"][0]["field"] == "company_id"


def test_a_malformed_identifier_uses_the_business_envelope(client: TestClient) -> None:
    response = client.post(CHECK, json={"company_id": "not-a-uuid"}, headers=headers())

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_merge_choices_are_trimmed_before_they_are_stored(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_opportunity(session, company, space_type="private_office")
    duplicate = make_opportunity(session, company, space_type="private_office")

    response = client.post(
        MERGE,
        json=_merge_body(master, [duplicate], field_choices={"space_type": "  coworking  "}),
        headers=headers(permissions=PERMS),
    )

    assert response.status_code == 200, response.text
    assert fetch(session, Opportunity, master.id).space_type == "coworking"


# --- Boundary: the upper end of 1-5 duplicates must work, not just fail ------


def test_merge_accepts_five_duplicates_and_repoints_every_one(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_opportunity(session, company, name="主记录")
    duplicates = [make_opportunity(session, company, name=f"重复{index}") for index in range(5)]
    notes = [make_interaction(session, row) for row in duplicates]

    response = client.post(
        MERGE, json=_merge_body(master, duplicates), headers=headers(permissions=PERMS)
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repointed"] == {"interactions": 5, "leads": 0}
    assert len(body["merged_ids"]) == 5
    for note in notes:
        assert fetch(session, Interaction, note.id).opportunity_id == master.id
    for row in duplicates:
        absorbed = fetch(session, Opportunity, row.id)
        assert absorbed.deleted_at is not None
        assert absorbed.merged_into_id == master.id


# --- Blank optional text is "not given", not a value -------------------------


def test_blank_owner_falls_back_to_the_caller(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.post(
        CREATE,
        json={"company_id": str(company.id), "name": "空白负责人", "owner_user_id": "   "},
        headers=headers(user="sales-a"),
    )

    assert response.status_code == 201, response.text
    assert response.json()["owner_user_id"] == "sales-a"


# --- Literal rule: the collision is defined by the existing record's stage ---


def test_backfilling_a_closed_opportunity_still_hits_the_conflict(
    client: TestClient, session: Session
) -> None:
    """A new won/lost row does not launder a live collision with another owner."""
    company = make_company(session)
    existing = make_opportunity(session, company, stage="negotiation", owner="sales-b")

    response = client.post(
        CREATE,
        json={
            "company_id": str(company.id),
            "name": "补录已赢单",
            "stage": "won",
            "space_type": "private_office",
        },
        headers=headers(user="sales-a"),
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_OPPORTUNITY_CONFLICT"
    assert error["details"]["conflicts"][0]["id"] == str(existing.id)


def test_a_company_without_open_records_accepts_a_closed_record(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    make_opportunity(session, company, stage="won", owner="sales-b")

    response = client.post(
        CREATE,
        json={
            "company_id": str(company.id),
            "name": "补录输单",
            "stage": "lost",
            "space_type": "private_office",
        },
        headers=headers(user="sales-a"),
    )

    assert response.status_code == 201, response.text
    assert response.json()["win_probability"] == 0
