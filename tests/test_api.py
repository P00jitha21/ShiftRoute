from datetime import date

from backend.api.security import hash_password, verify_password
from backend.db.models import Availability, Employee
from backend.domain.context import load_policy
from backend.domain.eligibility import exclusion_reason
from backend.domain.policy import PICKUP


def test_password_hashing():
    stored = hash_password("secret123")
    assert verify_password("secret123", stored)
    assert not verify_password("wrong", stored)


def test_status_values_match_eligibility_rules():
    emp = Employee(token="T", gender="M", grade="Associate", opt_in=True,
                   declaration_signed=True, transport_status="ACTIVE",
                   grade_exception=False, served_area=True, night_consent=True)

    def reason(status, need):
        avail = Availability(token="T", service_date=date(2027, 1, 4), status=status,
                             need_pickup=need, need_drop=need)
        return exclusion_reason(emp, avail, "NIGHT", PICKUP, load_policy())

    assert reason("OFFICE", True) is None
    assert reason("WFH", False) is not None
    assert reason("ON_LEAVE", False) is not None

