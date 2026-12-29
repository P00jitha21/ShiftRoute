import { useEffect, useState } from "react";
import { api, download, runJob } from "./api.js";
import { Button, Card, Kpis, Table, useLoad, useUI } from "./ui.jsx";

function DashStat({ label, value }) {
  return (
    <div className="card">
      <div className="muted">{label}</div>
      <div className="big">{value ?? "-"}</div>
    </div>);
}

export function Dashboard({ day }) {
  const [data, reload] = useLoad(() => api(`/ops/dashboard?service_date=${day}`), [day]);
  const [status, setStatus] = useState("");
  const compare = data?.latest_compare;

  const compareNow = async () => {
    setStatus("QUEUED");
    try {
      await runJob("COMPARE", day, (state, stage) => setStatus(stage || state));
      reload();
    } finally {
      setStatus("");
    }
  };

  if (!data) return <p>Loading dashboard...</p>;
  return (
    <>
      <Card title={`Operations dashboard · ${day}`} actions={
        <Button onClick={compareNow}>Compare plans</Button>}>
        {data.published ? <div className="grid">
          <DashStat label="Cabs used" value={data.kpis?.vehicles} />
          <DashStat label="Trips" value={data.trips} />
          <DashStat label="Km" value={data.kpis?.total_km} />
          <DashStat label="Cost (Rs.)" value={data.kpis?.total_cost?.toLocaleString()} />
          <DashStat label="Seat use %" value={data.kpis?.seat_use_pct} />
          <DashStat label="Escort trips" value={data.kpis?.escort_trips} />
          <DashStat label="Held / blocked" value={`${data.held_trips} / ${data.blocked_trips}`} />
          <DashStat label="Riders served %" value={data.kpis?.riders_served_pct} />
          <DashStat label="Open tickets" value={data.open_tickets} />
          <DashStat label="Distance source" value={data.distance_source || "estimate"} />
        </div> : <p className="muted">No published plan for {day}. Create one on the Cab plans screen.</p>}
        {status && <p className="muted" role="status">Compare job {status.toLowerCase()}...</p>}
      </Card>
      {compare && (
        <Card title="Manual vs optimised (latest comparison)">
          {!compare.riders_comparable && (
            <p className="muted">The plans carried different numbers of riders, so their totals
              are not directly comparable. Cost per rider is shown for both.</p>)}
          <Kpis before={compare.manual} after={compare.optimised} labels={["Manual", "Optimised"]} />
          <h4>With {compare.shift_changes} proposed shift changes (needs approval)</h4>
          <Kpis before={compare.manual} after={compare.with_roster} labels={["Manual", "Roster + cabs"]} />
          {compare.manual_unplaced?.length > 0 && (
            <p className="muted">Manual plan left {compare.manual_unplaced.length} riders without a cab.</p>)}
        </Card>)}
    </>
  );
}

export function Roster({ day, isAdmin }) {
  const { notify, confirm } = useUI();
  const [timeline] = useLoad(() => api("/ops/roster-dates"), []);
  const [view, setView] = useState(day);
  const [note, setNote] = useState("");
  const [data, reload] = useLoad(() => api(`/ops/snapshot?service_date=${view}`), [view]);
  const [shift, setShift] = useState("ALL");
  const [job, setJob] = useState(null);
  const people = data?.people || [];
  const shifts = ["ALL", ...new Set(people.map((p) => p.shift))];
  const changes = job ? Object.entries(job.result.changes) : [];
  const dates = timeline?.dates || [];
  const today = timeline?.today || day;
  const past = dates.filter((item) => item.service_date < today);
  const latestPast = past[0];
  const todayDate = dates.find((item) => item.service_date === today)
    || { service_date: today, employees: 0 };
  const future = dates.filter((item) => item.service_date > today).reverse();
  const [manualDate, setManualDate] = useState(day);

  useEffect(() => {
    if (!manualDate) setManualDate(day);
  }, [day, manualDate]);

  useEffect(() => {
    if (!timeline || !data || view !== day || data.rostered !== 0 || !latestPast) return;
    setView(latestPast.service_date);
    setNote(`No roster for ${day}. Showing the most recent past roster (${latestPast.service_date}).`);
  }, [timeline, data, view, day, latestPast]);

  const pickDate = (serviceDate) => {
    setView(serviceDate);
    setShift("ALL");
    setNote("");
  };
  const dateChip = (item, label) => (
    <button key={item.service_date}
      className={item.service_date === view ? "chip on" : "chip"}
      onClick={() => pickDate(item.service_date)}>
      {label || item.service_date} · {item.employees} rostered
    </button>
  );

  const apply = async () => {
    if (!(await confirm(`Change shifts for ${changes.length} employees for this day?`))) return;
    await api(`/jobs/${job.id}/apply`, "POST");
    setJob(null);
    reload();
    notify("Roster updated. Create a new cab plan.");
  };

  return (
    <>
      {isAdmin && (
        <Card title="Optimise shifts" actions={<>
          <Button onClick={async () => setJob(await runJob("OPTIMISE", view))}>Propose better shifts</Button>
          <Button onClick={() => download(`/exports/roster.xlsx?week_start=${view}`, "roster.xlsx")}>Download week</Button>
        </>}>
          {job && <>
            <Kpis before={job.result.before} after={job.result.after} labels={["Current", "Proposed"]} />
            <Table columns={["Employee", "New shift"]} rows={changes} />
            {changes.length > 0 && <Button onClick={apply}>Apply to this day</Button>}
          </>}
        </Card>)}
      <Card title="Roster timeline">
        <div className="row">
          <label className="row">
            <span className="muted">Choose date</span>
            <input type="date" value={manualDate}
              onChange={(e) => {
                setManualDate(e.target.value);
                if (e.target.value) pickDate(e.target.value);
              }} />
          </label>
          {past.length > 0 && <span className="muted">Past:</span>}
          {past.map((item) => dateChip(item))}
          {dateChip(todayDate, `Today ${todayDate.service_date}`)}
          {future.length > 0 && <span className="muted">Future:</span>}
          {future.map((item) => dateChip(item))}
        </div>
        {note && <p className="muted">{note}</p>}
      </Card>
      <Card title={`Roster for ${view} (${data ? data.rostered : "loading"})`}>
        <div className="row">{shifts.map((s) => (
          <button key={s} className={s === shift ? "chip on" : "chip"} onClick={() => setShift(s)}>{s}</button>))}
        </div>
        <Table search columns={["Code", "Shift", "Skill", "Area", "Status", "Pickup", "Drop", "Vehicle", "Cab type", "Cost (Rs.)"]}
          rows={people.filter((p) => shift === "ALL" || p.shift === shift)
            .map((p) => [p.code, p.shift, p.skill, p.area, p.status, p.PICKUP, p.DROP,
              p.vehicle || "Not assigned", p.cab_type || "-", p.cost ?? "-"])} />
      </Card>
    </>
  );
}

export function Disruptions({ day }) {
  const { notify, confirm } = useUI();
  const [kind, setKind] = useState("SYNC");
  const [ref, setRef] = useState("");
  const [proposal, setProposal] = useState(null);
  const [cabType, setCabType] = useState("");
  useLoad(async () => {
    const [pending] = await api(`/disruptions?service_date=${day}`);
    if (pending) setProposal({ ...pending, applied: false });
    return true;
  }, []);
  const [options] = useLoad(async () => {
    const snapshot = await api(`/ops/snapshot?service_date=${day}`);
    const runs = await api(`/plans?service_date=${day}`);
    const live = runs.find((r) => r.status === "PUBLISHED");
    const plan = live ? await api(`/plans/${live.id}`) : { trips: [] };
    return {
      ABSENT: snapshot.people.map((p) => p.code),
      CAB_BREAKDOWN: [...new Set(plan.trips.map((t) => t.cab).filter(Boolean))],
      CAB_TYPES: [...new Set(plan.trips.map((t) => t.cab_type).filter(Boolean))],
      CAB_TRIPS: plan.trips,
      ESCORT_UNAVAILABLE: (await api("/web/config")).escorts,
    };
  }, []);

  const report = async () => {
    if (!(await confirm("Record this event? Unsafe trips are held at once."))) return;
    setProposal(await api("/disruptions", "POST", { service_date: day, kind, ref }));
  };
  const approve = async () => {
    await api(`/disruptions/${proposal.disruption_id}/apply`, "POST");
    setProposal({ ...proposal, applied: true });
    notify("Repair published.");
  };

  return (
    <>
      <Card title="Report a disruption">
        <div className="row">
          <select value={kind} onChange={(e) => { setKind(e.target.value); setRef(""); setCabType(""); }}>
            {["SYNC", "ABSENT", "CAB_BREAKDOWN", "ESCORT_UNAVAILABLE"].map((k) => (
              <option key={k} value={k}>{k.replaceAll("_", " ")}</option>))}
          </select>
          {kind === "CAB_BREAKDOWN" && (
            <select value={cabType} onChange={(e) => { setCabType(e.target.value); setRef(""); }}>
              <option value="">Choose vehicle type</option>
              {(options?.CAB_TYPES || []).map((type) => <option key={type}>{type}</option>)}
            </select>)}
          {kind !== "SYNC" && (
            <select value={ref} onChange={(e) => setRef(e.target.value)}>
              <option value="">Choose...</option>
              {kind === "CAB_BREAKDOWN"
                ? (options?.CAB_TRIPS || []).filter((trip) => !cabType || trip.cab_type === cabType)
                  .map((trip) => trip.cab).filter(Boolean).filter((cab, i, list) => list.indexOf(cab) === i)
                  .map((cab) => <option key={cab}>{cab}</option>)
                : (options?.[kind] || []).map((o) => <option key={o}>{o}</option>)}
            </select>)}
          <Button onClick={report}
            disabled={kind !== "SYNC" && (!ref || (kind === "CAB_BREAKDOWN" && !cabType))}>
            Record and re-plan
          </Button>
        </div>
      </Card>
      {proposal && (
        <Card title={`Proposal ${proposal.disruption_id}`}
          actions={!proposal.applied && <Button onClick={approve}>Approve repair</Button>}>
          <p>{proposal.applied ? "Published." : "Held instantly; the repair goes live on approval."} Unchanged: {proposal.unchanged}. Blocked trips: {proposal.blocked_trips}.</p>
          <Table columns={["Rider", "Before", "After"]}
            rows={Object.entries(proposal.changes).map(([k, c]) => [k, c.before || "none", c.after || "none"])} />
          <Table columns={["Unplaced"]} rows={proposal.unplaced.map((u) => [u])} />
        </Card>)}
    </>
  );
}

function Reply({ ticket, onDone }) {
  const [reply, setReply] = useState("");
  const resolve = async () => {
    await api(`/tickets/${ticket.id}/resolve`, "POST", { reply });
    onDone();
  };
  return (
    <div className="row">
      <input value={reply} placeholder="Reply" onChange={(e) => setReply(e.target.value)} />
      <Button onClick={resolve} disabled={reply.length < 2}>Resolve</Button>
    </div>
  );
}

export function Tickets() {
  const [tickets, reload] = useLoad(() => api("/tickets"), []);
  return (
    <Card title="Open tickets" actions={<button onClick={reload}>Refresh</button>}>
      {(tickets || []).map((t) => (
        <div className="item" key={t.id}>
          <strong>#{t.id} {t.subject}</strong> <span className="chip">{t.priority}</span> {t.code}
          <p>{t.message}</p>
          <Reply ticket={t} onDone={reload} />
        </div>))}
      {tickets && !tickets.length && <p className="muted">No open tickets.</p>}
    </Card>
  );
}