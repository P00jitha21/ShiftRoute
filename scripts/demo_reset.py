"""Return the demo to a clean, published starting state. Keeps user logins."""
import subprocess
import sys

from backend.api.assistant import Ticket
from backend.api.store import Job
from backend.db.session import engine
from backend.domain.clock import demo_day
from backend.optimiser.repair import Disruption


def run(*args):
    subprocess.run([sys.executable, "-m", *args], check=True)


def main():
    if input("This erases all plans and tickets. Type RESET: ") != "RESET":
        raise SystemExit("Cancelled")
    day = demo_day()
    if day is None:
        raise SystemExit("No roster data loaded; run scripts.load_data first.")
    for model in (Disruption, Job, Ticket):
        model.__table__.drop(engine, checkfirst=True)
    run("scripts.load_data", "--reset")
    run("scripts.plan_day", "--date", day, "--publish")
    print(f"Demo ready for {day}. Restart the API before presenting.")


if __name__ == "__main__":
    main()
