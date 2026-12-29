import { useEffect, useState } from "react";
import { api, session, signOut } from "./api.js";
import { useUI } from "./ui.jsx";
import { Employees, Fleet, Holidays, Requirements, Uploads, Users } from "./Admin.jsx";
import Assistant from "./Assistant.jsx";
import Plans from "./Plans.jsx";
import { Dashboard, Disruptions, Roster, Tickets } from "./Staff.jsx";
import { Help, MyCab, MyStatus } from "./Employee.jsx";

const screens = {
  admin: { Dashboard, Roster, "Cab plans": Plans, Disruptions, Employees, Fleet,
           "Shift requirements": Requirements, Users, Holidays, Uploads, Tickets },
  night_desk: { Dashboard, Roster, "Cab plans": Plans, Disruptions, Tickets },
  employee: { "My cab": MyCab, "My status": MyStatus, Help },
};

function Login({ onLogin }) {
  const [form, setForm] = useState({ username: "", password: "" });
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState({});
  const { notify } = useUI();
  const field = (name) => ({
    value: form[name], placeholder: name,
    required: true,
    onChange: (e) => setForm({ ...form, [name]: e.target.value }),
  });
  const signIn = async (event) => {
    event.preventDefault();
    if (busy) return;
    const nextErrors = {};
    if (form.username.trim().length < 3) nextErrors.username = "Username must be at least 3 characters.";
    if (!form.password) nextErrors.password = "Password is required.";
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length) return;
    setBusy(true);
    try {
      const data = await api("/auth/login", "POST", form);
      sessionStorage.setItem("session", JSON.stringify(data));
      onLogin(data);
    } catch (error) {
      notify(error.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="card login" onSubmit={signIn}>
      <h2>ShiftRoute AI</h2>
      <input {...field("username")} />
      {errors.username && <small className="chip bad">{errors.username}</small>}
      <input type="password" {...field("password")} />
      {errors.password && <small className="chip bad">{errors.password}</small>}
      <button type="submit" disabled={busy}>{busy ? "Signing in..." : "Sign in"}</button>
    </form>
  );
}

export default function App() {
  const [user, setUser] = useState(session);
  const [tab, setTab] = useState(null);
  const [day, setDay] = useState("");
  const [chatOpen, setChatOpen] = useState(false);

  useEffect(() => { api("/web/config").then((c) => setDay(c.today)); }, []);

  if (!user) return <Login onLogin={setUser} />;
  if (!day) return <p>Loading...</p>;

  const pages = screens[user.role];
  const name = tab || Object.keys(pages)[0];
  const Page = pages[name];
  return (
    <>
      <header>
        <strong>ShiftRoute AI</strong>
        <nav>{Object.keys(pages).map((p) => (
          <button key={p} className={p === name ? "active" : ""} onClick={() => setTab(p)}>{p}</button>))}
        </nav>
        <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} />
        <button onClick={() => setChatOpen(!chatOpen)}>Assistant</button>
        <button onClick={signOut}>Sign out</button>
      </header>
      <main><Page key={`${name}-${day}`} day={day} isAdmin={user.role === "admin"} /></main>
      <Assistant open={chatOpen} onClose={() => setChatOpen(false)} />
    </>
  );
}
