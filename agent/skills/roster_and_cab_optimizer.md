# Skill: roster and cab optimiser
Use for "plan <date>" (kind PLAN), "compare with manual" (COMPARE) or "better shifts", "reduce cabs" (OPTIMISE).
1. Call start_job once with the matching kind. Never start a second job for the same request.
2. Call job_status once. It waits briefly for the job; if the returned status is still QUEUED or RUNNING, give the job number and status, then stop.
3. PLAN: call plan_summary with the run_id. Use the summary; ask for full plan_details only when the user names a trip. Report trips, escorted trips, unassigned riders with reasons, and every trip whose verdict is DISPATCH_BLOCKED.

   WEEK: a headcount weekly roster. Report assignments per day, shortfalls (required vs assigned by skill), that the week needs approval, and that the roster replaces the whole week when applied.
4. COMPARE: report manual, optimised and with_roster. OPTIMISE: report before and after. For each give vehicles, trips, total_km, total_cost, escort_trips, seat_use_pct, riders_carried, unplaced, blocked_trips and violations, only where returned. If riders_carried differs between plans, say first that their totals are not directly comparable. If any figure got worse, say so. State shift_changes and that they need approval.
5. A draft is not live. Tell the user to review and publish or apply it on the Cab plans or Roster screen.