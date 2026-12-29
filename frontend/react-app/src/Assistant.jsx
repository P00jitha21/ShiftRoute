import { useEffect, useState } from "react";
import { api } from "./api.js";
import { Button, useUI } from "./ui.jsx";

const newThread = () => Math.random().toString(36).slice(2);

export default function Assistant({ open, onClose }) {
  const { notify } = useUI();
  const [thread, setThread] = useState(() => (
    sessionStorage.getItem("assistant.thread") || newThread()
  ));
  const [messages, setMessages] = useState([]);
  const [text, setText] = useState("");
  const [pending, setPending] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    sessionStorage.setItem("assistant.thread", thread);
  }, [thread]);

  useEffect(() => {
    if (!open) return undefined;
    let active = true;
    setBusy(true);
    api(`/chat?thread_id=${encodeURIComponent(thread)}`)
      .then((data) => {
        if (!active) return;
        setMessages(data.messages);
        setPending(data.pending);
      })
      .catch((error) => {
        if (active) notify(error.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => { active = false; };
  }, [open, thread, notify]);

  const send = async (body, shown) => {
    setBusy(true);
    try {
      const data = await api("/chat", "POST", { thread_id: thread, ...body });
      setMessages((m) => [
        ...m,
        { role: "user", content: shown },
        ...(data.reply ? [{ role: "assistant", content: data.reply }] : []),
      ]);
      setPending(data.pending);
    } catch (error) {
      notify(`${error.message} If an action was underway, check its status before retrying.`);
    } finally {
      setBusy(false);
    }
  };

  const submit = (e) => {
    e.preventDefault();
    if (!text.trim() || busy || pending) return;
    send({ message: text.trim() }, text.trim());
    setText("");
  };
  const reset = async () => {
    setBusy(true);
    try {
      await api(`/chat?thread_id=${encodeURIComponent(thread)}`, "DELETE");
      setThread(newThread());
      setMessages([]);
      setPending(null);
    } catch (error) {
      notify(error.message);
    } finally {
      setBusy(false);
    }
  };

  if (!open) return null;
  return (
    <aside>
      <div className="row between">
        <strong>Assistant</strong>
        <div className="row"><button onClick={reset} disabled={busy}>New chat</button><button onClick={onClose}>Close</button></div>
      </div>
      <div className="chat">
        {messages.map((m, i) => <p key={i} className={m.role}>{m.content}</p>)}
        {busy && <p className="muted">Thinking...</p>}
        {pending && (
          <div className="card">
            <strong>Approval needed</strong>
            {pending.map((a, i) => (
              <div key={i}>{a.tool.replaceAll("_", " ")}
                <ul>{Object.entries(a.args).map(([k, v]) => <li key={k}>{k}: {String(v)}</li>)}</ul>
              </div>))}
            <div className="row">
              <Button disabled={busy} onClick={() => send({ approve: true }, "Approved")}>Approve</Button>
              <Button className="ghost" disabled={busy} onClick={() => send({ approve: false }, "Rejected")}>Reject</Button>
            </div>
          </div>)}
      </div>
      <form className="row" onSubmit={submit}>
        <input value={text} maxLength={1000} placeholder="Ask a question" onChange={(e) => setText(e.target.value)} />
        <button disabled={busy || !!pending}>Send</button>
      </form>
    </aside>
  );
}