export const session = () => JSON.parse(sessionStorage.getItem("session") || "null");

let jobPolling = null;

async function pollingDefaults() {
  if (jobPolling) return jobPolling;
  try {
    const config = await fetch("/web/config").then((r) => r.json());
    jobPolling = {
      seconds: Number(config.job_poll_seconds) || 1,
      max: Number(config.job_max_polls) || 180,
    };
  } catch (_error) {
    jobPolling = { seconds: 1, max: 180 };
  }
  return jobPolling;
}

export async function signOut() {
  const current = session();
  if (current?.access_token) {
    // Ends the session server-side; a copied token stops working too.
    try {
      await fetch("/auth/logout", {
        method: "POST",
        headers: { Authorization: `Bearer ${current.access_token}` },
      });
    } catch (_error) { /* offline: clear locally anyway */ }
  }
  sessionStorage.clear();
  window.location.reload();
}

export async function api(path, method = "GET", body, asBlob = false) {
  const headers = {};
  const current = session();
  if (current) headers.Authorization = `Bearer ${current.access_token}`;
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 && current) signOut();
    const detail = data.detail || `Request failed (${response.status})`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return asBlob ? response.blob() : response.json();
}

export async function upload(path, file) {
  const current = session();
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(path, {
    method: "POST",
    headers: { Authorization: `Bearer ${current.access_token}` },
    body: form,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail || `Upload failed (${response.status})`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

export async function download(path, name) {
  const url = URL.createObjectURL(await api(path, "GET", undefined, true));
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function runJob(kind, day, onStatus) {
  const { job_id } = await api("/jobs", "POST", { kind, service_date: day });
  const { seconds, max } = await pollingDefaults();
  onStatus?.("QUEUED");
  for (let i = 0; i < max; i += 1) {
    const job = await api(`/jobs/${job_id}`);
    onStatus?.(job.status, job.stage);
    if (job.status === "DONE") return job;
    if (job.status === "FAILED") throw new Error(job.error);
    await new Promise((done) => setTimeout(done, seconds * 1000));
  }
  throw new Error(`Job ${job_id} is still running. Try again later.`);
}

export const fmt = (value) => (typeof value === "number"
  ? value.toLocaleString() : value ?? "-");
