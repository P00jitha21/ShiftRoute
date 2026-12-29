"""Create or reset demo logins. Passwords are shown once."""
import argparse
import secrets
from datetime import datetime
from pathlib import Path

import pandas as pd

from sqlalchemy import select

from backend.api.security import hash_password
from backend.api.store import UserAccount, create_api_tables
from backend.db.models import Employee
from backend.db.session import SessionLocal
from backend.settings import settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--employee-limit", type=int,
                        default=settings()["accounts"]["employee_account_limit"])
    args = parser.parse_args()
    if args.employee_limit < 0:
        parser.error("--employee-limit must be zero or greater")

    create_api_tables()
    with SessionLocal() as session:
        tokens = session.scalars(select(Employee.token).order_by(Employee.token)
                                 .limit(args.employee_limit))
        accounts = [("admin", "admin", None), ("nightdesk", "night_desk", None)]
        accounts += [(t.lower(), "employee", t) for t in tokens]
        credential_rows = []
        for username, role, emp_token in accounts:
            password = secrets.token_urlsafe(9)
            session.merge(UserAccount(username=username, role=role, emp_token=emp_token,
                                      password_hash=hash_password(password)))
            credential_rows.append({
                "username": username,
                "password": password,
                "role": role,
                "employee_code": emp_token or "",
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
        session.commit()
    workbook = Path(__file__).resolve().parents[1] / "data" / "user_credentials.xlsx"
    workbook.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(credential_rows, columns=[
        "username", "password", "role", "employee_code", "updated_at"
    ]).to_excel(workbook, index=False, sheet_name="Credentials")
    print(f"Created {len(credential_rows)} users. Credentials written to {workbook}")


if __name__ == "__main__":
    main()