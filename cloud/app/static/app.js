/* ExamGuard dashboard: plain JavaScript, no build step. */
"use strict";

const state = { me: null, catalog: {}, rooms: [], report: null, filter: { seat: null, type: "", status: "" }, selected: null, examTab: "upcoming" };
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ------------------------------------------------------------------ api
async function api(path, opts = {}) {
  const init = { credentials: "same-origin", method: opts.method || "GET", headers: {} };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
  const res = await fetch(path, init);
  if (res.status === 401 && !path.startsWith("/api/auth/login")) { showLogin(); throw new Error("Please sign in"); }
  const isJson = (res.headers.get("content-type") || "").includes("json");
  const data = isJson ? await res.json() : await res.text();
  if (!res.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === "string" ? d : d ? d.map((x) => x.msg || JSON.stringify(x)).join("; ") : res.statusText);
  }
  return data;
}

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

function modal(html, narrow = true) {
  const m = $("#modal"), c = $("#modal-card");
  c.className = "modal-card" + (narrow ? " narrow" : "");
  c.innerHTML = html;
  m.classList.remove("hidden");
  m.onclick = (e) => { if (e.target === m) closeModal(); };
  return c;
}
function closeModal() { $("#modal").classList.add("hidden"); $("#modal-card").innerHTML = ""; }
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").classList.contains("hidden")) closeModal(); });

// ------------------------------------------------------------------ time helpers
const fmtDate = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
const fmtTime = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const fmtTimeS = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const d = (iso) => (iso ? new Date(iso) : null);
const dateStr = (iso) => (iso ? fmtDate.format(d(iso)) : "");
const timeStr = (iso) => (iso ? fmtTime.format(d(iso)) : "");
const timeS = (iso) => (iso ? fmtTimeS.format(d(iso)) : "");
function ago(iso) {
  if (!iso) return "never";
  const s = (Date.now() - d(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return dateStr(iso);
}
function toLocalInput(iso) {
  const x = d(iso); if (!x) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${x.getFullYear()}-${p(x.getMonth() + 1)}-${p(x.getDate())}T${p(x.getHours())}:${p(x.getMinutes())}`;
}
const dur = (s) => (s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
const STATUS_LABEL = { scheduled: "Scheduled", in_progress: "Exam mode on", processing: "Processing", ready: "Report ready", pending: "To review", confirmed: "Confirmed", dismissed: "Dismissed" };

// ------------------------------------------------------------------ auth
function showLogin() {
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#login-form").username.focus();
}
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  $("#login-error").textContent = "";
  try {
    await api("/api/auth/login", { method: "POST", body: { username: f.username.value, password: f.password.value } });
    f.password.value = "";
    await boot();
  } catch (err) { $("#login-error").textContent = err.message; }
});
$("#logout-btn").onclick = async () => { await api("/api/auth/logout", { method: "POST" }); state.me = null; showLogin(); };
$("#pw-btn").onclick = () => {
  const c = modal(`<h2>Change password</h2><form class="form" id="pwf">
    <label>Current password<input type="password" name="cur" required></label>
    <label>New password (10+ characters)<input type="password" name="nw" minlength="10" required></label>
    <div class="row"><button class="btn primary">Save</button><button type="button" class="btn" onclick="closeModal()">Cancel</button></div>
    <p class="error" id="pwerr"></p></form>`);
  $("#pwf", c).onsubmit = async (e) => {
    e.preventDefault();
    try { await api("/api/auth/password", { method: "POST", body: { current_password: e.target.cur.value, new_password: e.target.nw.value } }); closeModal(); toast("Password changed"); }
    catch (err) { $("#pwerr").textContent = err.message; }
  };
};

async function boot() {
  try { state.me = await api("/api/auth/me"); } catch { return; }
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#me-name").textContent = `${state.me.full_name || state.me.username} · ${state.me.role}`;
  $$(".admin-only").forEach((el) => el.classList.toggle("hidden", state.me.role !== "admin"));
  state.catalog = (await api("/api/catalog")).event_types;
  route();
}

// ------------------------------------------------------------------ router
window.addEventListener("hashchange", route);
function route() {
  if (!state.me) return;
  closeModal();
  const [, name = "exams", arg] = location.hash.split("/");
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === (name === "report" ? "exams" : name)));
  document.onkeydown = null;
  const views = { exams: viewExams, report: () => viewReport(+arg), rooms: viewRooms, sites: viewSites, users: viewUsers, audit: viewAudit };
  (views[name] || viewExams)().catch((e) => { $("#view").innerHTML = `<div class="panel error">${esc(e.message)}</div>`; });
}
const isAdmin = () => state.me && state.me.role === "admin";

// ------------------------------------------------------------------ exams
async function viewExams() {
  const v = $("#view");
  // One window per tab, so a long timetable never pushes today's exams out of the list.
  const nowIso = new Date().toISOString();
  const recent = new Date(Date.now() - 6 * 3600 * 1000).toISOString();  // covers post-exam buffers
  const query = {
    upcoming: `from=${encodeURIComponent(recent)}&order=asc`,
    review: "pending_only=true",
    past: `to=${encodeURIComponent(nowIso)}`,
  }[state.examTab];
  const [sessions, rooms] = await Promise.all([api(`/api/sessions?${query}`), api("/api/rooms")]);
  state.rooms = rooms;
  const now = Date.now();
  const tabs = {
    upcoming: (s) => d(s.active_until).getTime() >= now,
    review: (s) => (s.status === "ready" || s.status === "processing") && s.events_pending > 0,
    past: (s) => d(s.active_until).getTime() < now,
  };
  const list = sessions.filter(tabs[state.examTab]).sort((a, b) => (state.examTab === "upcoming" ? 1 : -1) * (d(a.starts_at) - d(b.starts_at)));
  v.innerHTML = `
    <div class="page-head">
      <div><h1>Exams &amp; reports</h1><div class="muted">Cameras switch to exam mode automatically for each exam window below.</div></div>
      <div class="row">
        ${isAdmin() ? `<button class="btn" id="import-btn">Import timetable CSV</button><button class="btn primary" id="new-exam">New exam</button>` : ""}
      </div>
    </div>
    <div class="row" style="margin-bottom:12px">
      <div class="tabs" id="exam-tabs">
        <button data-t="upcoming">Upcoming &amp; live</button><button data-t="review">Needs review</button><button data-t="past">Past</button>
      </div>
    </div>
    <div class="panel" style="padding:0">
      ${list.length ? `<table><thead><tr><th>Date</th><th>Time</th><th>Course</th><th>Room</th><th>Status</th><th>Flags</th><th></th></tr></thead><tbody>
      ${list.map((s) => `<tr class="click" data-id="${s.id}">
        <td>${esc(dateStr(s.starts_at))}</td>
        <td>${esc(timeStr(s.starts_at))}–${esc(timeStr(s.ends_at))}</td>
        <td><b>${esc(s.course_code)}</b> <span class="muted">${esc(s.title)}</span></td>
        <td>${esc(s.room_name)}</td>
        <td><span class="chip ${s.status}">${STATUS_LABEL[s.status] || s.status}</span></td>
        <td>${s.events_total ? `${s.events_pending ? `<span class="chip pending">${s.events_pending} to review</span>` : ""} <span class="muted">${s.events_total} total</span>` : `<span class="muted">–</span>`}</td>
        <td class="no-print" style="text-align:right;white-space:nowrap">
          ${isAdmin() && s.status === "scheduled" ? `<button class="btn small" data-edit="${s.id}">Edit</button> <button class="btn small danger" data-del="${s.id}">Delete</button>` : ""}
        </td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">No exams here yet.${isAdmin() && !rooms.length ? " Start by adding a room and its cameras." : ""}</div>`}
    </div>`;
  $$("#exam-tabs button").forEach((b) => { b.classList.toggle("on", b.dataset.t === state.examTab); b.onclick = () => { state.examTab = b.dataset.t; viewExams(); }; });
  $$("tr.click").forEach((tr) => (tr.onclick = (e) => { if (!e.target.closest("button")) location.hash = `#/report/${tr.dataset.id}`; }));
  $$("[data-edit]").forEach((b) => (b.onclick = () => examForm(sessions.find((s) => s.id === +b.dataset.edit))));
  $$("[data-del]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Delete this exam from the timetable?")) return;
    try { await api(`/api/sessions/${b.dataset.del}`, { method: "DELETE" }); viewExams(); } catch (e) { toast(e.message); }
  }));
  if ($("#new-exam")) $("#new-exam").onclick = () => examForm(null);
  if ($("#import-btn")) $("#import-btn").onclick = importForm;
}

function examForm(s) {
  if (!state.rooms.length) { toast("Add a room first (Rooms & cameras)"); return; }
  const c = modal(`<h2>${s ? "Edit exam" : "New exam"}</h2>
    <form class="form" id="ef">
      <div class="two"><label>Course code<input name="course_code" required value="${esc(s?.course_code)}"></label>
      <label>Title<input name="title" value="${esc(s?.title)}"></label></div>
      <label>Room<select name="room_id">${state.rooms.map((r) => `<option value="${r.id}" ${s?.room_id === r.id ? "selected" : ""}>${esc(r.name)}${r.camera_count ? ` (${r.camera_count} cameras)` : " (no cameras)"}</option>`).join("")}</select></label>
      <div class="two"><label>Starts<input type="datetime-local" name="starts_at" required value="${toLocalInput(s?.starts_at)}"></label>
      <label>Ends<input type="datetime-local" name="ends_at" required value="${toLocalInput(s?.ends_at)}"></label></div>
      <div class="three"><label>Exam mode starts (min before)<input type="number" min="0" max="120" name="pre_buffer_min" value="${s?.pre_buffer_min ?? 5}"></label>
      <label>…and ends (min after)<input type="number" min="0" max="120" name="post_buffer_min" value="${s?.post_buffer_min ?? 5}"></label>
      <label>Expected candidates<input type="number" min="0" name="expected_candidates" value="${s?.expected_candidates ?? ""}"></label></div>
      <label>Invigilators' e-mails (comma separated; told when the report is ready)<input name="invigilators" value="${esc(s?.invigilators)}"></label>
      <label>Notes<textarea name="notes">${esc(s?.notes)}</textarea></label>
      <div class="row"><button class="btn primary">Save</button><button type="button" class="btn" onclick="closeModal()">Cancel</button></div>
      <p class="error" id="eferr"></p>
    </form>`);
  $("#ef", c).onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = {
      course_code: f.course_code.value.trim(), title: f.title.value.trim(), room_id: +f.room_id.value,
      starts_at: new Date(f.starts_at.value).toISOString(), ends_at: new Date(f.ends_at.value).toISOString(),
      pre_buffer_min: +f.pre_buffer_min.value, post_buffer_min: +f.post_buffer_min.value,
      expected_candidates: f.expected_candidates.value ? +f.expected_candidates.value : null,
      invigilators: f.invigilators.value.trim(), notes: f.notes.value,
    };
    try {
      await api(s ? `/api/sessions/${s.id}` : "/api/sessions", { method: s ? "PUT" : "POST", body });
      closeModal(); toast("Saved"); viewExams();
    } catch (err) { $("#eferr").textContent = err.message; }
  };
}

function importForm() {
  const c = modal(`<h2>Import exam timetable</h2>
    <p class="muted">CSV columns: <span class="mono">course_code, title, room, date, start_time, end_time, expected_candidates, invigilators</span>.
    Dates as <span class="mono">2026-12-14</span>, times as <span class="mono">09:30</span> in the institution's time zone. Room names must match the rooms you created.
    <a href="/api/sessions/import/template">Download a template</a>.</p>
    <form class="form" id="impf"><input type="file" name="file" accept=".csv" required>
      <div class="row"><button class="btn" name="check" value="1">Check only</button><button class="btn primary">Import</button><button type="button" class="btn" onclick="closeModal()">Close</button></div>
    </form><div id="impres"></div>`);
  let dry = false;
  $("#impf", c).check.onclick = () => (dry = true);
  $("#impf", c).onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(); fd.append("file", e.target.file.files[0]);
    try {
      const r = await api(`/api/sessions/import?dry_run=${dry}`, { method: "POST", body: fd });
      $("#impres").innerHTML = `<p><b>${r.dry_run ? "Would import" : "Imported"} ${r.created} exam(s).</b></p>
        ${r.errors.length ? `<table><tr><th>Line</th><th>Problem</th></tr>${r.errors.map((x) => `<tr><td>${x.line}</td><td class="error">${esc(x.error)}</td></tr>`).join("")}</table>` : ""}`;
      if (!r.dry_run) viewExams();
    } catch (err) { $("#impres").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
    dry = false;
  };
}

// ------------------------------------------------------------------ report
async function viewReport(id) {
  const r = await api(`/api/sessions/${id}/report`);
  state.report = r;
  state.filter = { seat: null, type: "", status: "" };
  state.selected = null;
  renderReport();
}

function filteredEvents() {
  const { seat, type, status } = state.filter;
  return state.report.events.filter((e) =>
    (!type || e.type === type) && (!status || e.review_status === status) &&
    (!seat || (e.camera_id === seat.camera_id && (e.seat_key === seat.label || e.other_seats.includes(seat.label)))));
}

function renderReport() {
  const r = state.report, s = r.session, sum = r.summary;
  const v = $("#view");
  const st = sum.by_review_status;
  v.innerHTML = `
    <div class="page-head">
      <div><div class="muted small"><a href="#/exams">Exams</a> / report</div>
        <h1>${esc(s.course_code)} <span class="muted" style="font-weight:400">${esc(s.title)}</span></h1>
        <div class="muted">${esc(s.room_name)} · ${esc(dateStr(s.starts_at))} · ${esc(timeStr(s.starts_at))}–${esc(timeStr(s.ends_at))}
          ${s.expected_candidates ? ` · ${s.expected_candidates} candidates expected` : ""} · <span class="chip ${s.status}">${STATUS_LABEL[s.status] || s.status}</span></div>
      </div>
      <div class="row no-print"><a class="btn" href="/api/sessions/${s.id}/report.csv">Export CSV</a><button class="btn" onclick="window.print()">Print</button></div>
    </div>
    <div class="notice">${esc(r.disclaimer)}</div>
    <div class="stats">
      <div class="stat"><div class="n">${sum.events_total}</div><div class="l">flags raised</div></div>
      <div class="stat"><div class="n" style="color:var(--medium)">${st.pending}</div><div class="l">still to review</div></div>
      <div class="stat"><div class="n" style="color:var(--high)">${st.confirmed}</div><div class="l">confirmed by reviewer</div></div>
      <div class="stat"><div class="n">${st.dismissed}</div><div class="l">dismissed</div></div>
      <div class="stat"><div class="n">${sum.seats_flagged}</div><div class="l">seats with flags</div></div>
    </div>
    <div class="grid2">
      <div>
        <div class="panel"><h2>Camera coverage</h2><div class="coverage">
          ${r.coverage.length ? r.coverage.map((c) => `<div class="cov">
            <div><b>${esc(c.camera_name)}</b> <span class="chip ${c.state}">${esc(c.state.replace("_", " "))}</span></div>
            <div class="muted">${c.coverage_pct}%</div>
            <div class="bar"><i style="width:${Math.min(100, c.coverage_pct)}%"></i></div>
            <div class="muted small" style="grid-column:1/-1">${c.seats_detected} seats mapped${c.seconds_offline ? ` · offline ${dur(c.seconds_offline)}` : ""}${c.last_error ? ` · <span class="error">${esc(c.last_error)}</span>` : ""}</div>
          </div>`).join("") : `<div class="muted">No cameras in this room.</div>`}
        </div></div>
        <div class="panel"><h2>Seats to review first</h2>
          ${r.seats.length ? r.seats.map((x, i) => `<div class="seat ${state.filter.seat && state.filter.seat.label === x.seat_label && state.filter.seat.camera_id === x.camera_id ? "on" : ""}" data-i="${i}">
            <div><b>${esc(x.seat_label)}</b> <span class="muted small">${esc(x.camera_name)}</span></div>
            <div class="prio" title="Review priority">${x.priority.toFixed(1)}</div>
            <div class="types">${x.types.map((t) => `${esc(t.label)} ×${t.count}`).join(" · ")}${x.pending ? ` · <b>${x.pending} to review</b>` : ""}</div>
          </div>`).join("") : `<div class="muted">No flags for this exam.</div>`}
        </div>
      </div>
      <div>
        <div class="row" style="margin-bottom:12px">
          <select id="f-type" style="width:auto"><option value="">All behaviours</option>${sum.by_type.map((t) => `<option value="${t.type}">${esc(t.label)} (${t.count})</option>`).join("")}</select>
          <select id="f-status" style="width:auto"><option value="">Any review status</option><option value="pending">To review</option><option value="confirmed">Confirmed</option><option value="dismissed">Dismissed</option></select>
          ${state.filter.seat ? `<span class="chip">Seat ${esc(state.filter.seat.label)} <button class="link" id="clear-seat">×</button></span>` : ""}
          <span class="keyhint" style="margin-left:auto">Open a flag, then <kbd>C</kbd> confirm · <kbd>D</kbd> dismiss · <kbd>→</kbd> next</span>
        </div>
        <div class="flags" id="flags"></div>
      </div>
    </div>`;
  $("#f-type").value = state.filter.type;
  $("#f-status").value = state.filter.status;
  $("#f-type").onchange = (e) => { state.filter.type = e.target.value; renderFlags(); };
  $("#f-status").onchange = (e) => { state.filter.status = e.target.value; renderFlags(); };
  if ($("#clear-seat")) $("#clear-seat").onclick = () => { state.filter.seat = null; renderReport(); };
  $$(".seat").forEach((el) => (el.onclick = () => {
    const x = r.seats[+el.dataset.i];
    const same = state.filter.seat && state.filter.seat.label === x.seat_label && state.filter.seat.camera_id === x.camera_id;
    state.filter.seat = same ? null : { label: x.seat_label, camera_id: x.camera_id };
    renderReport();
  }));
  renderFlags();
}

function renderFlags() {
  const list = filteredEvents();
  const box = $("#flags");
  box.innerHTML = list.length ? list.map((e) => `
    <div class="flag ${e.review_status === "dismissed" ? "dismissed" : ""}" data-id="${e.id}">
      <div class="thumb">${e.snapshot_url ? `<img loading="lazy" src="${e.snapshot_url}" alt="">` : e.media_deleted ? "Clip deleted (retention)" : "No image"}</div>
      <div class="body">
        <div class="row" style="justify-content:space-between"><span class="title">${esc(e.type_label)}</span><span class="chip ${e.severity}">${e.severity}</span></div>
        <div class="muted small">${e.seat_label ? `Seat <b>${esc(e.seat_label)}</b>${e.other_seats.length ? ` with ${e.other_seats.map(esc).join(", ")}` : ""} · ` : ""}${esc(e.camera_name)}</div>
        <div class="muted small">${esc(timeS(e.started_at))} · ${dur(e.duration_s)}</div>
        <div class="score" title="Flag strength ${Math.round(e.score * 100)}%"><i style="width:${Math.round(e.score * 100)}%"></i></div>
        <div><span class="chip ${e.review_status}">${STATUS_LABEL[e.review_status]}</span>${e.review_note ? ` <span class="muted small">“${esc(e.review_note.slice(0, 60))}”</span>` : ""}</div>
      </div>
    </div>`).join("") : `<div class="empty panel" style="grid-column:1/-1">No flags match.</div>`;
  $$(".flag", box).forEach((el) => (el.onclick = () => openFlag(el.dataset.id)));
}

function openFlag(id) {
  const list = filteredEvents();
  const idx = list.findIndex((e) => e.id === id);
  const e = list[idx];
  if (!e) return;
  state.selected = id;
  const details = Object.entries(e.details || {}).filter(([k]) => !["track_id", "duration_s"].includes(k))
    .map(([k, v]) => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</dd>`).join("");
  const hint = (state.catalog[e.type] || {}).hint || "";
  const c = modal(`
    <div class="page-head" style="margin-bottom:12px"><div><h2 style="margin:0">${esc(e.type_label)} <span class="chip ${e.severity}">${e.severity}</span></h2>
      <div class="muted">${e.seat_label ? `Seat ${esc(e.seat_label)}${e.other_seats.length ? ` with ${e.other_seats.map(esc).join(", ")}` : ""} · ` : ""}${esc(e.camera_name)} · ${esc(timeS(e.started_at))}–${esc(timeS(e.ended_at))}</div></div>
      <div class="row"><span class="muted small">${idx + 1} of ${list.length}</span><button class="btn small" id="prev" ${idx ? "" : "disabled"}>←</button><button class="btn small" id="next" ${idx < list.length - 1 ? "" : "disabled"}>→</button><button class="btn small" onclick="closeModal()">Close</button></div></div>
    <div class="detail">
      <div>${e.clip_url ? `<video src="${e.clip_url}" controls autoplay muted playsinline poster="${e.snapshot_url || ""}"></video>` : e.snapshot_url ? `<img class="still" src="${e.snapshot_url}">` : `<div class="empty panel">${e.media_deleted ? "Video deleted after the retention period." : "No video for this flag."}</div>`}
        <p class="muted small">${esc(hint)} The red box marks the seat the flag is about; orange marks a neighbour or an empty seat; yellow marks a detected object.</p></div>
      <div>
        <dl class="kv"><dt>Flag strength</dt><dd>${Math.round(e.score * 100)}%</dd><dt>Duration</dt><dd>${dur(e.duration_s)}</dd>${details}</dl>
        <hr style="border:none;border-top:1px solid var(--line);margin:14px 0">
        <h3>Your review</h3>
        <textarea id="note" placeholder="What you saw in the clip (kept in the audit trail)">${esc(e.review_note)}</textarea>
        <div class="review-actions" style="margin-top:10px">
          <button class="btn ok" data-s="confirmed">Confirm (C)</button>
          <button class="btn" data-s="dismissed">Dismiss (D)</button>
          <button class="btn small" data-s="pending">Reset</button>
        </div>
        <p class="muted small" style="margin-top:8px">${e.reviewed_by ? `Last reviewed by ${esc(e.reviewed_by)} ${esc(ago(e.reviewed_at))}.` : "Not reviewed yet."}
          Confirming records that the clip warrants follow-up under your exam regulations; it does not decide an outcome.</p>
      </div>
    </div>`, false);
  const go = (j) => { if (list[j]) openFlag(list[j].id); };
  $("#prev", c).onclick = () => go(idx - 1);
  $("#next", c).onclick = () => go(idx + 1);
  const save = async (status) => {
    try {
      const updated = await api(`/api/events/${e.id}`, { method: "PATCH", body: { review_status: status, review_note: $("#note", c).value } });
      Object.assign(state.report.events.find((x) => x.id === e.id), updated);
      toast(status === "pending" ? "Reset" : `Marked ${status}`);
      if (status !== "pending" && list[idx + 1]) go(idx + 1); else { closeModal(); refreshReportCounts(); }
    } catch (err) { toast(err.message); }
  };
  $$("[data-s]", c).forEach((b) => (b.onclick = () => save(b.dataset.s)));
  document.onkeydown = (ev) => {
    if ($("#modal").classList.contains("hidden")) { document.onkeydown = null; return; }
    if (ev.target.tagName === "TEXTAREA" || ev.target.tagName === "INPUT") return;
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;  // Ctrl+C (copy) must not confirm a flag
    if (ev.key === "ArrowRight") go(idx + 1);
    else if (ev.key === "ArrowLeft") go(idx - 1);
    else if (ev.key === "c" || ev.key === "C") save("confirmed");
    else if (ev.key === "d" || ev.key === "D") save("dismissed");
    else if (ev.key === "Escape") closeModal();
  };
}

async function refreshReportCounts() {
  const scroll = window.scrollY;
  const keep = state.filter;
  state.report = await api(`/api/sessions/${state.report.session.id}/report`);
  state.filter = keep;
  renderReport();
  window.scrollTo(0, scroll);
}

// ------------------------------------------------------------------ rooms & cameras
const BRANDS = {
  hikvision: { name: "Hikvision (camera, DVR or NVR)", url: (o) => `rtsp://\${${o.uv}}:\${${o.pv}}@${o.ip}:${o.port}/Streaming/Channels/${o.ch}0${o.sub ? 2 : 1}` },
  dahua: { name: "Dahua (camera, DVR or NVR)", url: (o) => `rtsp://\${${o.uv}}:\${${o.pv}}@${o.ip}:${o.port}/cam/realmonitor?channel=${o.ch}&subtype=${o.sub ? 1 : 0}` },
  uniview: { name: "Uniview", url: (o) => `rtsp://\${${o.uv}}:\${${o.pv}}@${o.ip}:${o.port}/unicast/c${o.ch}/s${o.sub ? 1 : 0}/live` },
  axis: { name: "Axis", url: (o) => `rtsp://\${${o.uv}}:\${${o.pv}}@${o.ip}/axis-media/media.amp` },
  usb: { name: "Capture card / USB (analog CCTV via HDMI or BNC)", url: (o) => `usb:${o.ch - 1}` },
  cloud: { name: "Sent to the cloud stream receiver (all-in-cloud setup)", url: (o) => `rtsp://\${STREAM_READ_USER}:\${STREAM_READ_PASS}@streams:8554/${o.stream}` },
};

async function viewRooms() {
  const [rooms, cams, sites] = await Promise.all([api("/api/rooms"), api("/api/cameras"), api("/api/sites")]);
  state.rooms = rooms;
  const v = $("#view");
  v.innerHTML = `
    <div class="page-head"><div><h1>Rooms &amp; cameras</h1><div class="muted">Each room is analysed by one edge box. Camera passwords stay on the edge box as <span class="mono">\${VARIABLES}</span>.</div></div>
      <button class="btn primary" id="add-room">Add room</button></div>
    ${rooms.length ? rooms.map((r) => `<div class="panel">
      <div class="page-head" style="margin-bottom:10px"><div><h2 style="margin:0">${esc(r.name)}</h2><div class="muted small">${esc(r.building)}${r.capacity ? ` · capacity ${r.capacity}` : ""} · ${r.site_name ? `edge box: ${esc(r.site_name)}` : `<span class="error">no edge box assigned</span>`}</div></div>
        <div class="row"><button class="btn small" data-room="${r.id}">Edit room</button><button class="btn small primary" data-addcam="${r.id}">Add camera</button></div></div>
      ${cams.filter((c) => c.room_id === r.id).length ? `<table><tr><th>Camera</th><th>Source</th><th>Faces students from</th><th>Overrides</th><th></th></tr>
        ${cams.filter((c) => c.room_id === r.id).map((c) => `<tr><td><b>${esc(c.name)}</b> ${c.enabled ? "" : `<span class="chip">disabled</span>`}</td><td class="mono">${esc(c.source)}</td><td>${esc(c.view)}</td>
          <td class="mono small">${Object.keys(c.settings || {}).length ? esc(JSON.stringify(c.settings)) : "–"}</td>
          <td style="text-align:right"><button class="btn small" data-cam="${c.id}">Edit</button></td></tr>`).join("")}</table>` : `<div class="muted">No cameras yet.</div>`}
    </div>`).join("") : `<div class="panel empty">No rooms yet. Add the exam halls and classrooms that have cameras.</div>`}`;
  $("#add-room").onclick = () => roomForm(null, sites);
  $$("[data-room]").forEach((b) => (b.onclick = () => roomForm(rooms.find((r) => r.id === +b.dataset.room), sites)));
  $$("[data-addcam]").forEach((b) => (b.onclick = () => cameraForm(null, +b.dataset.addcam)));
  $$("[data-cam]").forEach((b) => (b.onclick = () => { const c = cams.find((x) => x.id === +b.dataset.cam); cameraForm(c, c.room_id); }));
}

function roomForm(r, sites) {
  const c = modal(`<h2>${r ? "Edit room" : "Add room"}</h2><form class="form" id="rf">
    <div class="two"><label>Name (as used in the timetable)<input name="name" required value="${esc(r?.name)}"></label>
    <label>Building<input name="building" value="${esc(r?.building)}"></label></div>
    <div class="two"><label>Capacity<input type="number" name="capacity" value="${r?.capacity ?? ""}"></label>
    <label>Edge box that analyses it<select name="site_id"><option value="">— none —</option>${sites.map((s) => `<option value="${s.id}" ${r?.site_id === s.id ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select></label></div>
    <div class="row"><button class="btn primary">Save</button><button type="button" class="btn" onclick="closeModal()">Cancel</button>
    ${r ? `<button type="button" class="btn danger" id="del-room" style="margin-left:auto">Delete room</button>` : ""}</div>
    <p class="error" id="rferr"></p></form>`);
  $("#rf", c).onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = { name: f.name.value.trim(), building: f.building.value.trim(), capacity: f.capacity.value ? +f.capacity.value : null, site_id: f.site_id.value ? +f.site_id.value : null };
    try { await api(r ? `/api/rooms/${r.id}` : "/api/rooms", { method: r ? "PUT" : "POST", body }); closeModal(); viewRooms(); }
    catch (err) { $("#rferr").textContent = err.message; }
  };
  if (r) $("#del-room", c).onclick = async () => {
    if (!confirm("Delete this room, its cameras and its exams?")) return;
    await api(`/api/rooms/${r.id}`, { method: "DELETE" }); closeModal(); viewRooms();
  };
}

function cameraForm(cam, roomId) {
  const c = modal(`<h2>${cam ? "Edit camera" : "Add camera"}</h2><form class="form" id="cf">
    <div class="two"><label>Name<input name="name" required value="${esc(cam?.name)}" placeholder="LT1 front left"></label>
    <label>The camera sees students from the…<select name="view">
      <option value="front" ${cam?.view === "front" ? "selected" : ""}>front (sees faces — best)</option>
      <option value="side" ${cam?.view === "side" ? "selected" : ""}>side</option>
      <option value="back" ${cam?.view === "back" ? "selected" : ""}>back (no head-turn detection)</option></select></label></div>
    <details ${cam ? "" : "open"}><summary class="muted">Build the stream address</summary>
      <div class="form" style="margin-top:10px">
        <div class="two"><label>Make<select name="brand">${Object.entries(BRANDS).map(([k, b]) => `<option value="${k}">${b.name}</option>`).join("")}</select></label>
        <label>IP address of camera or recorder<input name="ip" placeholder="192.168.1.64"></label></div>
        <div class="three"><label>Port<input name="port" value="554"></label><label>Channel (DVR/NVR input, 1 for a camera)<input name="ch" type="number" min="1" value="1"></label>
        <label>Stream<select name="sub"><option value="">Main (sharper)</option><option value="1">Sub (lighter)</option></select></label></div>
        <div class="two"><label>Username variable on the edge box<input name="uv" value="CAM_USER"></label><label>Password variable on the edge box<input name="pv" value="CAM_PASS"></label></div>
        <label>Stream name, for video sent to the cloud receiver (letters, digits, dashes)<input name="stream" placeholder="lt1-front"></label>
        <button type="button" class="btn small" id="build">Use this address ↓</button>
      </div></details>
    <label>Stream address<input name="source" class="mono" required value="${esc(cam?.source)}" placeholder="rtsp://\${CAM_USER}:\${CAM_PASS}@192.168.1.64:554/Streaming/Channels/101"></label>
    <label>Detection overrides for this camera (JSON, optional)<textarea name="settings" class="mono" placeholder='{"head_turn_threshold": 0.28, "ignore_zones": [[[0,0],[0.25,0],[0.25,0.3],[0,0.3]]]}'>${cam && Object.keys(cam.settings || {}).length ? esc(JSON.stringify(cam.settings, null, 1)) : ""}</textarea></label>
    <label style="flex-direction:row;align-items:center;gap:8px;color:var(--ink)"><input type="checkbox" name="enabled" style="width:auto" ${!cam || cam.enabled ? "checked" : ""}> Enabled</label>
    <div class="row"><button class="btn primary">Save</button><button type="button" class="btn" onclick="closeModal()">Cancel</button>
    ${cam ? `<button type="button" class="btn danger" id="del-cam" style="margin-left:auto">Delete camera</button>` : ""}</div>
    <p class="muted small">Test the address on the edge box with <span class="mono">python -m agent probe "&lt;address&gt;"</span>.</p>
    <p class="error" id="cferr"></p></form>`);
  const f = $("#cf", c);
  $("#build", c).onclick = () => {
    const stream = f.stream.value.trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "room-camera";
    const o = { ip: f.ip.value.trim() || "IP", port: f.port.value || 554, ch: +f.ch.value || 1, sub: !!f.sub.value, uv: f.uv.value || "CAM_USER", pv: f.pv.value || "CAM_PASS", stream };
    f.source.value = BRANDS[f.brand.value].url(o);
  };
  f.onsubmit = async (e) => {
    e.preventDefault();
    let settings = {};
    if (f.settings.value.trim()) { try { settings = JSON.parse(f.settings.value); } catch { $("#cferr").textContent = "Overrides must be valid JSON"; return; } }
    const body = { room_id: roomId, name: f.name.value.trim(), source: f.source.value.trim(), view: f.view.value, enabled: f.enabled.checked, settings };
    try { await api(cam ? `/api/cameras/${cam.id}` : "/api/cameras", { method: cam ? "PUT" : "POST", body }); closeModal(); viewRooms(); }
    catch (err) { $("#cferr").textContent = err.message; }
  };
  if (cam) $("#del-cam", c).onclick = async () => {
    if (!confirm("Delete this camera?")) return;
    await api(`/api/cameras/${cam.id}`, { method: "DELETE" }); closeModal(); viewRooms();
  };
}

// ------------------------------------------------------------------ edge boxes
async function viewSites() {
  const sites = await api("/api/sites");
  const v = $("#view");
  v.innerHTML = `<div class="page-head"><div><h1>Edge boxes</h1><div class="muted">Computers that read the cameras during exams and upload flags and clips: boxes on campus, or the cloud analyser.</div></div>
    <button class="btn primary" id="add-site">Add edge box</button></div>
    <div class="panel" style="padding:0">${sites.length ? `<table><tr><th>Name</th><th>Status</th><th>Last seen</th><th>Version</th><th>Uploads waiting</th><th>Cameras now</th><th></th></tr>
      ${sites.map((s) => {
        const cams = (s.status && s.status.cameras) || [];
        return `<tr><td><b>${esc(s.name)}</b><div class="muted small">key eg_${esc(s.key_prefix)}_…</div></td>
        <td><span class="chip ${s.online ? "online" : "offline"}"><span class="dot"></span>${s.online ? "online" : "offline"}</span></td>
        <td>${esc(ago(s.last_seen_at))}</td><td>${esc(s.agent_version || "–")}</td><td>${s.status && s.status.queue_depth != null ? s.status.queue_depth : "–"}</td>
        <td class="small">${cams.length ? cams.map((c) => `cam ${esc(c.camera_id)}: <span class="chip ${esc(c.state)}">${esc(c.state)}</span> ${c.fps ? `${esc(c.fps)} fps` : ""} ${c.error ? `<span class="error">${esc(c.error)}</span>` : ""}`).join("<br>") : `<span class="muted">idle</span>`}</td>
        <td style="text-align:right;white-space:nowrap"><button class="btn small" data-rot="${s.id}">New key</button> <button class="btn small danger" data-dels="${s.id}">Delete</button></td></tr>`;
      }).join("")}</table>` : `<div class="empty">No edge boxes yet.</div>`}</div>`;
  $("#add-site").onclick = () => {
    const c = modal(`<h2>Add edge box</h2><form class="form" id="sf"><label>Name<input name="name" required placeholder="Science block server room"></label>
      <label>Notes<input name="notes" placeholder="Location, IP, who looks after it"></label>
      <div class="row"><button class="btn primary">Create</button><button type="button" class="btn" onclick="closeModal()">Cancel</button></div><p class="error" id="sferr"></p></form>`);
    $("#sf", c).onsubmit = async (e) => {
      e.preventDefault();
      try { const s = await api("/api/sites", { method: "POST", body: { name: e.target.name.value, notes: e.target.notes.value } }); showKey(s); }
      catch (err) { $("#sferr").textContent = err.message; }
    };
  };
  $$("[data-rot]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Issue a new key? The box stops working until you update its .env.")) return;
    showKey(await api(`/api/sites/${b.dataset.rot}/rotate-key`, { method: "POST" }));
  }));
  $$("[data-dels]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Delete this edge box?")) return;
    await api(`/api/sites/${b.dataset.dels}`, { method: "DELETE" }); viewSites();
  }));
}

function showKey(s) {
  modal(`<h2>Key for ${esc(s.name)}</h2><p>Copy it now: it is shown only once.</p><div class="key-box mono" id="k">${esc(s.api_key)}</div>
    <p class="muted">On the edge box, put these lines in <span class="mono">edge/.env</span>, then start it with <span class="mono">docker compose up -d</span>:</p>
    <pre class="snippet">CLOUD_URL=${esc(location.origin)}\nEDGE_API_KEY=${esc(s.api_key)}\nCAM_USER=...\nCAM_PASS=...</pre>
    <p class="muted">Then assign rooms to this box under Rooms &amp; cameras.</p>
    <div class="row"><button class="btn" id="copy">Copy key</button><button class="btn primary" id="done">Done</button></div>`);
  $("#copy").onclick = async () => { await navigator.clipboard.writeText(s.api_key); toast("Copied"); };
  $("#done").onclick = () => { closeModal(); viewSites(); };
}

// ------------------------------------------------------------------ users and audit
async function viewUsers() {
  const users = await api("/api/users");
  const v = $("#view");
  v.innerHTML = `<div class="page-head"><div><h1>Users</h1><div class="muted">Admins manage rooms, cameras and the timetable. Reviewers open reports and review flags.</div></div>
    <button class="btn primary" id="add-user">Add user</button></div>
    <div class="panel" style="padding:0"><table><tr><th>Username</th><th>Name</th><th>E-mail</th><th>Role</th><th>Active</th><th></th></tr>
    ${users.map((u) => `<tr><td><b>${esc(u.username)}</b></td><td>${esc(u.full_name)}</td><td>${esc(u.email)}</td><td>${esc(u.role)}</td><td>${u.is_active ? "yes" : "no"}</td>
      <td style="text-align:right"><button class="btn small" data-u="${u.id}">Edit</button></td></tr>`).join("")}</table></div>`;
  const form = (u) => {
    const c = modal(`<h2>${u ? "Edit user" : "Add user"}</h2><form class="form" id="uf">
      <div class="two"><label>Username<input name="username" required value="${esc(u?.username)}" ${u ? "readonly" : ""}></label>
      <label>Role<select name="role"><option value="reviewer">Reviewer</option><option value="admin" ${u?.role === "admin" ? "selected" : ""}>Admin</option></select></label></div>
      <div class="two"><label>Full name<input name="full_name" value="${esc(u?.full_name)}"></label><label>E-mail<input name="email" type="email" value="${esc(u?.email)}"></label></div>
      <label>${u ? "New password (leave empty to keep)" : "Password (10+ characters)"}<input name="password" type="password" ${u ? "" : "required minlength=10"}></label>
      <label style="flex-direction:row;align-items:center;gap:8px;color:var(--ink)"><input type="checkbox" name="is_active" style="width:auto" ${!u || u.is_active ? "checked" : ""}> Active</label>
      <div class="row"><button class="btn primary">Save</button><button type="button" class="btn" onclick="closeModal()">Cancel</button></div><p class="error" id="uferr"></p></form>`);
    $("#uf", c).onsubmit = async (e) => {
      e.preventDefault();
      const f = e.target;
      const body = { username: f.username.value.trim(), role: f.role.value, full_name: f.full_name.value, email: f.email.value, is_active: f.is_active.checked, password: f.password.value || null };
      try { await api(u ? `/api/users/${u.id}` : "/api/users", { method: u ? "PUT" : "POST", body }); closeModal(); viewUsers(); }
      catch (err) { $("#uferr").textContent = err.message; }
    };
  };
  $("#add-user").onclick = () => form(null);
  $$("[data-u]").forEach((b) => (b.onclick = () => form(users.find((x) => x.id === +b.dataset.u))));
}

async function viewAudit() {
  const rows = await api("/api/audit?limit=300");
  $("#view").innerHTML = `<div class="page-head"><div><h1>Audit log</h1><div class="muted">Who signed in, opened reports and reviewed flags.</div></div></div>
    <div class="panel" style="padding:0"><table><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Detail</th></tr>
    ${rows.map((a) => `<tr><td class="small">${esc(dateStr(a.at))} ${esc(timeS(a.at))}</td><td>${esc(a.actor)}</td><td>${esc(a.action.replace(/_/g, " "))}</td><td class="mono">${esc(a.target)}</td><td class="small">${esc(a.detail)}</td></tr>`).join("")}</table></div>`;
}

boot();
