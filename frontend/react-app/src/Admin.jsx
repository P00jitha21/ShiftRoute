import { useEffect, useState } from "react";
import { api, runJob, upload } from "./api.js";
import { Button, Card, Table, useLoad, useUI } from "./ui.jsx";

/* Shared pieces --------------------------------------------------------- */

function SidePanel({ title, open, onClose, children }) {
  if (!open) return null;
  return (
    <div className="overlay">
      <div className="card modal wide">
        <div className="row between">
          <h3>{title}</h3>
          <button className="ghost" onClick={onClose}>Close</button>
        </div>
        {children}
      </div>
    </div>
  );
}

function Field({ label, value, onChange, type = "text", options }) {
  return (
    <label className="stack">
      <span className="muted">{label}</span>
      {options
        ? <select value={value} onChange={(e) => onChange(e.target.value)}>
            {options.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        : <input type={type} value={value ?? ""} onChange={(e) => onChange(
            type === "checkbox" ? e.target.checked : e.target.value)} />}
    </label>
  );
}

/* Employees screen ------------------------------------------------------- */

const EMPTY_EMPLOYEE = {
  employee_id: "", name: "", phone: "", address: "", gender: "F",
  grade: "Associate", team: "", primary_skill: "", other_skills: "",
  eligible_shifts: "", night_consent: false, transport_opt_in: true,
  declaration_signed: true, transport_status: "ACTIVE", served_area: true,
  area: "", home_lat: 13.1, home_lng: 80.15, pickup_lat: 13.1, pickup_lng: 80.15,
};

export function Employees() {
  const { notify, confirm } = useUI();
  const [data, reload] = useLoad(() => api("/admin/employees"), []);
  const [query, setQuery] = useState("");
  const [form, setForm] = useState(null);
  const [editToken, setEditToken] = useState(null);
  const [formError, setFormError] = useState("");
  const people = (data?.employees || []).filter((p) =>
    !query || Object.values(p).join(" ").toLowerCase().includes(query.toLowerCase()));

  const create = async () => {
    const required = ["employee_id", "name", "phone", "address", "team", "primary_skill", "area"];
    const missing = required.filter((key) => !String(form[key] || "").trim());
    if (missing.length) {
      setFormError(`Please complete: ${missing.join(", ").replaceAll("_", " ")}.`);
      return;
    }
    setFormError("");
    const body = {
      ...form,
      eligible_shifts: form.eligible_shifts.split(/[;|]/).map((s) => s.trim().toUpperCase()).filter(Boolean),
      night_consent: String(form.night_consent),
      transport_opt_in: String(form.transport_opt_in),
      declaration_signed: String(form.declaration_signed),
      served_area: String(form.served_area),
      home_lat: Number(form.home_lat), home_lng: Number(form.home_lng),
      pickup_lat: Number(form.pickup_lat), pickup_lng: Number(form.pickup_lng),
    };
    const result = await api("/admin/employees", "POST", body);
    notify(`Added ${result.token}.`);
    setForm(null);
    reload();
  };

  const save = async () => {
    const changes = {};
    for (const key of ["grade", "team", "primary_skill", "other_skills", "area",
      "gender", "transport_status"]) {
      if (form[key] !== undefined && form[key] !== "") changes[key] = form[key];
    }
    if (typeof form.eligible_shifts === "string" && form.eligible_shifts) {
      changes.eligible_shifts = form.eligible_shifts.split(/[;|]/).map((s) => s.trim().toUpperCase()).filter(Boolean);
    }
    for (const key of ["night_consent", "opt_in", "declaration_signed",
      "served_area", "grade_exception"]) {
      if (typeof form[key] === "boolean") changes[key] = form[key];
    }
    if (form.name) changes.name = form.name;
    if (form.phone) changes.phone = form.phone;
    if (form.address) changes.address = form.address;
    const result = await api(`/admin/employees/${editToken}`, "PATCH", changes);
    notify(`Saved. ${result.rechecked?.length
      ? `Re-checked plans: ${result.rechecked.join(", ")}.` : ""}`);
    setForm(null);
    setEditToken(null);
    reload();
  };

  const deactivate = async (person) => {
    if (!(await confirm(`Deactivate ${person.code}? Their history stays; they stop being planned.`))) return;
    const result = await api(`/admin/employees/${person.code}/deactivate`, "POST");
    notify(`Deactivated. ${result.rechecked?.length
      ? `Held trips re-checked: ${result.rechecked.join(", ")}.` : ""}`);
    reload();
  };

  const activate = async (person) => {
    await api(`/admin/employees/${person.code}/activate`, "POST");
    notify("Activated.");
    reload();
  };

  return (
    <>
      <Card title="Employees" actions={
        <Button onClick={() => { setForm({ ...EMPTY_EMPLOYEE }); setEditToken(null); }}>Add employee</Button>}>
        <input placeholder="Search by code, name, area, skill..." value={query}
          onChange={(e) => setQuery(e.target.value)} />
        <Table search columns={["Code", "Name", "Team", "Skill", "Area", "Shifts", "Status", "Active", ""]} rows={
          people.map((p) => [p.code, p.name, p.team, p.skill, p.area,
            p.eligible_shifts.join(";"), p.transport_status, p.active ? "yes" : "no",
            <span key={p.code} className="row">
              <button onClick={() => { setForm({ ...p, eligible_shifts: p.eligible_shifts.join(";") }); setEditToken(p.code); }}>Edit</button>
              {p.active
                ? <button className="ghost" onClick={() => deactivate(p)}>Deactivate</button>
                : <button onClick={() => activate(p)}>Activate</button>}
            </span>])} />
      </Card>
      <SidePanel title={editToken ? `Edit ${editToken}` : "Add employee"}
        open={form !== null} onClose={() => { setForm(null); setEditToken(null); }}>
        {form && (
          <div className="stack">
            {formError && <p className="chip bad" role="alert">{formError}</p>}
            {!editToken && <Field label="Employee ID" value={form.employee_id}
              onChange={(v) => setForm({ ...form, employee_id: v })} />}
            <Field label="Name" value={form.name} onChange={(v) => setForm({ ...form, name: v })} />
            <Field label="Phone" value={form.phone} onChange={(v) => setForm({ ...form, phone: v })} />
            <Field label="Address" value={form.address} onChange={(v) => setForm({ ...form, address: v })} />
            <Field label="Gender" value={form.gender} options={["F", "M", "O"]}
              onChange={(v) => setForm({ ...form, gender: v })} />
            <Field label="Grade" value={form.grade} onChange={(v) => setForm({ ...form, grade: v })} />
            <Field label="Team" value={form.team} onChange={(v) => setForm({ ...form, team: v })} />
            <Field label="Primary skill" value={form.primary_skill} onChange={(v) => setForm({ ...form, primary_skill: v })} />
            <Field label="Eligible shifts (semicolon separated)" value={form.eligible_shifts}
              onChange={(v) => setForm({ ...form, eligible_shifts: v })} />
            <label><input type="checkbox" checked={!!form.night_consent}
              onChange={(e) => setForm({ ...form, night_consent: e.target.checked })} /> Night consent</label>
            <label><input type="checkbox" checked={!!form.opt_in}
              onChange={(e) => setForm({ ...form, opt_in: e.target.checked })} /> Transport opt-in</label>
            <Field label="Transport status" value={form.transport_status}
              options={["ACTIVE", "SUSPENDED"]}
              onChange={(v) => setForm({ ...form, transport_status: v })} />
            <label><input type="checkbox" checked={!!form.served_area}
              onChange={(e) => setForm({ ...form, served_area: e.target.checked })} /> Served area</label>
            <Field label="Area" value={form.area} onChange={(v) => setForm({ ...form, area: v })} />
            {!editToken && <>
              <Field label="Home latitude" value={form.home_lat} type="number"
                onChange={(v) => setForm({ ...form, home_lat: v })} />
              <Field label="Home longitude" value={form.home_lng} type="number"
                onChange={(v) => setForm({ ...form, home_lng: v })} />
              <Field label="Pickup latitude" value={form.pickup_lat} type="number"
                onChange={(v) => setForm({ ...form, pickup_lat: v })} />
              <Field label="Pickup longitude" value={form.pickup_lng} type="number"
                onChange={(v) => setForm({ ...form, pickup_lng: v })} />
            </>}
            <Button onClick={editToken ? save : create}>{editToken ? "Save" : "Create"}</Button>
          </div>)}
      </SidePanel>
    </>
  );
}

/* Fleet screen ------------------------------------------------------------- */

export function Fleet() {
  const { notify, confirm } = useUI();
  const [data, reload] = useLoad(() => api("/admin/fleet"), []);
  const [vehicle, setVehicle] = useState({ vehicle_no: "", vehicle_type: "SEDAN", active: true });
  const [escort, setEscort] = useState({ escort_id: "", active: true });
  const types = (data?.types || []).map((t) => t.name);

  const addVehicle = async () => {
    await api("/admin/vehicles", "POST", vehicle);
    notify(`Added ${vehicle.vehicle_no}.`);
    setVehicle({ vehicle_no: "", vehicle_type: types[0] || "SEDAN", active: true });
    reload();
  };

  const setStatus = async (no, active) => {
    if (!active && !(await confirm(`Record ${no} as broken? Trips using it are held at once.`))) return;
    const result = await api(`/admin/vehicles/${no}/status`, "POST", { active });
    notify(result.note);
    reload();
  };

  const addEscort = async () => {
    await api("/admin/escorts", "POST", escort);
    notify(`Added ${escort.escort_id}.`);
    setEscort({ escort_id: "", active: true });
    reload();
  };

  const setEscortStatus = async (id, active) => {
    if (!active && !(await confirm(`Deactivate escort ${id}?`))) return;
    await api(`/admin/escorts/${id}`, "PATCH", { escort_id: id, active });
    notify("Saved.");
    reload();
  };

  return (
    <>
      <Card title="Vehicles" actions={
        <Button onClick={addVehicle} disabled={vehicle.vehicle_no.length < 3}>Add vehicle</Button>}>
        <div className="row">
          <input placeholder="Vehicle number" value={vehicle.vehicle_no}
            onChange={(e) => setVehicle({ ...vehicle, vehicle_no: e.target.value })} />
          <select value={vehicle.vehicle_type} onChange={(e) => setVehicle({ ...vehicle, vehicle_type: e.target.value })}>
            {types.map((t) => <option key={t}>{t}</option>)}
          </select>
        </div>
        <Table search columns={["Vehicle", "Type", "Active", "Updated", ""]} rows={
          (data?.vehicles || []).map((v) => [v.vehicle_no, v.vehicle_type,
            v.active ? "yes" : "no", String(v.updated_at || "").slice(0, 16),
            <span key={v.vehicle_no} className="row">
              <button className="ghost" onClick={() => setStatus(v.vehicle_no, !v.active)}>
                {v.active ? "Mark broken" : "Restore"}
              </button>
            </span>])} />
        <p className="muted">A breakdown can be recorded at any time: with a published plan the
          trips are held instantly and the repair waits for approval.</p>
      </Card>
      <Card title="Escorts" actions={
        <Button onClick={addEscort} disabled={escort.escort_id.length < 3}>Add escort</Button>}>
        <input placeholder="Escort ID" value={escort.escort_id}
          onChange={(e) => setEscort({ ...escort, escort_id: e.target.value })} />
        <Table search columns={["Escort", "Active", "Updated", ""]} rows={
          (data?.escorts || []).map((e) => [e.escort_id, e.active ? "yes" : "no",
            String(e.updated_at || "").slice(0, 16),
            <span key={e.escort_id} className="row">
              <button className="ghost" onClick={() => setEscortStatus(e.escort_id, !e.active)}>
                {e.active ? "Deactivate" : "Activate"}
              </button>
            </span>])} />
      </Card>
      <Card title="Vehicle types">
        <Table columns={["Type", "Seats", "Per trip (Rs.)", "Per km (Rs.)", "Active"]}
          rows={(data?.types || []).map((t) => [t.name, t.seats, t.per_trip, t.per_km, t.active ? "yes" : "no"])} />
      </Card>
    </>
  );
}

/* Users screen --------------------------------------------------------------- */

export function Users() {
  const { notify, confirm } = useUI();
  const [data, reload] = useLoad(() => api("/admin/users"), []);
  const [form, setForm] = useState({ username: "", role: "night_desk", emp_token: "", password: "" });
  const [sessions, setSessions] = useState(null);

  const create = async () => {
    const result = await api("/admin/users", "POST", form);
    notify(`Created ${result.username}. ${result.password_notice}`);
    reload();
  };

  const reset = async (username) => {
    if (!(await confirm(`Reset the password for ${username}? All their sessions end.`))) return;
    const result = await api(`/admin/users/${username}/password-reset`, "POST");
    notify(`${username}: ${result.password_notice}`);
  };

  const deactivate = async (username) => {
    if (!(await confirm(`Deactivate ${username}? They cannot sign in again.`))) return;
    await api(`/admin/users/${username}/deactivate`, "POST");
    notify("Deactivated.");
    reload();
  };

  const showSessions = async (username) => {
    const result = await api(`/admin/users/${username}/sessions`);
    setSessions({ username, sessions: result.sessions });
  };

  const revoke = async (id) => {
    await api(`/admin/sessions/${id}`, "DELETE");
    notify("Session revoked.");
    showSessions(sessions.username);
  };

  return (
    <>
      <Card title="Users" actions={
        <Button onClick={create} disabled={form.username.length < 3}>Create user</Button>}>
        <div className="row">
          <input placeholder="Username" value={form.username}
            onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
            {["admin", "night_desk", "employee"].map((r) => <option key={r}>{r}</option>)}
          </select>
          <input placeholder="Employee code (employee role)" value={form.emp_token}
            onChange={(e) => setForm({ ...form, emp_token: e.target.value })} />
          <input type="password" placeholder="Password (blank = generated)" value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })} />
        </div>
        <Table search columns={["Username", "Role", "Employee", "Active", ""]} rows={
          (data?.users || []).map((u) => [u.username, u.role, u.emp_token || "", u.active ? "yes" : "no",
            <span key={u.username} className="row">
              <button onClick={() => showSessions(u.username)}>Sessions</button>
              <button className="ghost" onClick={() => reset(u.username)}>Reset password</button>
              {u.active && <button className="ghost" onClick={() => deactivate(u.username)}>Deactivate</button>}
            </span>])} />
      </Card>
      <SidePanel title={`Sessions for ${sessions?.username || ""}`} open={!!sessions}
        onClose={() => setSessions(null)}>
        <Table columns={["Session", "Client", "Last seen", "Expires", ""]} rows={
          (sessions?.sessions || []).map((s) => [s.id.slice(0, 8), s.client,
            String(s.last_seen_at || "").slice(0, 16), String(s.expires_at || "").slice(0, 16),
            <span key={s.id} className="row">
              {!s.revoked && <button className="ghost" onClick={() => revoke(s.id)}>Revoke</button>}
            </span>])} />
        <p className="muted">A password reset or deactivation revokes all sessions at once.</p>
      </SidePanel>
    </>
  );
}

/* Holidays screen -------------------------------------------------------------- */

export function Holidays({ day }) {
  const { notify, confirm } = useUI();
  const [data, reload] = useLoad(() => api("/admin/holidays"), []);
  const [form, setForm] = useState({ site: "", team: "", service_date: day, name: "" });

  const add = async () => {
    await api("/admin/holidays", "POST", { ...form, service_date: form.service_date || day });
    notify("Holiday saved.");
    reload();
  };

  const remove = async (h) => {
    if (!(await confirm(`Remove ${h.name} on ${h.service_date}?`))) return;
    await api(`/admin/holidays/${h.id}`, "DELETE");
    notify("Removed.");
    reload();
  };
  const uploadHoliday = async (file) => {
    const result = await upload("/admin/uploads/holidays", file);
    notify(`Loaded ${result.loaded} holidays. Rejected: ${result.rejected.length}`);
    reload();
  };

  return (
    <Card title="Holidays" actions={<Button onClick={add} disabled={!form.name}>Add holiday</Button>}>
      <div className="row">
        <input placeholder="Site (blank = all)" value={form.site}
          onChange={(e) => setForm({ ...form, site: e.target.value })} />
        <input placeholder="Team (blank = whole site)" value={form.team}
          onChange={(e) => setForm({ ...form, team: e.target.value })} />
        <input type="date" value={form.service_date}
          onChange={(e) => setForm({ ...form, service_date: e.target.value })} />
        <input placeholder="Name" value={form.name}
          onChange={(e) => setForm({ ...form, name: e.target.value })} />
        <label className="row">
          <span className="muted">Upload calendar</span>
          <input type="file" accept=".csv,.xlsx"
            onChange={(e) => e.target.files[0] && uploadHoliday(e.target.files[0])} />
        </label>
      </div>
      <Table search columns={["Date", "Name", "Site", "Team", ""]} rows={
        (data?.holidays || []).map((h) => [h.service_date, h.name, h.site || "all", h.team || "all",
          <button key={h.id} className="ghost" onClick={() => remove(h)}>Remove</button>])} />
      <p className="muted">A holiday excludes that team's riders from rostering and routing on that date.</p>
    </Card>
  );
}

/* Shift requirements screen (gap 1) --------------------------------------------- */

export function Requirements({ day }) {
  const { notify, confirm } = useUI();
  const [weekStart, setWeekStart] = useState(day);
  const [data, reload] = useLoad(() => api(`/admin/shift-requirements?week_start=${weekStart}`), [weekStart]);
  const [grid, setGrid] = useState({});
  const [assignments, setAssignments] = useState({});
  const [job, setJob] = useState(null);
  const [status, setStatus] = useState("");

  useEffect(() => {
    const map = {};
    (data?.requirements || []).forEach((r) => {
      map[`${r.service_date}|${r.shift_code}|${r.skill}`] = r.min_headcount;
    });
    setGrid(map);
    setAssignments(data?.assignments || {});
  }, [data]);

  const setAssignment = (date, employeeCode, shift) => {
    setAssignments({ ...assignments, [`${date}|${employeeCode}`]: shift });
  };

  const saveAssignments = async () => {
    const rows = Object.entries(assignments)
      .filter(([, shift]) => shift)
      .map(([key, shift]) => {
        const [service_date, employee_code] = key.split("|");
        return { service_date, employee_code, shift_code: shift };
      });
    if (!rows.length) {
      notify("Choose at least one employee shift.");
      return;
    }
    const result = await api("/admin/shift-requirements/assignments", "POST", rows);
    notify(`Assigned ${result.saved} employee shifts.`);
    reload();
  };

  const setCell = (date, shift, skill, value) => {
    setGrid({ ...grid, [`${date}|${shift}|${skill}`]: Number(value) || 0 });
  };

  const save = async () => {
    const rows = Object.entries(grid)
      .filter(([, minimum]) => minimum > 0)
      .map(([key, minimum]) => {
        const [service_date, shift_code, skill] = key.split("|");
        return { service_date, shift_code, skill, min_headcount: minimum };
      });
    await api("/admin/shift-requirements", "POST", rows);
    notify("Requirements saved.");
    reload();
  };

  const importFile = async (file) => {
    const result = await upload("/admin/shift-requirements/upload", file);
    notify(`Loaded ${result.loaded}. Rejected: ${result.rejected.length}`);
    reload();
  };

  const planWeek = async () => {
    setStatus("QUEUED");
    try {
      setJob(await runJob("WEEK", weekStart, (state, stage) => setStatus(stage || state)));
    } finally {
      setStatus("");
    }
  };

  const applyWeek = async () => {
    if (!(await confirm(`Apply the week starting ${weekStart}? It replaces the whole week's roster.`))) return;
    const result = await api(`/jobs/${job.id}/apply`, "POST");
    notify(result.repair_note || "Week applied.");
    setJob(null);
  };

  return (
    <>
      <Card title="Shift requirements" actions={
        <>
          <input type="date" value={weekStart} onChange={(e) => e.target.value && setWeekStart(e.target.value)} />
          <label className="row">
            <input type="file" accept=".csv,.xlsx" onChange={(e) => e.target.files[0] && importFile(e.target.files[0])} />
          </label>
        </>}>
        <p className="muted">Assign each employee to a shift for each date. Only that employee's eligible shifts are shown.</p>
        <div className="scroll">
          <table>
            <thead><tr><th>Employee</th>{(data?.days || []).map((date) => <th key={date}>{date}</th>)}</tr></thead>
            <tbody>
              {(data?.people || []).map((person) => (
                <tr key={person.token}>
                  <td><strong>{person.name}</strong><div className="muted">{person.token}</div></td>
                  {(data?.days || []).map((date) => (
                    <td key={date}>
                      <select value={assignments[`${date}|${person.token}`] || ""}
                        onChange={(e) => setAssignment(date, person.token, e.target.value)}>
                        <option value="">Week off / unassigned</option>
                        {person.eligible_shifts.map((shift) => <option key={shift} value={shift}>{shift}</option>)}
                      </select>
                    </td>))}
                </tr>))}
            </tbody>
          </table>
        </div>
        <div className="row"><Button onClick={saveAssignments}>Save employee assignments</Button></div>
      </Card>
      <Card title="Plan the week" actions={
        <Button onClick={planWeek} disabled={!Object.keys(grid).length}>Build weekly roster</Button>}>
        {status && <p className="muted" role="status">Week job {status.toLowerCase()}...</p>}
        {job && job.result && <>
          <p>{job.result.assignments.length} assignments proposed for {job.result.days.length} days;
            {" "}{job.result.changes_from_current} differ from the current week.</p>
          {job.result.shortfalls.length > 0 && <>
            <h4>Shortfalls</h4>
            <Table columns={["Date", "Shift", "Skill", "Required", "Assigned"]}
              rows={job.result.shortfalls.map((s) => [s.service_date, s.shift_code, s.skill, s.required, s.assigned])} />
          </>}
          <Button onClick={applyWeek}>Apply the week (workforce approval)</Button>
        </>}
      </Card>
    </>
  );
}

/* Uploads screen (data files with rejected rows shown) --------------------------- */

export function Uploads() {
  const { notify } = useUI();
  const [report, setReport] = useState(null);

  const send = async (path, file) => {
    const result = await upload(path, file);
    setReport(result);
    notify(`Loaded ${result.loaded}, rejected ${result.rejected.length}.`);
  };

  return (
    <Card title="Upload data files">
      <p className="muted">Rejected rows are listed so nothing disappears silently.</p>
      {[
        ["Employees", "/admin/uploads/employees"],
        ["Roster", "/admin/uploads/roster"],
        ["Availability", "/admin/uploads/availability"],
        ["Holidays", "/admin/uploads/holidays"],
      ].map(([label, path]) => (
        <div key={path} className="row">
          <strong>{label}</strong>
          <input type="file" accept=".csv,.xlsx"
            onChange={(e) => e.target.files[0] && send(path, e.target.files[0])} />
        </div>))}
      {report && report.rejected && (
        <Table columns={["Line", "Reason"]} rows={report.rejected.map((r) => [r.line, r.reason])} />)}
    </Card>
  );
}
