import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from backend.domain.policy import Policy

OUT = Path(__file__).parent
AREAS = {
    "Velachery": (12.9815, 80.2180), "Tambaram": (12.9249, 80.1000),
    "Porur": (13.0382, 80.1565), "Anna Nagar": (13.0850, 80.2101),
    "Avadi": (13.1147, 80.1018), "Adyar": (13.0012, 80.2565),
    "Medavakkam": (12.9171, 80.1923), "Chromepet": (12.9516, 80.1462),
}
SKILLS = ["Voice", "L2 Tech", "AdOps"]
SHIFTS = ["GEN", "UK", "US1", "US2", "NIGHT", "EARLY"]
WEIGHTS = [1, 2, 3, 3, 3, 1]
START = date(2027, 1, 4)


def build(size: int = 50, seed: int = 29) -> None:
    rng, policy = random.Random(seed), Policy()
    employees, roster, availability = [], [], []
    for i in range(1, size + 1):
        area = rng.choice(list(AREAS))
        lat, lng = AREAS[area]
        gender = "F" if rng.random() < 0.4 else "M"
        shifts: list[str] = []
        while len(shifts) < rng.choice([2, 3]):
            pick = rng.choices(SHIFTS, WEIGHTS)[0]
            if pick not in shifts:
                shifts.append(pick)
        row = {
            "employee_id": f"E{i:04d}", "name": f"Demo Person {i}",
            "phone": f"90000{i:05d}", "address": f"Demo address {i}, {area}",
            "gender": gender,
            "grade": rng.choice(["Associate", "Senior Associate", "Team Lead"]),
            "team": "Ops", "primary_skill": SKILLS[i % 3], "other_skills": "",
            "eligible_shifts": shifts, "night_consent": "yes",
            "transport_opt_in": "yes", "declaration_signed": "yes",
            "transport_status": "ACTIVE", "served_area": "yes", "area": area,
            "home_lat": round(lat + rng.uniform(-0.007, 0.007), 6),
            "home_lng": round(lng + rng.uniform(-0.007, 0.007), 6),
            "pickup_lat": lat, "pickup_lng": lng,
        }
        # Planted cases
        if i == 1:    # isolated woman
            row.update(gender="F", eligible_shifts=["US1"], area="Thiruvallur",
                       home_lat=13.1400, home_lng=79.9100,
                       pickup_lat=13.1400, pickup_lng=79.9100)
        elif i == 2:  # opted out
            row.update(gender="M", eligible_shifts=["US1"], transport_opt_in="no")
        elif i == 3:  # suspended
            row.update(gender="M", eligible_shifts=["US1"], transport_status="SUSPENDED")
        elif i == 4:  # no night consent
            row.update(gender="F", eligible_shifts=["NIGHT", "GEN"], night_consent="no")
        elif i == 5:  # outside served area
            row.update(gender="M", eligible_shifts=["US1"], served_area="no")
        elif i == 6:
            row.update(gender="O")

        allowed = [s for s in row["eligible_shifts"]
                   if row["night_consent"] == "yes"
                   or not policy.is_protected(row["gender"])
                   or not policy.needs_consent(s)]
        offs = set(rng.sample(range(7), 2))
        for week in range(2):
            for day in range(7):
                on = START + timedelta(days=week * 7 + day)
                status = "WEEK_OFF" if day in offs else rng.choices(
                    ["OFFICE", "WFH", "LEAVE"], [90, 6, 4])[0]
                if i <= 6 and on == START:
                    status = "OFFICE"
                roster.append({"employee_id": row["employee_id"],
                               "service_date": on.isoformat(), "shift_code": allowed[0]})
                availability.append({"employee_id": row["employee_id"],
                                     "service_date": on.isoformat(), "status": status})
        row["eligible_shifts"] = ";".join(row["eligible_shifts"])
        employees.append(row)

    for name, rows in (("employees", employees), ("roster", roster),
                       ("availability", availability)):
        pd.DataFrame(rows).to_csv(OUT / f"{name}.csv", index=False)
    print(f"Wrote {size} employees to {OUT}")


if __name__ == "__main__":
    build()