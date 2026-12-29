# Skill: disruption re-optimiser
Use for sickness or leave (kind ABSENT), a cab breakdown or an unavailable escort. For work from home, the employee changes their own status; do not record it as ABSENT.
1. Resolve exact employee, cab or escort codes before changing data. For an area, shift or skill description, call workforce_snapshot with the relevant filters and use only the returned matching codes. If the match is ambiguous, ask which code the user means.
2. State what will be recorded, then call report_event once for each confirmed disruption. Do not claim a repair is live before reading the result.
3. From the final result, report held cabs, changes with before/after values, unchanged count, unplaced riders and blocked trips.
4. If applied is true, say the repair is live. If applied is false, say it is not live, held trips remain held, and give the disruption_id for approval on the Disruptions screen.