import { createContext, useCallback, useContext, useEffect, useState } from "react";

const UI = createContext(null);
export const useUI = () => useContext(UI);

export function UIProvider({ children }) {
  const [toast, setToast] = useState("");
  const [question, setQuestion] = useState(null);
  const notify = useCallback((text) => setToast(text), []);
  const confirm = useCallback(
    (text) => new Promise((resolve) => setQuestion({ text, resolve })), []);
  const answer = (value) => { question.resolve(value); setQuestion(null); };

  useEffect(() => {
    if (!toast) return undefined;
    const timer = setTimeout(() => setToast(""), 6000);
    return () => clearTimeout(timer);
  }, [toast]);

  return (
    <UI.Provider value={{ notify, confirm }}>
      {children}
      {toast && <div className="toast" role="status" onClick={() => setToast("")}>{toast}</div>}
      {question && (
        <div className="overlay">
          <div className="card modal">
            <p>{question.text}</p>
            <div className="row">
              <button onClick={() => answer(true)}>Confirm</button>
              <button className="ghost" onClick={() => answer(false)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </UI.Provider>
  );
}

export function Button({ onClick, children, ...props }) {
  const { notify } = useUI();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try { await onClick(); } catch (error) { notify(error.message); }
    setBusy(false);
  };
  return (
    <button type="button" {...props} disabled={busy || props.disabled} onClick={run}>
      {busy ? "Working..." : children}
    </button>
  );
}

export function useLoad(loader, deps) {
  const { notify } = useUI();
  const [data, setData] = useState(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let live = true;
    setData(null);
    loader().then((value) => live && setData(value)).catch((e) => live && notify(e.message));
    return () => { live = false; };
  }, [...deps, version]);
  return [data, () => setVersion((v) => v + 1)];
}

export function Card({ title, actions, children }) {
  return (
    <section className="card">
      <div className="row between"><h3>{title}</h3><div className="row">{actions}</div></div>
      {children}
    </section>
  );
}

export function Table({ columns, rows, search }) {
  const [text, setText] = useState("");
  const [sort, setSort] = useState({ index: null, up: true });
  let shown = rows.filter((r) => r.join(" ").toLowerCase().includes(text.toLowerCase()));
  if (sort.index !== null) {
    shown = [...shown].sort((a, b) => String(a[sort.index]).localeCompare(
      String(b[sort.index]), undefined, { numeric: true }) * (sort.up ? 1 : -1));
  }
  return (
    <>
      {search && <input placeholder="Search..." value={text} onChange={(e) => setText(e.target.value)} />}
      <div className="scroll">
        <table>
          <thead><tr>{columns.map((c, i) => (
            <th key={c} onClick={() => setSort({ index: i, up: sort.index === i ? !sort.up : true })}>
              {c}{sort.index === i ? (sort.up ? " ▲" : " ▼") : ""}
            </th>))}</tr></thead>
          <tbody>{shown.map((r, i) => (
            <tr key={i}>{r.map((cell, j) => <td key={j}>{cell}</td>)}</tr>))}</tbody>
        </table>
      </div>
      {!shown.length && <p className="muted">Nothing to show.</p>}
    </>
  );
}

export function Kpis({ before, after, labels }) {
  return (
    <div className="grid kpi-chart">
      {Object.keys(before).map((key) => {
        const top = Math.max(before[key], after[key]) || 1;
        return (
          <div className="card kpi-chart-card" key={key}>
            <div className="muted">{key.replaceAll("_", " ")}</div>
            <div className="kpi-values"><span className="big">{after[key]}</span><span className="muted">after</span></div>
            {[before[key], after[key]].map((value, i) => (
              <div className="kpi-bar-row" key={i} title={`${labels[i]}: ${value}`}>
                <span>{labels[i]}</span>
                <div className="kpi-bar-track">
                  <div className={i ? "bar" : "bar old"} style={{ width: `${(100 * value) / top}%` }} />
                </div>
                <strong>{value}</strong>
              </div>))}
          </div>);
      })}
    </div>
  );
}