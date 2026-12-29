import { useEffect, useRef, useState } from "react";
import L from "leaflet";
import { api, download, runJob } from "./api.js";
import { Button, Card, Table, useLoad, useUI } from "./ui.jsx";

const ROUTE_COLORS = [
  "#365f91", "#a05a45", "#4d7b69", "#82649a", "#9a783b",
  "#4f7f8a", "#9b5b79", "#68794b", "#6d6a9a", "#9a6745",
];
const colour = (id) => ROUTE_COLORS[Math.abs(Number(id)) % ROUTE_COLORS.length];

const STAGE_LABELS = { FILTERING: "filtering demand", ROUTING: "solving routes",
  SAFETY_CHECK: "safety check", ROSTERING: "optimising roster", COMPARING: "comparing plans" };

function PlanMap({ data, selected, onSelect }) {
  const node = useRef(null);
  useEffect(() => {
    const map = L.map(node.current).setView(data.office, 11);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { attribution: "© OpenStreetMap contributors" }).addTo(map);
    const layers = L.featureGroup();
    L.circleMarker(data.office, { radius: 10, color: "#111" }).bindTooltip("Office").addTo(layers);
    data.trips.filter((t) => !selected || t.id === selected).forEach((trip) => {
      const stops = trip.points.map((p) => [p.lat, p.lng]);
      const path = trip.direction === "PICKUP" ? [...stops, data.office] : [data.office, ...stops];
      L.polyline(path, { color: colour(trip.id), weight: 4, opacity: 0.8 })
        .on("click", () => onSelect(trip.id)).addTo(layers);
      trip.points.forEach((p) => L.circleMarker([p.lat, p.lng], { radius: 6, color: colour(trip.id) })
        .bindTooltip(p.code).addTo(layers));
    });
    layers.addTo(map);
    if (data.trips.some((trip) => !selected || trip.id === selected)) {
      map.fitBounds(layers.getBounds().pad(0.12), { padding: [24, 24], maxZoom: 12 });
    }
    return () => map.remove();
  }, [data, selected]);
  return <div className="map" ref={node} />;
}

function TripCard({ trip, selected, onSelect }) {
  const start = String(trip.start || "").slice(11, 16);
  const end = String(trip.end || "").slice(11, 16);
  return (
    <div className={trip.id === selected ? "card pick on" : "card pick"} onClick={() => onSelect(trip.id)}>
      <strong style={{ color: colour(trip.id) }}>{trip.cab} · {trip.direction}</strong>
      <div>
        <span className={trip.verdict === "DISPATCH_BLOCKED" ? "chip bad" : "chip"}>{trip.verdict}</span>
        {trip.cab_type && <span className="chip">{trip.cab_type}</span>}
        {trip.escorted && <span className="chip">Escort{trip.escort ? ` ${trip.escort}` : ""}</span>}
      </div>
      <div className="muted">{start} → {end} · {trip.stops} stop{trip.stops === 1 ? "" : "s"} ·
        {" "}{trip.km} km · Rs.{Math.round(trip.cost)}</div>
      <ol>{trip.riders.map((r) => <li key={r.code}>{r.code} at {String(r.at).slice(11, 16)}</li>)}</ol>
    </div>);
}

function PlanDetail({ run, isAdmin, onPublished }) {
  const { notify, confirm } = useUI();
  const [selected, setSelected] = useState(null);
  const [data] = useLoad(async () => ({
    plan: await api(`/plans/${run.id}`),
    map: await api(`/web/plans/${run.id}/map`),
  }), [run.id, run.status]);
  if (!data) return <p>Loading plan...</p>;

  const publish = async () => {
    if (!(await confirm(`Publish plan ${run.id}? Blocked trips will be held.`))) return;
    await api(`/plans/${run.id}/publish`, "POST");
    notify("Plan published.");
    onPublished();
  };

  return (
    <Card title={`Plan ${run.id}`} actions={<>
      {isAdmin && run.status === "DRAFT" && run.type !== "REPAIR" && <Button onClick={publish}>Approve and publish</Button>}
      <Button onClick={() => download(`/exports/${run.id}/manifest.csv`, `manifest_${run.id}.csv`)}>Manifest</Button>
      <Button onClick={() => download(`/exports/${run.id}/audit.csv`, `audit_${run.id}.csv`)}>Audit</Button>
      {selected && <button onClick={() => setSelected(null)}>Show all routes</button>}
    </>}>
      <p><strong>{data.plan.riders_served_pct}%</strong> of riders served · {data.plan.unassigned.length} unassigned
        {data.plan.distance_source ? ` · distances: ${data.plan.distance_source}` : ""}</p>
      <p className="muted">Map points are approximate neighbourhoods, joined by straight lines.</p>
      <PlanMap data={data.map} selected={selected} onSelect={setSelected} />
      <div className="grid">{data.plan.trips.map((t) => (
        <TripCard key={t.id} trip={t} selected={selected} onSelect={setSelected} />))}
      </div>
      <h4>Unassigned riders</h4>
      <Table columns={["Employee", "Direction", "Reason"]}
        rows={data.plan.unassigned.map((u) => [u.code, u.direction, u.reason])} />
    </Card>
  );
}

export default function Plans({ day, isAdmin }) {
  const [plans, reload] = useLoad(async () => {
    const [all, config] = await Promise.all([api("/plans"), api("/web/config")]);
    return { all, today: config.today };
  }, []);
  const [openId, setOpenId] = useState(null);
  const [jobStatus, setJobStatus] = useState("");
  const all = plans?.all || [];
  const today = plans?.today || day;
  const past = all.filter((run) => run.service_date < today);
  const present = all.filter((run) => run.service_date === today);
  const future = all.filter((run) => run.service_date > today).reverse();
  const open = all.find((run) => run.id === openId);
  const create = async () => {
    setJobStatus("QUEUED");
    try {
      const { result } = await runJob("PLAN", day, (status, stage) =>
        setJobStatus(stage ? `${status} · ${STAGE_LABELS[stage] || stage}` : status));
      setOpenId(result.run_id);
      reload();
    } finally {
      setJobStatus("");
    }
  };
  const columns = ["Date", "Plan", "Type", "Status", "Distances", ""];
  const row = (run) => [
    run.service_date, run.id, run.type, run.status, run.distance_source || "estimate",
    <button key={run.id} onClick={() => setOpenId(run.id)}>Open</button>,
  ];
  return (
    <>
      <Card title="Past plans">
        {plans ? past.length
          ? <Table columns={columns} rows={past.map(row)} />
          : <p className="muted">No past plans yet.</p>
          : <p className="muted">Loading plans...</p>}
      </Card>
      <Card title={`Today · ${today}`}
        actions={isAdmin && <Button onClick={create}>Create cab plan for {day}</Button>}>
        {plans && (present.length
          ? <Table columns={columns} rows={present.map(row)} />
          : <p className="muted">No plan for today yet.</p>)}
        {jobStatus && <p className="muted" role="status">Plan job {jobStatus.toLowerCase()}.</p>}
      </Card>
      <Card title="Future plans">
        {plans && (future.length
          ? <Table columns={columns} rows={future.map(row)} />
          : <p className="muted">No future plans yet.</p>)}
      </Card>
      {open && <PlanDetail key={open.id} run={open} isAdmin={isAdmin} onPublished={reload} />}
    </>
  );
}
