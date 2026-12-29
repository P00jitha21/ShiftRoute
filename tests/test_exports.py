from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.exports import audit_csv
from backend.db.models import Base, Employee, PlanRun, Unassigned


def test_audit_export_marks_unassigned_riders_as_failures():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Employee(
            token="E1", ref_hash="hash", gender="M", grade="Associate", team="Ops",
            primary_skill="Voice", other_skills="", eligible_shifts="NIGHT",
            night_consent=True, opt_in=True, declaration_signed=True,
            transport_status="ACTIVE", grade_exception=False, served_area=True,
            area="West", h3_cell="cell"))
        session.add(PlanRun(id=1, service_date=date(2027, 1, 4), run_type="CABS_ONLY",
                            policy_hash="snapshot"))
        session.add(Unassigned(run_id=1, token="E1", direction="PICKUP",
                               reason="NO_CAB"))
        session.flush()

        report = audit_csv(session, 1)

    assert "UNASSIGNED" in report
    assert "rider_assignment,FAIL,PICKUP E1: NO_CAB" in report
    engine.dispose()
