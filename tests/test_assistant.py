from datetime import date, datetime
from types import SimpleNamespace

from agent.prompts import build_prompt
import backend.api.assistant as assistant
from backend.api.assistant import mask
from backend.db.models import Availability


def test_contacts_are_masked_but_dates_are_kept():
    text = mask("Call +91 98765 43210 or a@b.com on 2027-01-04")
    assert "98765" not in text and "a@b.com" not in text
    assert "2027-01-04" in text


def test_known_names_and_addresses_are_masked():
    text = mask("Tell Maya Srinivasan at 12 Lake View Road", [
        "Maya Srinivasan", "12 Lake View Road",
    ])
    assert "Maya Srinivasan" not in text
    assert "12 Lake View Road" not in text
    assert text.count("[private]") == 2


def test_ticket_results_are_redacted_before_return():
    ticket = SimpleNamespace(
        id=1, token="EMP_1", subject="Route issue for Maya Srinivasan",
        message="Pickup is 12 Lake View Road", priority="HIGH",
        status="OPEN", reply=None,
    )

    result = assistant.as_dict(ticket, ["Maya Srinivasan", "12 Lake View Road"])

    assert "Maya Srinivasan" not in result["subject"]
    assert "12 Lake View Road" not in result["message"]


def test_employee_prompt_has_no_admin_skills():
    prompt = build_prompt("employee")
    assert "employee support" in prompt
    assert "disruption re-optimiser" not in prompt
    assert "{desk}" not in prompt and "{emergency_number}" not in prompt
    assert "112" in prompt and "ShiftRoute transport desk" in prompt


def test_safety_prompt_uses_explicit_restoration_events():
    prompt = build_prompt("night_desk")

    assert "CAB_RESTORED" in prompt and "ESCORT_RESTORED" in prompt
    assert "do not use SYNC to record a restoration" in prompt


def test_snapshot_includes_people_for_roster_screen(monkeypatch):
    employees = [
        (SimpleNamespace(token="EMP_1", area="North", primary_skill="Support"), "GEN"),
        (SimpleNamespace(token="EMP_2", area="South", primary_skill="Engineering"), "NIGHT"),
    ]

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, _query):
            return SimpleNamespace(all=lambda: employees)

        def scalars(self, _query):
            return []

    monkeypatch.setattr(assistant, "SessionLocal", Session)
    monkeypatch.setattr(
        assistant, "load_policy",
        lambda: SimpleNamespace(cab_allowed=lambda _shift, _direction: True),
    )
    monkeypatch.setattr(assistant, "exclusion_reason", lambda *_args: None)
    day = date(2027, 1, 4)

    counts = assistant.snapshot(day, _user=None)
    filtered = assistant.snapshot(day, shift="NIGHT", _user=None)
    area_filtered = assistant.snapshot(day, area=" north ", _user=None)

    assert counts["rostered"] == 2
    assert "counts" in counts
    assert [person["code"] for person in counts["people"]] == ["EMP_1", "EMP_2"]
    assert [person["code"] for person in filtered["people"]] == ["EMP_2"]
    assert [person["code"] for person in area_filtered["people"]] == ["EMP_1"]


def test_status_patch_preserves_omitted_cab_leg():
    current = Availability(token="EMP_1", service_date=date(2027, 1, 4),
                           status="OFFICE", need_pickup=False, need_drop=True)
    body = assistant.StatusPatch(service_date=date(2027, 1, 4), need_pickup=True)

    assert assistant.requested_status(body, current) == ("OFFICE", True, True)


def test_drop_trip_includes_departure_and_home_eta():
    trip = SimpleNamespace(direction="DROP", planned_start=datetime(2027, 1, 4, 22),
                           vehicle_no="CAB_01", cab_type="SEDAN", escorted=True)
    rider = SimpleNamespace(planned_at=datetime(2027, 1, 5, 0, 15), seq=2)

    result = assistant.confirmed_trip(trip, rider, 1)

    assert result["depart_time"] == trip.planned_start
    assert result["home_eta"] == rider.planned_at