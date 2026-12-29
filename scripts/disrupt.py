"""Report a disruption or approve a proposed repair from the command line."""
import argparse
import json
from datetime import date

from backend.optimiser.repair import apply, propose


def main():
    parser = argparse.ArgumentParser()
    from backend.domain.clock import demo_day
    parser.add_argument("--date", type=date.fromisoformat,
                        default=date.fromisoformat(demo_day() or str(date.today())))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--absent")
    group.add_argument("--cab")
    group.add_argument("--escort")
    group.add_argument("--apply", type=int)
    args = parser.parse_args()

    if args.apply:
        result = apply(args.apply, "cli-admin")
    elif args.absent:
        result = propose(args.date, "ABSENT", args.absent, "cli-admin")
    elif args.cab:
        result = propose(args.date, "CAB_BREAKDOWN", args.cab, "cli-admin")
    elif args.escort:
        result = propose(args.date, "ESCORT_UNAVAILABLE", args.escort, "cli-admin")
    else:
        result = propose(args.date, "SYNC", "", "cli-admin")
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()