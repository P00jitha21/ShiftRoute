import { useEffect, useState } from "react";
import { api } from "./api.js";
import { Button, Card, Table, useLoad, useUI } from "./ui.jsx";

function displayTime(value) {
  if (typeof value !== "string" || !value) return "Time not available";
  const date = value.slice(0, 10);
  const time = value.slice(11, 16);
  return time.length === 5 ? `${date} · ${time}` : value;
}

export function MyCab({ day }) {
  const [trips] = useLoad(() => api(`/assistant/me/trips?service_date=${day}`), [day]);
  const [status] = useLoad(() => api(`/me/status?service_date=${day}`), [day]);
  if (!trips) return <p>Loading...</p>;
  if (!trips.length) return (
    <Card title="My cab">
      <p><strong>Status:</strong> {status?.status?.replaceAll("_", " ") || "Office"}</p>
      <p>No confirmed cab assignment is available for {day}. Check your status, then contact the transport desk if you are marked OFFICE and need travel.</p>
    </Card>);
  return trips.map((t) => {
    const pickup = t.direction === "PICKUP";
    const title = pickup ? "Pickup" : "Drop";
    if (t.status !== "CONFIRMED") {
      const held = t.status === "ON_HOLD";
      return (
        <Card key={t.direction} title={title}>
          <p>
            <span className="chip bad">{held ? "Trip on hold" : "No cab assignment"}</span>{" "}
            Contact the transport desk before you travel.
          </p>
        </Card>
      );
    }

    return (
      <Card key={t.direction} title={title}>
        <div className="muted">{pickup ? "Pickup time" : "Vehicle departure"}</div>
        <div className="big">{displayTime(pickup ? t.time : (t.depart_time || t.departs_at))}</div>
        {!pickup && <p><strong>Home ETA:</strong> {displayTime(t.home_eta)}</p>}
        <p>
          {t.cab_type || "Vehicle type unavailable"}
          {t.cab ? ` · Vehicle ${t.cab}` : ""}
          {Number.isInteger(t.stop_number) ? ` · Stop ${t.stop_number}` : ""}
        </p>
        {Number.isInteger(t.co_riders) && t.co_riders > 0 && (
          <p className="muted">
            {t.co_riders} other {t.co_riders === 1 ? "rider" : "riders"}; names are not available.
          </p>
        )}
        {t.escort && <span className="chip">Escort on board</span>}
      </Card>
    );
  });
}

export function MyStatus({ day }) {
  const { notify } = useUI();
  const [saved, reload] = useLoad(() => api(`/me/status?service_date=${day}`), [day]);
  const [form, setForm] = useState(null);

  useEffect(() => {
    if (saved) {
      setForm({
        status: saved.status,
        need_pickup: saved.need_pickup,
        need_drop: saved.need_drop,
      });
    }
  }, [saved]);

  const save = (status) => async () => {
    if (!saved || !form) return;
    const changes = { service_date: day };
    const nextStatus = status || form.status;
    if (nextStatus !== saved.status) changes.status = nextStatus;
    if (form.need_pickup !== saved.need_pickup) changes.need_pickup = form.need_pickup;
    if (form.need_drop !== saved.need_drop) changes.need_drop = form.need_drop;
    if (Object.keys(changes).length === 1) {
      notify("No changes to save.");
      return;
    }
    const data = await api("/me/status", "PATCH", changes);
    notify(`Saved. ${data.note}`);
    reload();
  };
  if (!saved || !form) return <p>Loading status...</p>;

  return (
    <Card title={`My status for ${day}`}>
      <p className="muted">The server applies the applicable change cutoff and will confirm whether your update is allowed.</p>
      {["need_pickup", "need_drop"].map((key) => (
        <label key={key}>
          <input type="checkbox" checked={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.checked })} />
          {key === "need_pickup" ? " Pickup " : " Drop "}
        </label>))}
      <div className="row">
        <Button onClick={save("OFFICE")}>Coming to office</Button>
        <Button onClick={save("WFH")}>Work from home</Button>
        <Button onClick={save("ON_LEAVE")}>On leave</Button>
      </div>
      <p className="muted">Current status: {form.status.replaceAll("_", " ")}</p>
    </Card>
  );
}

export function Help() {
  const empty = { subject: "", message: "", priority: "NORMAL" };
  const [form, setForm] = useState(empty);
  const [errors, setErrors] = useState({});
  const [tickets, reload] = useLoad(() => api("/tickets/mine"), []);
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const send = async () => {
    const nextErrors = {};
    if (form.subject.trim().length < 3) nextErrors.subject = "Subject must be at least 3 characters.";
    if (form.message.trim().length < 3) nextErrors.message = "Describe the issue in at least 3 characters.";
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length) return;
    await api("/tickets", "POST", form);
    setForm(empty);
    setErrors({});
    reload();
  };
  return (
    <>
      <Card title="Get help">
        <p className="muted">In an emergency, contact local emergency services first.</p>
        <div className="stack">
          <input placeholder="Subject" maxLength={120} value={form.subject} onChange={set("subject")} />
          {errors.subject && <small className="chip bad">{errors.subject}</small>}
          <textarea placeholder="What happened?" maxLength={1000} rows={3} value={form.message} onChange={set("message")} />
          {errors.message && <small className="chip bad">{errors.message}</small>}
          <select value={form.priority} onChange={set("priority")}>
            <option value="NORMAL">Normal</option>
            <option value="HIGH">Urgent</option>
          </select>
          <Button onClick={send} disabled={form.subject.length < 3 || form.message.length < 3}>Send</Button>
        </div>
      </Card>
      <Card title="My tickets">
        <Table columns={["No.", "Subject", "Status", "Reply"]}
          rows={(tickets || []).map((t) => [t.id, t.subject, t.status, t.reply || ""])} />
      </Card>
    </>
  );
}