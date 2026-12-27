"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => n == null ? "" : n.toLocaleString(undefined, { style: "currency", currency: "USD" });
const fmtDate = (d) => d ? new Date(d + "T00:00:00").toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "No date";
const PAGE = 50, MAX_PAGE = 500;  // MAX_PAGE: the most /api/documents returns at once
const usd = (n) => "$" + (n >= 1 || n === 0 ? (n || 0).toFixed(2) : n.toFixed(n < 0.01 ? 4 : 3));
const ktok = (n) => n >= 1e6 ? (n / 1e6).toFixed(2) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n || 0);
function usageTable(u) {
  const row = (label, d) => `<tr><td>${label}</td><td>${d.calls}</td><td>${ktok(d.input_tokens)}</td><td>${ktok(d.output_tokens)}</td><td><b>${usd(d.cost_usd)}</b></td></tr>`;
  const models = u.by_model.map((m) => row(`<span class="muted">${esc(m.model)}</span>`, m)).join("");
  const notes = [];
  if (u.all_time.failed_calls) notes.push(`${u.all_time.failed_calls} call(s) failed after being billed (refusal/truncation) — included above.`);
  if (u.all_time.unpriced_calls) notes.push(`${u.all_time.unpriced_calls} call(s) used a model with no known price and aren't in the cost.`);
  return `<table class="usage-table">
    <thead><tr><th></th><th>Calls</th><th>Input</th><th>Output</th><th>Est. cost</th></tr></thead>
    <tbody>${row("This month", u.this_month)}${row("All time", u.all_time)}${models}</tbody></table>
    ${notes.map((n) => `<div class="muted small">${esc(n)}</div>`).join("")}
    <div class="muted small">Estimates from list prices. Your exact balance is in the Claude Console → Billing.</div>`;
}

const state = {
  q: "", folder: "", type: "", correspondent: "", tag: "", year: "", date_from: "", date_to: "",
  min_amount: "", max_amount: "", review: false, trash: false, trashDays: 30, sort: "date_desc", offset: 0,
  items: [], total: 0, types: {}, current: null,
  fields: {},  // which parts of each list row are shown (⚙ Settings → Document list); missing = shown
  selecting: false, selected: new Set(), selKey: "", lastPicked: null,  // choosing several documents
  allTags: [],
};
const show = (f) => state.fields[f] !== false;

function applyListFields(fields) {
  state.fields = fields || {};
  $("#list").classList.toggle("no-thumb", !show("thumb"));
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (res.status === 401) {  // session expired or signed out elsewhere
    goToLogin();
    throw new Error("Signed out");
  }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = j.detail?.toString() || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

function goToLogin() {
  const here = location.pathname + location.search;
  location.href = (here === "/" ? "/login" : "/login?next=" + encodeURIComponent(here)) + location.hash;
}

async function signOut() {
  try { await fetch("/api/logout", { method: "POST" }); } catch {}
  location.href = "/login";
}

function openPasswordDialog() {
  const form = $("#password-form");
  form.reset();
  $("#pw-username").value = $("#account-user").textContent;  // helps password managers save the new one
  $("#password-error").hidden = true;
  $("#password-dialog").showModal();
  form.current.focus();
}

async function changePassword(e) {
  e.preventDefault();
  const form = e.target, errEl = $("#password-error");
  const fail = (msg) => { errEl.textContent = msg; errEl.hidden = false; };
  errEl.hidden = true;
  if (!form.current.value) return fail("Enter your current password.");
  if (form.new.value.length < 10) return fail("Use at least 10 characters for the new password.");
  if (form.new.value !== form.confirm.value) return fail("The new passwords don't match.");
  const btn = $("#password-save");
  btn.disabled = true;
  try {
    await api("/api/password", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: form.current.value, new_password: form.new.value }) });
    $("#password-dialog").close();
    toast("Password changed. Other devices have been signed out.");
  } catch (err) {
    fail(err.message);
  } finally {
    btn.disabled = false;
  }
}

function toast(msg, { error = false, spin = false, ttl = 4000 } = {}) {
  const el = document.createElement("div");
  el.className = "toast" + (error ? " error" : "");
  el.innerHTML = (spin ? '<span class="spinner"></span>' : "") + `<div>${msg}</div>`;
  const box = $("#toasts");
  box.append(el);
  // A popover sits in the top layer, so messages show above an open dialog (e.g. errors in Settings)
  if (box.showPopover) {
    try {
      if (box.matches(":popover-open")) box.hidePopover();
      box.showPopover();  // re-show so it's above a dialog opened since
    } catch (e) { /* older browsers: shown in the page as before */ }
  }
  const detach = el.remove.bind(el);
  el.remove = () => {
    detach();
    if (!box.children.length && box.hidePopover && box.matches(":popover-open")) box.hidePopover();
  };
  if (ttl) setTimeout(() => el.remove(), ttl);
  return el;
}

// ------------------------------------------------------------------ search
function params(extra = {}) {
  const p = new URLSearchParams();
  for (const k of ["q", "folder", "type", "correspondent", "tag", "year", "date_from", "date_to", "min_amount", "max_amount", "sort"])
    if (state[k] !== "" && state[k] != null) p.set(k, state[k]);
  if (state.review) p.set("review", "true");
  if (unfiledView()) p.set("unfiled", "true");
  if (state.trash) { p.set("trash", "true"); if (!state.q) p.set("sort", "deleted"); }
  p.set("limit", PAGE);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p;
}

// All documents lists only what isn't in a folder; a search (typed words) still looks in every folder.
const unfiledView = () => !state.folder && !state.review && !state.trash && !state.q;

// Browsers that can't show a PDF inside the page: no built-in viewer, or a phone/tablet (touch screens).
const inlinePdfUnsupported = () => navigator.pdfViewerEnabled === false || matchMedia("(pointer: coarse)").matches;

let searchSeq = 0, searchAbort = null;
async function search(append = false) {
  const seq = ++searchSeq;
  if (!append) state.offset = 0;
  searchAbort?.abort();  // a newer search replaces one still running: free the connection for it
  const ctl = searchAbort = new AbortController();
  const key = params().toString();
  // Same search as what's shown (after a move, edit, delete or new documents): reload as many as "Load more"
  // had loaded, so the list keeps its length and the page doesn't jump back to the top. A new search starts over.
  const want = !append && key === state.selKey ? Math.max(PAGE, state.items.length) : PAGE;
  let data;
  try {
    data = await api("/api/documents?" + params({ offset: state.offset, limit: Math.min(want, MAX_PAGE) }), { signal: ctl.signal });
    while (data.items.length < Math.min(want, data.total)) {  // the server returns at most MAX_PAGE at a time
      const more = await api("/api/documents?" + params({ offset: state.offset + data.items.length, limit: MAX_PAGE }),
        { signal: ctl.signal });
      if (!more.items.length) break;
      data.items = data.items.concat(more.items.slice(0, want - data.items.length));
    }
  } catch (e) {
    if (ctl.signal.aborted) return;
    throw e;
  }
  if (seq !== searchSeq) return;
  if (key !== state.selKey) { state.selKey = key; state.selected.clear(); state.lastPicked = null; }
  state.total = data.total;
  state.items = append ? state.items.concat(data.items) : data.items;
  renderList();
  renderActiveFilters();
  schedulePoll();
}

function renderList() {
  const list = $("#list");
  const focused = document.activeElement?.closest?.("#list .doc")?.dataset.id;  // keep the keyboard's place
  const anyFilter = state.q || state.folder || state.type || state.correspondent || state.tag || state.year || state.date_from ||
    state.date_to || state.min_amount || state.max_amount || state.review || state.trash;
  $("#empty").hidden = !!(state.items.length || anyFilter);
  $("#result-count").textContent = state.total || anyFilter
    ? `${state.total.toLocaleString()} document${state.total === 1 ? "" : "s"}${state.trash ? " in the trash" : ""}` : "";
  $("#trash-bar").hidden = !state.trash;
  $("#trash-note").textContent = `Documents in the trash are deleted for good ${state.trashDays} days after they were moved here.`;
  $("#btn-empty-trash").hidden = !state.items.length;
  $(".sort").hidden = state.trash && !state.q;
  const filed = Object.values(state.folderInfo || {}).reduce((n, f) => n + (f.count || 0), 0);
  if (!state.items.length && unfiledView() && !anyFilter && filed) {
    $("#empty").hidden = true;
    list.innerHTML = `<div class="empty"><h2>Everything is in a folder</h2><p>Documents you put in a folder are listed under that folder in the sidebar, not here. Search finds them in every folder.</p></div>`;
  } else if (!state.items.length && state.trash && !state.q && state.total === 0) {
    list.innerHTML = `<div class="empty"><h2>The trash is empty</h2><p>Deleted documents stay here for ${state.trashDays} days, so you can restore them.</p></div>`;
  } else if (!state.items.length && anyFilter) {
    list.innerHTML = `<div class="empty"><h2>No matches</h2><p>Try fewer words or clear some filters.</p></div>`;
  } else {
    list.innerHTML = byMonth() ? monthGroups() : state.items.map(docCard).join("");
  }
  list.classList.toggle("by-month", byMonth());
  list.classList.toggle("searching", !!state.q);
  $("#view-title").textContent = state.trash ? "Trash" : state.review ? "Needs review" : state.folder
    || (state.q ? "All folders" : "All documents");
  if (focused) list.querySelector(`.doc[data-id="${focused}"]`)?.focus({ preventScroll: true });
  $("#btn-more").hidden = state.items.length >= state.total;
  renderBulkBar();
}

// On wide screens a list in date order is grouped by month, and each row starts with its day.
const byMonth = () => SPLIT.matches && show("date") && ["date_desc", "date_asc"].includes(state.sort) && !(state.trash && !state.q);

function monthGroups() {
  let month = null;
  return state.items.map((d) => {
    const m = (d.doc_date || "").slice(0, 7);
    const head = m === month ? "" : `<h3 class="month">${m
      ? new Date(m + "-01T00:00:00").toLocaleDateString(undefined, { year: "numeric", month: "long" }) : "No date"}</h3>`;
    month = m;
    return head + docCard(d);
  }).join("");
}

function dayBlock(d) {
  if (!d.doc_date) return `<div class="day" aria-hidden="true">–</div>`;
  const date = new Date(d.doc_date + "T00:00:00");
  return `<div class="day" title="${esc(fmtDate(d.doc_date))}"><b>${date.getDate()}</b><span>${
    date.toLocaleDateString(undefined, { month: "short" })}</span></div>`;
}

const icon = (paths) => `<svg class="ico" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`;
const ICON_OK = icon('<path d="M20 6 9 17l-5-5"/>');
const ICON_WARN = icon('<path d="m21.73 18-8-14a2 2 0 0 0-3.46 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3M12 9v4M12 17h.01"/>');
const ICON_X = icon('<path d="M18 6 6 18M6 6l12 12"/>');
const ICON_MORE = icon('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>');
const ICON_LOCK = icon('<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>');
const ICON_FOLDER = icon('<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>');
const ICON_OPEN = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 01-1 1H5a1 1 0 01-1-1V7a1 1 0 011-1h5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const ICON_DELETE = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a1 1 0 001 1h8a1 1 0 001-1l1-12M9 7V4h6v3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';

const ICON_RESTORE = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M4 12a8 8 0 108-8 8 8 0 00-6.3 3.1M4 4v4h4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const daysLeft = (d) => Math.ceil((new Date(d.deleted_at).getTime() + state.trashDays * 864e5 - Date.now()) / 864e5);

function docCard(d) {
  const busy = d.status === "queued" || d.status === "processing";
  const typeLabel = state.types[d.doc_type] || "Document";
  const badges = [];
  if (busy) badges.push(`<span class="badge busy">${d.status === "queued" ? "Queued" : "Reading…"}</span>`);
  if (d.status === "error") badges.push(`<span class="badge err">Error</span>`);
  if (d.import_mode === "asis" && !busy && show("asis")) badges.push(`<span class="badge asis" title="Imported as-is: original file and name kept, not analyzed">As-is</span>`);
  if (d.ai_used && show("ai")) badges.push(`<span class="badge ai" title="${esc(d.ai_reason || "")}">AI</span>`);
  if (d.method && d.method.startsWith("ocr") && show("ocr")) badges.push(`<span class="badge ocr">OCR</span>`);
  if (d.source && !state.folder && !d.deleted_at) badges.push(`<span class="badge folder" title="In the “${esc(d.source)}” folder">${esc(d.source)}</span>`);
  if (d.needs_review && !busy && !d.deleted_at && show("review")) badges.push(`<span class="badge review">Review</span>`);
  if (d.deleted_at) {
    const days = daysLeft(d);
    badges.length = 0;
    badges.push(`<span class="badge err" title="Moved to the trash ${fmtWhen(d.deleted_at)}; deleted for good after ${state.trashDays} days">${days <= 0 ? "Deleting today" : `${days} day${days === 1 ? "" : "s"} left`}</span>`);
  }
  const thumb = busy
    ? `<div class="thumb loading"><span class="spinner"></span></div>`
    : `<div class="thumb" style="background-image:url('/api/documents/${d.id}/thumb?v=${encodeURIComponent(d.updated_at)}')"></div>`;
  const tags = !show("tags") ? "" : (d.tags || "").split(",").map((t) => t.trim()).filter(Boolean).slice(0, 6)
    .map((t) => `<span class="tag">${esc(t)}</span>`).join("");
  const title = busy ? esc(d.original_name) : esc(d.title || d.original_name);
  const snippet = !show("snippet") ? "" : d.snippet ? d.snippet.replace(/<(?!\/?mark>)/g, "&lt;") : esc(d.summary || "");
  const sub = [
    show("type") ? `<span>${esc(typeLabel)}</span>` : "",
    show("sender") && d.correspondent ? `<span>${esc(d.correspondent)}</span>` : "",
    show("date") ? `<span class="sub-date">${fmtDate(d.doc_date)}</span>` : "",
    show("added") ? `<span title="Date added">Added ${fmtDate(d.created_at.slice(0, 10))}</span>` : "",
    show("pages") && d.pages ? `<span>${d.pages} page${d.pages > 1 ? "s" : ""}</span>` : "",
  ].join("");
  const picked = state.selected.has(d.id), current = state.current?.id === d.id;
  return `<article class="doc${picked ? " selected" : ""}${current ? " current" : ""}" tabindex="0"${current ? ' aria-current="true"' : ""} data-id="${d.id}"${CAN_DRAG && !d.deleted_at ? ' draggable="true"' : ""}>
    <input type="checkbox" class="sel" tabindex="-1" aria-label="Select: ${title}"${picked ? " checked" : ""}>
    ${byMonth() ? dayBlock(d) : ""}
    ${thumb}
    <div class="doc-main">
      <div class="doc-title">${title}</div>
      <div class="doc-sub">
        ${busy ? "<span>Analyzing…</span>" : sub}
      </div>
      ${snippet ? `<div class="doc-snippet">${snippet}</div>` : ""}
      ${tags ? `<div class="doc-tags">${tags}</div>` : ""}
    </div>
    <div class="doc-right">
      ${show("amount") ? `<div class="amount">${money(d.amount)}</div>` : ""}
      <div class="badges">${badges.join("")}</div>
      <div class="doc-actions">
        <a class="act" href="/api/documents/${d.id}/file" target="_blank" rel="noopener" title="Open file" aria-label="Open file: ${title}">${ICON_OPEN}</a>
        ${d.deleted_at ? `<button type="button" class="act" data-restore title="Restore" aria-label="Restore: ${title}">${ICON_RESTORE}</button>
          <button type="button" class="act del" data-delete title="Delete forever" aria-label="Delete forever: ${title}">${ICON_DELETE}</button>`
          : busy ? "" : `<button type="button" class="act del" data-delete title="Move to trash" aria-label="Move to trash: ${title}">${ICON_DELETE}</button>`}
      </div>
    </div>
  </article>`;
}

function renderActiveFilters() {
  const f = [];
  const add = (key, label) => f.push(`<button class="chip" data-clear="${key}">${esc(label)} ${ICON_X}</button>`);
  if (state.folder) add("folder", `Folder: ${state.folder}`);
  if (state.type) add("type", state.types[state.type] || state.type);
  if (state.correspondent) add("correspondent", state.correspondent);
  if (state.tag) add("tag", "#" + state.tag);
  if (state.year) add("year", state.year);
  if (state.date_from || state.date_to) add("dates", `${state.date_from || "…"} → ${state.date_to || "…"}`);
  if (state.min_amount || state.max_amount) add("amounts", `$${state.min_amount || "0"} – $${state.max_amount || "∞"}`);
  if (state.review) add("review", "Needs review");
  if (state.trash) add("trash", "Trash");
  $("#active-filters").innerHTML = f.join("");
  $("#filter-count").textContent = f.length ? `(${f.length})` : "";
}

// ------------------------------------------------------------------ facets
async function loadFacets() {
  const f = await api("/api/facets");
  const s = f.stats;
  state.allTags = f.tags.map((t) => t.value);
  state.folders = (f.folders || []).map((x) => x.value);
  renderBulkBar();
  $("#tag-list").innerHTML = state.allTags.map((t) => `<option value="${esc(t)}">`).join("");
  $("#stats").innerHTML = `<div class="stat"><b>${s.total}</b><span>documents</span></div>`;
  $("#review-count").textContent = s.review || "";
  $("#trash-count").textContent = s.trash || "";
  state.trashDays = f.trash_days ?? state.trashDays;
  $("#f-types").innerHTML = f.types.map((t) =>
    `<button class="facet ${state.type === t.value ? "active" : ""}" data-type="${esc(t.value)}">
      <span>${esc(state.types[t.value] || t.value)}</span><span class="count">${t.count}</span></button>`).join("")
    || '<span class="muted small">—</span>';
  $("#f-years").innerHTML = f.years.map((y) =>
    `<button class="chip ${state.year === y.value ? "active" : ""}" data-year="${esc(y.value)}">${esc(y.value)}</button>`).join("")
    || '<span class="muted small">—</span>';
  $("#f-tags").innerHTML = f.tags.slice(0, 30).map((t) =>
    `<button class="chip ${state.tag === t.value ? "active" : ""}" data-tag="${esc(t.value)}">${esc(t.value)}</button>`).join("")
    || '<span class="muted small">—</span>';
  const sel = $("#f-corr");
  sel.innerHTML = `<option value="">Any sender</option>` + f.correspondents.map((c) =>
    `<option value="${esc(c.value)}" ${state.correspondent === c.value ? "selected" : ""}>${esc(c.value)} (${c.count})</option>`).join("");
  $("#corr-list").innerHTML = f.correspondents.map((c) => `<option value="${esc(c.value)}">`).join("");
  state.folderInfo = Object.fromEntries((f.folders || []).map((x) => [x.value, x]));
  $("#f-folders").innerHTML = (f.folders || []).map((x) => `<div class="folder-row">
      <button class="filter-link ${state.folder === x.value ? "active" : ""}" data-folder="${esc(x.value)}"
        ${x.watched ? 'title="Watched folder: what\'s saved to its NAS folder is listed here"' : ""}>
        <span>${esc(x.value)}</span><span class="count">${x.count || ""}</span></button>
      <button type="button" class="folder-more" data-folder-menu="${esc(x.value)}" aria-haspopup="menu" aria-expanded="false"
        aria-label="Options for the folder ${esc(x.value)}" title="Rename or delete">${ICON_MORE}</button></div>`).join("")
    + `<button class="filter-link new-folder" data-new-folder>+ New folder</button>`;
  $$("[data-quick]").forEach((b) => b.classList.toggle("active",
    b.dataset.quick === "all" ? !state.folder && !state.review && !state.trash : !!state[b.dataset.quick]));
  if (state.selKey && !state.items.length) renderList();  // an empty list's message depends on the folder counts
}

function refresh() { return Promise.all([search(), loadFacets()]); }

// ------------------------------------------------------------------ polling while processing
let pollTimer = null;
function schedulePoll() {
  clearTimeout(pollTimer);
  const busy = state.items.some((d) => d.status === "queued" || d.status === "processing")
    || (state.current && ["queued", "processing"].includes(state.current.status));
  if (busy) pollTimer = setTimeout(async () => {
    await refresh();
    if (state.current) openDoc(state.current.id, true);
  }, 2000);
  else pollTimer = setTimeout(checkChanges, 5000);
}

let lastChange = null;
async function checkChanges() {
  try {
    const c = await api("/api/changes");
    const sig = `${c.total}|${c.last}`;
    if (lastChange && sig !== lastChange.sig) {
      const added = c.total - lastChange.total;
      if (added > 0) toast(`${added} new document${added > 1 ? "s" : ""} from the scanner inbox`);
      lastChange = { sig, total: c.total };
      return refresh();  // refresh() re-schedules polling
    }
    lastChange = { sig, total: c.total };
  } catch {}
  schedulePoll();
}

// ------------------------------------------------------------------ upload
const ALLOWED = /\.(pdf|png|jpe?g|tiff?|bmp|gif|webp|heic|heif)$/i;
const BATCH = 10;

async function uploadFiles(files, mode = "analyze") {
  files = [...files].filter((f) => ALLOWED.test(f.name) && !f.name.startsWith("."));
  if (!files.length) { toast("No PDF or image files found", { error: true }); return; }
  const asis = mode === "asis";
  const folder = !state.trash && state.folder;  // viewing a folder: what's added goes into it
  const verb = asis ? "Importing" : "Uploading";
  const t = toast(`${verb} ${files.length} file${files.length > 1 ? "s" : ""}…`, { spin: true, ttl: 0 });
  const results = [];
  try {
    for (let i = 0; i < files.length; i += BATCH) {
      const fd = new FormData();
      files.slice(i, i + BATCH).forEach((f) => fd.append("files", f));
      const r = await api(`/api/upload?mode=${asis ? "asis" : "analyze"}${folder ? `&folder=${encodeURIComponent(folder)}` : ""}`, { method: "POST", body: fd });
      results.push(...r.results);
      if (files.length > BATCH) t.lastChild.textContent = `${verb} ${Math.min(i + BATCH, files.length)} / ${files.length}…`;
      if (i === 0) refresh();  // show the first ones right away
    }
  } catch (e) {
    toast(`Upload stopped after ${results.length} of ${files.length}: ${esc(e.message)}`, { error: true, ttl: 10000 });
  }
  t.remove();
  const added = results.filter((x) => x.id && !x.duplicate).length;
  const dups = results.filter((x) => x.duplicate);
  const errs = results.filter((x) => x.error);
  const where = folder ? ` to “${esc(folder)}”` : "";
  if (added) toast(asis ? `Imported ${added} document${added > 1 ? "s" : ""} as-is${where}. Indexing text for search…`
    : `Added ${added} document${added > 1 ? "s" : ""}${where}. Reading them now…`);
  if (dups.length > 3) toast(`${dups.length} files were already in the library`);
  else dups.forEach((d) => toast(`Already in library: ${esc(d.file)}`));
  errs.slice(0, 5).forEach((e) => toast(`${esc(e.file)}: ${esc(e.error)}`, { error: true, ttl: 8000 }));
  state.sort = state.q ? state.sort : "added_desc";
  $("#sort").value = state.sort;
  await refresh();
}

// ------------------------------------------------------------------ camera scan (phones)
// Each photo goes to the server, which finds the page (OpenCV, local). The person can adjust the corners and pick a
// filter; saving flattens, cleans up and combines the pages into one PDF. With HTTPS, a live camera view outlines
// the page and can take the picture by itself when the phone is held still.
const FILTERS = [["document", "Document"], ["gray", "Gray"], ["color", "Color"], ["photo", "Photo"]];
const FULL_PAGE = [[0, 0], [1, 0], [1, 1], [0, 1]];
const scan = {
  pages: [],  // [{ key, file, src, token, corners, auto, found, filter, rotate, w, h, status: busy|ready|error, error }]
  filter: localStorage.getItem("scanFilter") || "document",
  queue: Promise.resolve(),
  nextKey: 1,
};
const isTouch = () => matchMedia("(pointer: coarse)").matches;
const cornerParam = (c) => c.flat().map((v) => v.toFixed(4)).join(",");
const previewUrl = (p, size = 480) =>
  `/api/scan/pages/${p.token}/preview?c=${cornerParam(p.corners)}&filter=${p.filter}&rotate=${p.rotate}&size=${size}`;

function openScan(takePhotoNow) {
  const dlg = $("#scan-dialog");
  if (!dlg.open) dlg.showModal();
  renderScan();
  if (takePhotoNow) takePhoto();  // must run inside the tap that opened the sheet
}

function takePhoto() {
  if (liveSupported()) openLive();
  else $("#camera-input").click();
}

function renderScan() {
  const n = scan.pages.length;
  $("#scan-count").textContent = n ? `${n} page${n > 1 ? "s" : ""}` : "";
  $("#scan-take-label").textContent = n ? "Add page" : "Take photo";
  $("#scan-save").disabled = !n;
  $$("#scan-default-filter button").forEach((b) => b.classList.toggle("on", b.dataset.filter === scan.filter));
  $("#scan-pages").innerHTML = n ? scan.pages.map((p, i) => `
    <figure class="scan-page ${p.status}" data-edit="${i}">
      ${p.status === "ready" ? `<img src="${previewUrl(p)}" alt="Page ${i + 1}">` : `<img src="${p.src}" alt="Page ${i + 1}" class="raw">`}
      ${p.status === "busy" ? '<span class="scan-state"><span class="spinner"></span></span>' : ""}
      ${p.status === "error" ? `<span class="scan-state err" title="${esc(p.error)}">Tap to retry</span>` : ""}
      ${p.status === "ready" && !p.found ? '<span class="scan-flag" title="No page edges found — tap to set the corners">Check</span>' : ""}
      <figcaption>${i + 1}</figcaption>
      <button type="button" class="scan-x" data-remove="${i}" aria-label="Remove page ${i + 1}">${ICON_X}</button>
      ${i > 0 ? `<button type="button" class="scan-left" data-left="${i}" aria-label="Move page ${i + 1} earlier">◀</button>` : ""}
    </figure>`).join("")
    : `<div class="scan-empty">No pages yet</div>`;
  renderLiveCount();
}

function addScanPages(files, hint) {
  for (const f of files) {
    if (!(f.type.startsWith("image/") || /\.(heic|heif)$/i.test(f.name))) continue;
    const p = { key: scan.nextKey++, file: f, src: URL.createObjectURL(f), filter: scan.filter, rotate: 0,
                corners: FULL_PAGE, status: "busy", hint };
    scan.pages.push(p);
    detectPage(p);
  }
  renderScan();
}

function detectPage(p) {
  p.status = "busy";
  const done = scan.queue.then(async () => {
    if (!scan.pages.includes(p)) return;
    try {
      const small = await shrinkPhoto(p.file);
      if (small !== p.file) { URL.revokeObjectURL(p.src); p.file = small; p.src = URL.createObjectURL(small); }
      const fd = new FormData();
      fd.append("file", p.file, p.file.name);
      const r = await api("/api/scan/pages", { method: "POST", body: fd });
      if (!scan.pages.includes(p)) { discardToken(r.token); return; }
      Object.assign(p, { token: r.token, w: r.width, h: r.height, found: r.found, status: "ready" });
      // a live-camera outline is a better guess than "the whole photo" when the full-size photo found nothing
      p.auto = r.found || !p.hint ? r.corners : p.hint;
      p.found = r.found || !!p.hint;
      p.corners = p.auto;
    } catch (e) {
      p.status = "error";
      p.error = e.message;
    }
    renderScan();
  });
  scan.queue = done.catch(() => {});
  return done;
}

function discardToken(token) {
  if (token) fetch(`/api/scan/pages/${token}`, { method: "DELETE" }).catch(() => {});
}

function clearScan() {
  scan.pages.forEach((p) => { URL.revokeObjectURL(p.src); discardToken(p.token); });
  scan.pages = [];
}

async function shrinkPhoto(file, max = 3000, quality = 0.9) {
  // Phone photos are 3–8 MB; ~3000px JPEG keeps OCR quality and uploads fast. Falls back to the original.
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const k = Math.min(1, max / Math.max(bmp.width, bmp.height));
    if (k === 1 && file.type === "image/jpeg") { bmp.close?.(); return file; }
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    bmp.close?.();
    const blob = await new Promise((r) => c.toBlob(r, "image/jpeg", quality));
    return blob ? new File([blob], "page.jpg", { type: "image/jpeg" }) : file;
  } catch { return file; }
}

async function saveScan() {
  const btn = $("#scan-save");
  btn.disabled = true;
  btn.textContent = "Saving…";
  try {
    await scan.queue;
    const bad = scan.pages.findIndex((p) => p.status !== "ready");
    if (bad >= 0) throw new Error(`page ${bad + 1} couldn't be read — tap it to retry, or remove it`);
    const body = { pages: scan.pages.map((p) => ({ token: p.token, corners: p.corners, filter: p.filter, rotate: p.rotate })) };
    const r = await api("/api/scan/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (r.error) throw new Error(r.error);
    scan.pages.forEach((p) => URL.revokeObjectURL(p.src));
    scan.pages = [];  // the server already removed the photos
    $("#scan-dialog").close();
    toast(r.duplicate ? "That scan is already in the library" : `Saved ${r.pages}-page scan. Reading it now…`);
    state.sort = state.q ? state.sort : "added_desc";
    $("#sort").value = state.sort;
    await refresh();
  } catch (e) {
    toast("Couldn't save the scan: " + esc(e.message), { error: true, ttl: 8000 });
  } finally {
    btn.textContent = "Save document";
    btn.disabled = !scan.pages.length;
  }
}

// ---------- corner editor
const crop = { page: null, corners: null, filter: "document", rotate: 0, drag: -1, preview: false };

function openCrop(p) {
  Object.assign(crop, { page: p, corners: p.corners.map((c) => [...c]), filter: p.filter, rotate: p.rotate, drag: -1, preview: false });
  const img = $("#crop-img");
  img.src = p.src;
  $("#crop-title").textContent = `Page ${scan.pages.indexOf(p) + 1}`;
  $("#crop-dialog").showModal();
  renderCropTools();
  if (img.complete && img.naturalWidth) layoutCrop(); else img.onload = layoutCrop;
}

function renderCropTools() {
  $$("#crop-filter button").forEach((b) => b.classList.toggle("on", b.dataset.filter === crop.filter));
  $("#crop-rotation").textContent = crop.rotate ? `${crop.rotate}°` : "";
  $("#crop-preview").textContent = crop.preview ? "Edit corners" : "Preview";
  $("#crop-auto").disabled = crop.preview;
  $("#crop-full").disabled = crop.preview;
  $("#crop-box").hidden = crop.preview;
  const res = $("#crop-result");
  res.hidden = !crop.preview;
  if (crop.preview) {
    res.src = previewUrl({ ...crop.page, corners: crop.corners, filter: crop.filter, rotate: crop.rotate }, 1400);
  }
  $("#crop-hint").textContent = crop.preview ? "This is how the page will be saved."
    : "Drag the corners onto the page's corners.";
}

function layoutCrop() {
  const img = $("#crop-img"), stage = $("#crop-stage"), box = $("#crop-box");
  if (!img.naturalWidth) return;
  const k = Math.min(stage.clientWidth / img.naturalWidth, stage.clientHeight / img.naturalHeight);
  box.style.width = `${Math.floor(img.naturalWidth * k)}px`;
  box.style.height = `${Math.floor(img.naturalHeight * k)}px`;
  drawCrop();
}

function drawCrop() {
  const box = $("#crop-box"), w = box.clientWidth, h = box.clientHeight;
  const pts = crop.corners.map(([x, y]) => [x * w, y * h]);
  $("#crop-svg").setAttribute("viewBox", `-20 -20 ${w + 40} ${h + 40}`);  // the svg overhangs the photo by 20px so corner handles can be grabbed at the edges
  $("#crop-svg").innerHTML = `
    <path class="crop-shade" fill-rule="evenodd" d="M0 0H${w}V${h}H0Z M${pts.map((p) => p.join(" ")).join(" L")}Z"/>
    <polygon class="crop-line" points="${pts.map((p) => p.join(",")).join(" ")}"/>
    ${pts.map(([x, y], i) => `<circle class="crop-handle${crop.drag === i ? " active" : ""}" cx="${x}" cy="${y}" r="13"/>`).join("")}`;
}

function cropPoint(e) {
  const r = $("#crop-box").getBoundingClientRect();
  return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)), r];
}

function drawLoupe(i) {
  const loupe = $("#crop-loupe"), img = $("#crop-img");
  if (i < 0) { loupe.hidden = true; return; }
  const [x, y] = crop.corners[i], S = loupe.width, zoom = 3;
  const box = $("#crop-box"), scale = img.naturalWidth / box.clientWidth;
  const src = (S / zoom) * scale;
  const ctx = loupe.getContext("2d");
  ctx.fillStyle = "#000"; ctx.fillRect(0, 0, S, S);
  ctx.drawImage(img, x * img.naturalWidth - src / 2, y * img.naturalHeight - src / 2, src, src, 0, 0, S, S);
  ctx.strokeStyle = "#2f6fde"; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.moveTo(S / 2, 0); ctx.lineTo(S / 2, S); ctx.moveTo(0, S / 2); ctx.lineTo(S, S / 2); ctx.stroke();
  // keep the loupe away from the finger
  loupe.classList.toggle("right", x < 0.5 && y < 0.35);
  loupe.hidden = false;
}

function closeCrop(apply) {
  const p = crop.page;
  if (apply && p && scan.pages.includes(p)) {
    Object.assign(p, { corners: crop.corners, filter: crop.filter, rotate: crop.rotate, found: true });
    renderScan();
  }
  crop.page = null;
  $("#crop-loupe").hidden = true;
  $("#crop-dialog").close();
}

function initCrop() {
  const svg = $("#crop-svg");
  svg.addEventListener("pointerdown", (e) => {
    const [x, y, r] = cropPoint(e);
    let best = -1, dist = Infinity;
    crop.corners.forEach(([cx, cy], i) => {
      const d = Math.hypot((cx - x) * r.width, (cy - y) * r.height);
      if (d < dist) { dist = d; best = i; }
    });
    if (dist > 48) return;
    crop.drag = best;
    crop.grab = [crop.corners[best][0] - x, crop.corners[best][1] - y];  // no jump when grabbing off-centre
    svg.setPointerCapture(e.pointerId);
    drawCrop(); drawLoupe(best);
    e.preventDefault();
  });
  svg.addEventListener("pointermove", (e) => {
    if (crop.drag < 0) return;
    const [x, y] = cropPoint(e);
    crop.corners[crop.drag] = [Math.min(1, Math.max(0, x + crop.grab[0])), Math.min(1, Math.max(0, y + crop.grab[1]))];
    drawCrop(); drawLoupe(crop.drag);
  });
  const end = () => { crop.drag = -1; drawCrop(); drawLoupe(-1); };
  svg.addEventListener("pointerup", end);
  svg.addEventListener("pointercancel", end);
  $("#crop-filter").addEventListener("click", (e) => {
    const b = e.target.closest("[data-filter]");
    if (!b) return;
    crop.filter = b.dataset.filter;
    renderCropTools();
  });
  $("#crop-rotate").addEventListener("click", () => { crop.rotate = (crop.rotate + 90) % 360; renderCropTools(); });
  $("#crop-auto").addEventListener("click", () => { crop.corners = crop.page.auto.map((c) => [...c]); drawCrop(); });
  $("#crop-full").addEventListener("click", () => { crop.corners = FULL_PAGE.map((c) => [...c]); drawCrop(); });
  $("#crop-preview").addEventListener("click", () => { crop.preview = !crop.preview; renderCropTools(); });
  $("#crop-done").addEventListener("click", () => closeCrop(true));
  $("#crop-cancel").addEventListener("click", () => closeCrop(false));
  $("#crop-dialog").addEventListener("cancel", (e) => { e.preventDefault(); closeCrop(false); });
  window.addEventListener("resize", () => { if ($("#crop-dialog").open) layoutCrop(); });
}

// ---------- live camera
const live = { stream: null, timer: 0, busy: false, corners: null, last: null, stable: 0, armed: true, shot: null,
               auto: localStorage.getItem("scanAuto") !== "off", capturing: false };
const liveSupported = () => window.isSecureContext && !!navigator.mediaDevices?.getUserMedia;
const quadDelta = (a, b) => (a && b) ? Math.max(...a.flatMap((p, i) => [Math.abs(p[0] - b[i][0]), Math.abs(p[1] - b[i][1])])) : 1;

async function openLive() {
  const dlg = $("#live-dialog");
  if (!dlg.open) dlg.showModal();
  Object.assign(live, { corners: null, last: null, stable: 0, armed: true, shot: null });
  $("#live-error").hidden = true;
  renderLiveCount(); renderLiveAuto(); liveHint("Starting camera…");
  try {
    live.stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { facingMode: { ideal: "environment" }, width: { ideal: 3840 }, height: { ideal: 2160 } },
    });
  } catch (e) {
    liveHint("");
    $("#live-error-msg").textContent = e.name === "NotAllowedError"
      ? "Camera access was blocked. Allow it in the browser's site settings, or use the camera app."
      : `The camera couldn't start (${e.message || e.name}).`;
    $("#live-error").hidden = false;
    return;
  }
  if (!dlg.open) { stopLive(); return; }  // closed while the permission prompt was up
  const video = $("#live-video");
  video.srcObject = live.stream;
  await video.play().catch(() => {});
  liveHint("Point the camera at a page");
  liveLoop();
}

function stopLive() {
  clearTimeout(live.timer);
  live.stream?.getTracks().forEach((t) => t.stop());
  live.stream = null;
  $("#live-video").srcObject = null;
}

function closeLive() {
  stopLive();
  $("#live-dialog").close();
}

function liveHint(text) { $("#live-hint").textContent = text; $("#live-hint").hidden = !text; }

function renderLiveAuto() {
  const b = $("#live-auto");
  b.textContent = live.auto ? "Auto on" : "Auto off";
  b.classList.toggle("on", live.auto);
}

function renderLiveCount() {
  if (!$("#live-dialog")?.open) return;
  const n = scan.pages.length, last = scan.pages[n - 1];
  $("#live-done").textContent = n ? `Done (${n})` : "Done";
  const t = $("#live-thumb");
  t.style.visibility = last ? "visible" : "hidden";
  if (last) {
    const src = last.status === "ready" ? previewUrl(last, 200) : last.src;
    if (t.getAttribute("src") !== src) t.src = src;
  }
}

function videoRect() {
  const v = $("#live-video"), vw = v.videoWidth, vh = v.videoHeight;
  const k = Math.min(v.clientWidth / vw, v.clientHeight / vh);
  return { x: (v.clientWidth - vw * k) / 2, y: (v.clientHeight - vh * k) / 2, w: vw * k, h: vh * k };
}

function drawLive() {
  const svg = $("#live-svg"), v = $("#live-video");
  svg.setAttribute("viewBox", `0 0 ${v.clientWidth} ${v.clientHeight}`);
  if (!live.corners || !v.videoWidth) { svg.innerHTML = ""; return; }
  const r = videoRect();
  const pts = live.corners.map(([x, y]) => `${r.x + x * r.w},${r.y + y * r.h}`).join(" ");
  const ready = live.stable >= 2;
  svg.innerHTML = `<polygon class="live-quad${ready ? " ready" : ""}" points="${pts}"/>`;
}

function liveLoop() {
  if (!live.stream) return;
  live.timer = setTimeout(async () => {
    const v = $("#live-video");
    if (!live.stream) return;
    if (!v.videoWidth || live.capturing || document.hidden) { liveLoop(); return; }
    try {
      const k = Math.min(1, 480 / Math.max(v.videoWidth, v.videoHeight));
      const c = document.createElement("canvas");
      c.width = Math.round(v.videoWidth * k); c.height = Math.round(v.videoHeight * k);
      c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
      const blob = await new Promise((r) => c.toBlob(r, "image/jpeg", 0.7));
      const fd = new FormData();
      fd.append("file", blob, "frame.jpg");
      const r = await api("/api/scan/locate", { method: "POST", body: fd });
      if (!live.stream) return;
      onLiveDetection(r.found ? r.corners : null);
    } catch { /* a dropped frame isn't worth reporting; keep going */ }
    liveLoop();
  }, 120);
}

function onLiveDetection(corners) {
  if (!corners) {
    live.corners = null; live.last = null; live.stable = 0; live.armed = true;
    liveHint("Point the camera at a page");
    drawLive();
    return;
  }
  live.stable = quadDelta(corners, live.last) < 0.02 ? live.stable + 1 : 0;
  live.last = corners;
  // smooth the outline so it doesn't jitter
  live.corners = live.corners ? corners.map((p, i) => [0.5 * p[0] + 0.5 * live.corners[i][0], 0.5 * p[1] + 0.5 * live.corners[i][1]]) : corners;
  if (!live.armed && quadDelta(corners, live.shot) > 0.08) live.armed = true;  // moved on to another page
  drawLive();
  if (!live.armed) liveHint("Got it — next page, or tap Done");
  else if (live.auto) {
    liveHint(live.stable >= 2 ? "Hold still…" : "Hold steady over the page");
    if (live.stable >= 3) captureLive();
  } else liveHint("Tap the shutter");
}

async function captureLive() {
  const v = $("#live-video");
  if (!v.videoWidth || live.capturing) return;
  live.capturing = true;
  try {
    const c = document.createElement("canvas");
    c.width = v.videoWidth; c.height = v.videoHeight;
    c.getContext("2d").drawImage(v, 0, 0);
    const flash = $("#live-flash");
    flash.classList.remove("go"); void flash.offsetWidth; flash.classList.add("go");
    navigator.vibrate?.(30);
    const blob = await new Promise((r) => c.toBlob(r, "image/jpeg", 0.92));
    if (!blob) throw new Error("no image");
    live.shot = live.last; live.armed = false; live.stable = 0;
    addScanPages([new File([blob], "page.jpg", { type: "image/jpeg" })], live.last || undefined);
    liveHint("Got it — next page, or tap Done");
  } catch (e) {
    toast("Couldn't take the photo: " + esc(e.message), { error: true });
  } finally {
    live.capturing = false;
  }
}

function initLive() {
  $("#live-shutter").addEventListener("click", captureLive);
  $("#live-done").addEventListener("click", closeLive);
  $("#live-auto").addEventListener("click", () => {
    live.auto = !live.auto;
    localStorage.setItem("scanAuto", live.auto ? "on" : "off");
    live.armed = true; live.stable = 0;
    renderLiveAuto();
  });
  const useApp = () => { closeLive(); $("#camera-input").click(); };
  $("#live-app").addEventListener("click", useApp);
  $("#live-error-app").addEventListener("click", useApp);
  $("#live-dialog").addEventListener("cancel", (e) => { e.preventDefault(); closeLive(); });
  $("#live-video").addEventListener("loadedmetadata", drawLive);
  window.addEventListener("resize", () => { if ($("#live-dialog").open) drawLive(); });
  document.addEventListener("visibilitychange", () => {
    // iOS stops the camera when the app is in the background; restart it on return
    if (!document.hidden && $("#live-dialog").open && live.stream && !live.stream.active) { stopLive(); openLive(); }
  });
}

function initScan() {
  initCrop();
  initLive();
  $("#btn-camera").addEventListener("click", () => openScan(true));
  $("#scan-take").addEventListener("click", takePhoto);
  $("#scan-photos").addEventListener("click", () => $("#photos-input").click());
  $("#camera-input").addEventListener("change", (e) => { addScanPages(e.target.files); e.target.value = ""; });
  $("#photos-input").addEventListener("change", (e) => { addScanPages(e.target.files); e.target.value = ""; });
  $("#scan-default-filter").addEventListener("click", (e) => {
    const b = e.target.closest("[data-filter]");
    if (!b) return;
    scan.filter = b.dataset.filter;
    localStorage.setItem("scanFilter", scan.filter);
    scan.pages.forEach((p) => { p.filter = scan.filter; });  // applies to all pages; adjust single pages by tapping them
    renderScan();
  });
  $("#scan-pages").addEventListener("click", (e) => {
    const rm = e.target.closest("[data-remove]"), left = e.target.closest("[data-left]"), edit = e.target.closest("[data-edit]");
    if (rm) {
      const [p] = scan.pages.splice(+rm.dataset.remove, 1);
      URL.revokeObjectURL(p.src); discardToken(p.token);
    } else if (left) {
      const i = +left.dataset.left;
      [scan.pages[i - 1], scan.pages[i]] = [scan.pages[i], scan.pages[i - 1]];
    } else if (edit) {
      const p = scan.pages[+edit.dataset.edit];
      if (p.status === "error") detectPage(p);
      else if (p.status === "ready") openCrop(p);
      else return;
    } else return;
    renderScan();
  });
  $("#scan-save").addEventListener("click", saveScan);
  $("#scan-cancel").addEventListener("click", () => {
    if (scan.pages.length && !confirm(`Discard ${scan.pages.length} scanned page${scan.pages.length > 1 ? "s" : ""}?`)) return;
    clearScan();
    $("#scan-dialog").close();
    if (location.hash === "#scan") history.replaceState(null, "", location.pathname);
  });
  $("#scan-dialog").addEventListener("cancel", (e) => { if (scan.pages.length) e.preventDefault(); });  // Esc won't lose pages
}

// ------------------------------------------------------------------ detail drawer
// Wide screens show the open document beside the list (the "reader"); on others it slides over it.
const SPLIT = matchMedia("(min-width: 1180px)");
const readerClosed = () => { try { return localStorage.getItem("dm-reader") === "closed"; } catch (e) { return false; } };
function rememberReader(open) { try { localStorage.setItem("dm-reader", open ? "open" : "closed"); } catch (e) { /* private mode */ } }

function layoutReader() {
  const open = !!state.current, split = open && SPLIT.matches;
  const before = document.body.classList.contains("reading");
  document.body.classList.toggle("reading", split);
  $("#drawer-backdrop").hidden = !open || split;
  $$("#list .doc").forEach((c) => {
    const on = state.current?.id === +c.dataset.id;
    c.classList.toggle("current", on);
    if (on) c.setAttribute("aria-current", "true"); else c.removeAttribute("aria-current");
  });
  if (split && !before) $("#list .doc.current")?.scrollIntoView({ block: "nearest" });
}

// The details as first shown: tells whether something was typed, and which fields to send when saving.
let shownDetails = null;
const readDetails = () => {
  const f = $("#d-form");
  return Object.fromEntries(["title", "doc_type", "doc_date", "correspondent", "amount", "account", "tags", "summary", "notes"]
    .map((k) => [k, f[k].value]));
};
const unsaved = () => !!state.current && !!shownDetails && JSON.stringify(readDetails()) !== JSON.stringify(shownDetails);
const mayLeave = () => !unsaved() || confirm("Discard the changes you made to this document?");

// With the reader open, show the first document of a view that was just chosen.
function followList() {
  if (!SPLIT.matches || readerClosed() || state.selecting || unsaved()) return;
  if (state.current && state.items.some((d) => d.id === state.current.id)) return;
  if (state.items.length) openDoc(state.items[0].id);
  else closeDoc();
}

// Same rules as make_filename in app/analyze.py, to show the new name while typing. The server has the last word
// (it adds a number if the name is taken).
function newFileName(v, ext) {
  const slug = (s) => (s.replace(/[^\p{L}\p{N}_\s&-]/gu, "").trim().replace(/[\s_]+/g, "-").slice(0, 40).replace(/^-+|-+$/g, "")) || "Unknown";
  const parts = [v.doc_date || "undated", slug(v.correspondent.trim() || "Unknown"), slug(state.types[v.doc_type] || "Document")];
  if (v.amount !== "" && ["invoice", "receipt", "utility_bill"].includes(v.doc_type)) parts.push((+v.amount).toFixed(2));
  return parts.join("_") + (ext || "").toLowerCase();
}

function renderNewName() {
  const d = state.current;
  if (!d) return;
  const v = readDetails();
  const same = shownDetails && ["doc_date", "correspondent", "doc_type", "amount"].every((k) => v[k] === shownDetails[k]);
  $("#d-newname").textContent = same || !$("#d-form").auto_rename.checked ? d.stored_name : newFileName(v, d.ext);
}

// Why a document is marked Review, in plain words, from what's known about it.
function reviewReason(d) {
  if (d.error) return "";
  if (d.ocr_confidence != null && d.ocr_confidence < 0.6) return "The scan is hard to read.";
  const missing = [!d.doc_date && "date", !d.correspondent && "sender"].filter(Boolean);
  return missing.length ? `No ${missing.join(" or ")} was found.` : "Some of them are a best guess.";
}

// ------------------------------------------------------------------ highlighting where a detail was read
const FIELD_NAMES = { doc_type: "type", doc_date: "date", correspondent: "sender", amount: "amount", account: "account number" };
const HINT = "Select a field to see where it was read.";
let places = { key: "", data: null };  // the last document's answer, as a promise
let highlighted = "";

function clearHighlight() {
  highlighted = "";
  $$("#d-preview .hit").forEach((h) => h.remove());
  $("#d-found").textContent = SPLIT.matches && $("#d-preview .page") ? HINT : "";
}

async function highlight(name) {
  const d = state.current;
  if (!d || !SPLIT.matches || !FIELD_NAMES[name] || !$("#d-preview .page")) return clearHighlight();
  if (highlighted === name) return;
  clearHighlight();
  highlighted = name;
  const label = FIELD_NAMES[name], found = $("#d-found"), key = `${d.id}:${d.updated_at}`;
  if (d[name] == null || d[name] === "") { found.textContent = `No ${label} was read from this document.`; return; }
  if (places.key !== key) places = { key, data: api(`/api/documents/${d.id}/places`) };
  found.textContent = "Looking for it on the page…";
  let where;
  try { where = (await places.data)[name]; } catch (e) { if (places.key === key) places.key = ""; }
  if (state.current?.id !== d.id || highlighted !== name) return;  // moved on while waiting
  const page = where && $$("#d-preview .page")[where.page];
  if (!page) { found.textContent = `Couldn't point to the ${label} on the page.`; return; }
  const hit = document.createElement("span"), [x, y, w, h] = where.box;
  hit.className = "hit";
  Object.assign(hit.style, { left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%` });
  page.append(hit);
  const box = $("#d-preview"), top = hit.getBoundingClientRect().top - box.getBoundingClientRect().top;
  if (top < 0 || top > box.clientHeight - 40) box.scrollTop += top - box.clientHeight / 3;
  found.textContent = d.pages > 1 ? `Highlighted on page ${where.page + 1} of ${d.pages}.` : "Highlighted on the page.";
}

function renderPreview(d) {
  const pv = $("#d-preview"), url = `/api/documents/${d.id}/file`, v = encodeURIComponent(d.updated_at);
  // Phones block a PDF inside the page (Android Chrome) or show only its first page (iPhone), and the browser's own
  // viewer can't show highlights: use images of the pages, drawn on the server at this screen's resolution.
  if (d.ext === ".pdf" && (SPLIT.matches || inlinePdfUnsupported())) {
    const w = Math.min(2400, Math.max(200, Math.ceil((pv.clientWidth || innerWidth) * (window.devicePixelRatio || 1) / 200) * 200));
    pv.innerHTML = `<div class="pages">${Array.from({ length: d.pages || 1 }, (_, i) =>
      `<div class="page"><img src="/api/documents/${d.id}/page/${i}?w=${w}&v=${v}" alt="Page ${i + 1}" loading="${i < 2 ? "eager" : "lazy"}"></div>`).join("")}</div>`;
  } else {
    pv.innerHTML = d.ext === ".pdf" ? `<iframe src="${url}#view=FitH" title="Preview"></iframe>`
      : `<div class="pages"><div class="page photo"><img src="${url}" alt="Document preview"></div></div>`;
  }
  pv.scrollTop = 0;
  clearHighlight();
}

function setZoom(on) {
  $("#drawer").classList.toggle("zoomed", on);
  $("#d-zoom").setAttribute("aria-pressed", String(on));
  $("#d-zoom").textContent = on ? "Smaller page" : "Larger page";
  if (state.current) renderPreview(state.current);  // draw the pages again at the new size
}

let openSeq = 0;
async function openDoc(id, silent = false) {
  const seq = silent ? openSeq : ++openSeq;
  let d;
  try { d = await api(`/api/documents/${id}`); } catch (e) { if (seq === openSeq) toast(esc(e.message), { error: true }); return; }
  if (seq !== openSeq) return;  // another document was opened (or this one closed) while this one loaded
  const prev = state.current;
  state.current = d;
  if (location.hash !== `#doc=${d.id}`) history.replaceState(null, "", `#doc=${d.id}`);
  const drawer = $("#drawer");
  if (!silent || !drawer.classList.contains("open")) {
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
  }
  layoutReader();
  const busy = d.status === "queued" || d.status === "processing";
  $("#d-title").textContent = busy ? d.original_name : (d.title || d.original_name);
  $("#d-filename").textContent = busy ? "Analyzing…" : `${d.stored_name}  ·  originally “${d.original_name}”`;

  // Only reload the preview when the file changed (avoids flicker while polling)
  const fileKey = `${d.id}:${d.stored_path}:${d.pages}:${SPLIT.matches}`;
  const pv = $("#d-preview");
  if (pv.dataset.key !== fileKey) {
    pv.dataset.key = fileKey;
    renderPreview(d);
  }
  $("#d-download").href = `/api/documents/${d.id}/file?download=true`;
  $("#d-open").href = `/api/documents/${d.id}/file`;

  // Status / provenance
  const facts = [];
  const methodLabel = { text: "Embedded text", ocr: "Local OCR", mixed: "Text + local OCR" };
  if (d.source) facts.push(`From the “${esc(d.source)}” folder`);
  if (d.method) facts.push(methodLabel[d.method.replace("+ai", "")] + (d.method.endsWith("+ai") ? " + AI" : ""));
  if (d.ocr_confidence != null) facts.push(`OCR confidence ${Math.round(d.ocr_confidence * 100)}%`);
  if (d.confidence != null) facts.push(`Match confidence ${Math.round(d.confidence * 100)}%`);
  if (d.ai_usage?.calls) facts.push(`AI cost ${usd(d.ai_usage.cost_usd)} (${d.ai_usage.calls} call${d.ai_usage.calls > 1 ? "s" : ""}, ${ktok(d.ai_usage.input_tokens + d.ai_usage.output_tokens)} tokens)`);
  let cls = "", headline = "Analyzed on this computer";
  if (busy) { headline = '<span class="spinner"></span> Reading document…'; }
  else if (d.status === "error") { cls = "warn"; headline = "Processing failed"; }
  else if (d.import_mode === "asis") { headline = "Imported as-is — original file and name kept, no AI. Details come from the filename and PDF metadata."; }
  else if (d.ai_used) { cls = "ai"; headline = `AI-assisted — ${esc(d.ai_reason || "")}`; }
  else if (d.needs_review) { cls = "warn"; headline = `<b>Please check these details.</b> ${reviewReason(d)}`; }
  if (d.deleted_at) {
    const gone = new Date(new Date(d.deleted_at).getTime() + state.trashDays * 864e5);
    cls = "warn";
    headline = `In the trash — deleted for good on ${gone.toLocaleDateString(undefined, { month: "short", day: "numeric" })}.
      <button type="button" class="btn subtle small-btn" id="d-restore">Restore</button>`;
  }
  $("#d-status").innerHTML = `<div class="status-box ${cls}"><div>${headline}</div>
    ${d.error ? `<div class="small">${esc(d.error)}</div>` : ""}
    <div class="facts">${facts.map(esc).join("<span>·</span>")}</div></div>`;

  // Form (don't clobber the user's typing while polling)
  const form = $("#d-form");
  if (!silent || !prev || prev.id !== d.id || prev.status !== d.status) {
    form.title.value = d.title || "";
    form.doc_type.value = d.doc_type || "other";
    form.doc_date.value = d.doc_date || "";
    form.correspondent.value = d.correspondent || "";
    form.amount.value = d.amount ?? "";
    form.account.value = d.account || "";
    form.tags.value = d.tags || "";
    form.summary.value = d.summary || "";
    form.notes.value = d.notes || "";
    form.auto_rename.checked = d.import_mode !== "asis";
    $("#d-text").textContent = d.content || "(no text extracted)";
    shownDetails = readDetails();
    if (!silent) clearHighlight();
  }
  renderNewName();
  $("#d-save").textContent = d.needs_review && d.status === "done" ? "Looks right, file it" : "Save";
  $$("#d-form input, #d-form select, #d-form textarea, #d-form button, [data-reprocess]")
    .forEach((el) => (el.disabled = busy || !!d.deleted_at));
  $("#d-delete").disabled = busy;
  $("#d-delete").textContent = d.deleted_at ? "Delete forever" : "Move to trash";
  schedulePoll();
}

function closeDoc() {
  openSeq++;
  shownDetails = null;
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#d-preview").innerHTML = "";
  $("#d-preview").dataset.key = "";
  state.current = null;
  layoutReader();
  history.replaceState(null, "", location.pathname + location.search);
}

async function saveDoc(e) {
  e.preventDefault();
  const f = e.target;
  // Send only what was changed here: the list stays usable beside the form, so tags, say, may have been changed there.
  const now = readDetails(), body = { auto_rename: f.auto_rename.checked };
  for (const k of Object.keys(now)) if (now[k] !== shownDetails?.[k]) body[k] = now[k];
  if (body.doc_date === "") body.doc_date = null;
  if (body.amount === "") { delete body.amount; body.clear_amount = true; }
  else if (body.amount !== undefined) body.amount = parseFloat(body.amount);
  const id = state.current.id, reviewed = state.current.needs_review && state.current.status === "done";
  const at = state.items.findIndex((x) => x.id === id);
  try {
    const d = await api(`/api/documents/${id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    toast(`Saved${body.auto_rename ? ` as ${esc(d.stored_name)}` : ""}`);
    if (state.current?.id === id) shownDetails = now;  // saved: nothing left to lose
    await refresh();
    if (state.current?.id !== id) return;  // another document was opened meanwhile
    // Checked one off: go on to the next that needs it, from here down, then from the top
    const next = reviewed && SPLIT.matches && [...state.items.slice(Math.max(at, 0)), ...state.items]
      .find((x) => x.needs_review && x.status === "done" && x.id !== id);
    openDoc(next ? next.id : id, false);
  } catch (err) { toast("Save failed: " + esc(err.message), { error: true }); }
}

async function reprocess(mode) {
  const id = state.current.id;
  try {
    await api(`/api/documents/${id}/reprocess?mode=${mode}`, { method: "POST" });
    toast({ ai: "Sending to AI for a closer look…", asis: "Restoring original name and details…" }[mode] || "Re-analyzing locally…");
    await refresh();
    openDoc(id, false);
  } catch (e) { toast(esc(e.message), { error: true, ttl: 8000 }); }
}

// Delete moves to the trash (with Undo). In the trash, delete is permanent and asks first.
async function deleteDoc(d = state.current) {
  if (!d) return;
  const name = d.title || d.original_name;
  if (d.deleted_at && !confirm(`Delete “${name}” forever? This can't be undone.`)) return;
  try {
    await api(`/api/documents/${d.id}${d.deleted_at ? "?permanent=true" : ""}`, { method: "DELETE" });
    const at = state.items.findIndex((x) => x.id === d.id), wasOpen = state.current?.id === d.id;
    if (wasOpen && !SPLIT.matches) closeDoc();
    if (d.deleted_at) toast("Deleted forever");
    else toast(`Moved “${esc(name)}” to the trash <button type="button" class="toast-btn" data-undo="${d.id}">Undo</button>`, { ttl: 8000 });
    await refresh();
    if (wasOpen && state.current?.id === d.id) {  // beside the list: show the one that took its place
      const next = state.items[Math.min(Math.max(at, 0), state.items.length - 1)];
      shownDetails = null;
      if (next) openDoc(next.id); else closeDoc();
    }
  } catch (e) { toast(esc(e.message), { error: true }); }
}

async function restoreDoc(id) {
  try {
    const d = await api(`/api/documents/${id}/restore`, { method: "POST" });
    toast(`Restored “${esc(d.title || d.original_name)}”`);
    await refresh();
    if (state.current?.id === id) openDoc(id, false);
  } catch (e) { toast(esc(e.message), { error: true }); }
}

async function emptyTrash() {
  const n = state.total;
  if (!confirm(`Delete all ${n} document${n === 1 ? "" : "s"} in the trash forever? This can't be undone.`)) return;
  try {
    const r = await api("/api/trash/empty", { method: "POST" });
    if (state.current?.deleted_at) closeDoc();
    toast(`Deleted ${r.deleted} document${r.deleted === 1 ? "" : "s"} forever`);
    refresh();
  } catch (e) { toast(esc(e.message), { error: true }); }
}

// ------------------------------------------------------------------ settings
async function openSettings() {
  const s = await api("/api/settings");
  const form = $("#settings-form");
  form.querySelector(`input[name=ai_mode][value=${s.ai_mode}]`).checked = true;
  const models = s.ai_models.some((m) => m.id === s.ai_model) ? s.ai_models
    : [...s.ai_models, { id: s.ai_model, label: `${s.ai_model} (custom)`, price: null }];
  form.ai_model.innerHTML = models.map((m) =>
    `<option value="${esc(m.id)}">${esc(m.label)}${m.price ? ` · $${m.price[0]}/$${m.price[1]} per M tokens` : ""}</option>`).join("");
  form.ai_model.value = s.ai_model;
  $("#ai-model-note").textContent = "Applies to documents processed from now on. A typical one-page document costs roughly "
    + "2–5¢ on Opus, 1–2¢ on Sonnet and under 0.1¢ on Haiku.";
  renderAIKey(s.ai_key);
  form.watch_enabled.checked = s.watch.enabled;
  form.watch_dir.value = s.watch.folder;
  const w = s.watch, li = w.last_import;
  $("#watch-status").innerHTML = [
    w.enabled ? (w.exists ? `<span class="ok">${ICON_OK} Watching</span>` : `<span class="bad">${ICON_WARN} Folder missing</span>`) : "Off",
    `${w.imported} imported${w.duplicates ? `, ${w.duplicates} duplicate${w.duplicates > 1 ? "s" : ""} skipped` : ""} since the app started`,
    w.waiting ? `${w.waiting} waiting` : "",
    li ? `last: ${esc(li.file)}` : "",
    w.last_error ? `<span class="bad">${esc(w.last_error)}</span>` : "",
  ].filter(Boolean).join(" · ");
  renderWatchFolders(s.watch);
  $("#settings-status").innerHTML = `
    <div class="${s.local_ocr ? "ok" : "bad"}">${s.local_ocr ? `${ICON_OK} Local OCR: ${esc(s.ocr_engine)}` : `${ICON_WARN} No local OCR engine — scanned documents need AI`}</div>
    <div class="${s.ai_credentials ? "ok" : "bad"}">${s.ai_credentials ? `${ICON_OK} Anthropic API key set` : `${ICON_WARN} No Anthropic API key — add one under AI assistance above`}</div>
    <div class="muted">Library: ${esc(s.data_dir)}</div>`;
  form.backup_enabled.checked = s.backup.enabled;
  form.backup_time.value = s.backup.time;
  form.backup_keep.value = s.backup.keep;
  $("#backup-check-result").hidden = true;
  renderBackup(s.backup);
  $("#account-box").hidden = !s.auth.enabled;
  $("#account-user").textContent = s.auth.username || "";
  $("#change-password").hidden = s.auth.env_managed;
  $("#account-note").hidden = !s.auth.env_managed;
  const enc = s.encryption || {};
  $("#encryption-row").hidden = !s.auth.enabled;
  $("#encryption-text").innerHTML = enc.enabled
    ? `${ICON_LOCK} Library encrypted (AES-256). Your password unlocks it after a restart.`
    : "Library not encrypted.";
  $("#show-recovery").hidden = !enc.enabled;
  $("#mfa-text").innerHTML = s.auth.mfa ? `${ICON_LOCK} Two-factor sign-in is on.` : "Two-factor sign-in is off.";
  $("#list-fields").innerHTML = Object.entries(s.list_field_labels).map(([k, label]) =>
    `<label class="check-row"><input type="checkbox" data-field="${k}"${s.list_fields[k] ? " checked" : ""}> <span>${esc(label)}</span></label>`).join("");
  $("#app-version").textContent = `Document Manager by bah software · ${s.version}${s.commit ? ` · ${s.commit}` : ""}`;
  try { $("#settings-usage").innerHTML = usageTable(await api("/api/usage")); } catch {}
  $("#settings").showModal();
}

async function saveSettings(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();  // stay open until saved, so a rejected folder path can be fixed without retyping
  const form = $("#settings-form");
  const list_fields = Object.fromEntries([...$("#list-fields").querySelectorAll("input[data-field]")]
    .map((c) => [c.dataset.field, c.checked]));
  const btn = $("#settings-save");
  btn.disabled = true;
  try {
    await api("/api/settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ai_mode: form.querySelector("input[name=ai_mode]:checked").value, ai_model: form.ai_model.value,
        watch_enabled: form.watch_enabled.checked, watch_dir: form.watch_dir.value, watch_folders: watchFolderValues(),
        backup_enabled: form.backup_enabled.checked, backup_time: form.backup_time.value,
        backup_keep: +form.backup_keep.value, backup_timezone: BROWSER_TZ, list_fields,
      }),
    });
    applyListFields(list_fields);
    // the folder being viewed was renamed: keep viewing it under its new name
    const was = (state.watchFolders || []).find((f) => f.name === state.folder);
    const now = was && watchFolderValues().find((f) => f.path === was.path);
    if (now && now.name !== state.folder) state.folder = now.name;
    $("#settings").close();
    toast("Settings saved");
    refresh();
  } catch (err) { toast("Settings not saved: " + esc(err.message), { error: true, ttl: 10000 }); }
  btn.disabled = false;
}

// ------------------------------------------------------------------ Anthropic API key
function renderAIKey(k) {
  const fromEnv = k.source === "env";
  $("#ai-key-status").textContent = fromEnv ? `· ${k.masked}, set in the compose file (ANTHROPIC_API_KEY)`
    : k.source === "settings" ? `· saved, ${k.masked}` : k.source === "profile" ? "· using the server's Anthropic sign-in" : "· not set";
  $("#ai-key-edit").hidden = fromEnv;
  $("#ai-key-note").hidden = fromEnv;
  $("#ai-key-remove").hidden = k.source !== "settings";
  $("#ai-key-save").textContent = k.source === "settings" ? "Replace key" : "Save key";
  $("#ai-key").value = "";
  $("#ai-key-error").hidden = true;
}

async function saveAIKey() {
  const err = $("#ai-key-error"), btn = $("#ai-key-save");
  err.hidden = true;
  if (!$("#ai-key").value.trim()) { err.textContent = "Paste your API key first."; err.hidden = false; return; }
  btn.disabled = true;
  btn.textContent = "Checking…";
  try {
    const k = await api("/api/settings/ai-key", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: $("#ai-key").value }) });
    renderAIKey(k);
    toast("API key checked and saved. AI assistance can be used now.");
    openSettings();
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
    btn.textContent = "Save key";
  } finally {
    btn.disabled = false;
  }
}

function initAIKey() {
  $("#ai-key-save").addEventListener("click", saveAIKey);
  $("#ai-key").addEventListener("keydown", (e) => {  // Enter saves the key, not the whole Settings form
    if (e.key === "Enter") { e.preventDefault(); saveAIKey(); }
  });
  $("#ai-key-remove").addEventListener("click", async () => {
    if (!confirm("Remove the API key? AI assistance stops until you add one again.")) return;
    renderAIKey(await api("/api/settings/ai-key/remove", { method: "POST" }));
    toast("API key removed");
    openSettings();
  });
}

// ------------------------------------------------------------------ two-factor & API tokens
const fmtUnix = (t) => t ? new Date(t * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "never";

async function secCall(path, body = {}) {
  $("#sec-error").hidden = true;
  try {
    return await api(path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("#sec-password").value, ...body }) });
  } catch (e) {
    $("#sec-error").textContent = e.message;
    $("#sec-error").hidden = false;
    if (/password/i.test(e.message)) $("#sec-password").focus();
    throw e;
  }
}

function needPassword() {
  if ($("#sec-password").value) return false;
  $("#sec-error").textContent = "Enter your password first.";
  $("#sec-error").hidden = false;
  $("#sec-password").focus();
  return true;
}

function showRecoveryCodes(codes) {
  if (!codes || !codes.length) return;
  $("#recovery-codes").textContent = codes.join("\n");
  $("#recovery-show").hidden = false;
}

async function renderSecurity() {
  const s = await api("/api/security");
  $("#mfa-text").innerHTML = s.enabled ? `${ICON_LOCK} Two-factor sign-in is on.` : "Two-factor sign-in is off.";
  $("#totp-status").innerHTML = s.totp ? `${ICON_OK} On` : "Not set up";
  $("#totp-setup").hidden = s.totp;
  $("#totp-remove").hidden = !s.totp;
  $("#passkey-list").innerHTML = s.passkeys.map((p) => `<li><span><b>${esc(p.name)}</b>
      <span class="muted">· ${esc(p.rp_id)} · added ${fmtUnix(p.created)} · last used ${fmtUnix(p.last_used)}</span></span>
      <button type="button" class="btn subtle" data-passkey-remove="${esc(p.id)}">Remove</button></li>`).join("")
    || '<li class="muted">No passkeys yet.</li>';
  const supported = window.passkeys && passkeys.supported();
  $("#passkey-add").disabled = !supported;
  $("#passkey-note").textContent = supported
    ? `A passkey works only at ${s.site}, the address you're using now.`
    : "Passkeys need HTTPS (or localhost) in a browser that supports them. Open the app over HTTPS to add one.";
  $("#recovery-status").textContent = s.enabled ? `${s.recovery_codes_left} of 10 left` : "Created when two-factor sign-in is turned on.";
  $("#recovery-new").hidden = !s.enabled;
  $("#token-list").innerHTML = s.tokens.map((t) => `<li><span><b>${esc(t.name)}</b>
      <span class="muted">· created ${fmtUnix(t.created)} · last used ${fmtUnix(t.last_used)}</span></span>
      <button type="button" class="btn subtle" data-token-revoke="${esc(t.id)}">Revoke</button></li>`).join("")
    || '<li class="muted">No tokens.</li>';
}

async function openSecurity() {
  $("#security-form").reset();
  for (const id of ["#sec-error", "#totp-enroll", "#recovery-show", "#token-show"]) $(id).hidden = true;
  $("#security-dialog").showModal();  // open first, so a problem loading the status shows here instead of nowhere
  $("#sec-password").focus();
  try {
    await renderSecurity();
  } catch (e) {
    $("#sec-error").textContent = `Couldn't load the two-factor settings: ${e.message}`;
    $("#sec-error").hidden = false;
  }
}

function initSecurity() {
  $("#open-security").addEventListener("click", openSecurity);
  $("#security-form").addEventListener("keydown", (e) => {  // Enter in a field acts on that field, not "Done"
    if (e.key !== "Enter" || e.target.tagName !== "INPUT") return;
    e.preventDefault();
    const action = { "totp-code": "#totp-confirm", "passkey-name": "#passkey-add", "token-name": "#token-create" }[e.target.id];
    if (action) $(action).click();
  });
  $("#totp-setup").addEventListener("click", async () => {
    if (needPassword()) return;
    const r = await secCall("/api/security/totp/begin");
    $("#totp-qr").innerHTML = r.qr_svg;
    $("#totp-secret").textContent = r.secret;
    $("#totp-enroll").hidden = false;
    $("#totp-code").focus();
  });
  $("#totp-confirm").addEventListener("click", async () => {
    const r = await secCall("/api/security/totp/confirm", { code: $("#totp-code").value });
    $("#totp-enroll").hidden = true;
    showRecoveryCodes(r.recovery_codes);
    toast("Authenticator app turned on. Other devices were signed out.");
    renderSecurity();
  });
  $("#totp-remove").addEventListener("click", async () => {
    if (needPassword() || !confirm("Remove the authenticator app?")) return;
    await secCall("/api/security/totp/remove");
    toast("Authenticator app removed");
    renderSecurity();
  });
  $("#passkey-add").addEventListener("click", async () => {
    if (needPassword()) return;
    const options = await secCall("/api/security/passkeys/begin");
    let credential;
    try { credential = await passkeys.create(options); }
    catch (e) { $("#sec-error").textContent = "The passkey wasn't created (" + e.message + ")"; $("#sec-error").hidden = false; return; }
    const r = await secCall("/api/security/passkeys/finish", { credential, name: $("#passkey-name").value });
    $("#passkey-name").value = "";
    showRecoveryCodes(r.recovery_codes);
    toast("Passkey added. Other devices were signed out.");
    renderSecurity();
  });
  $("#passkey-list").addEventListener("click", async (e) => {
    const id = e.target.dataset.passkeyRemove;
    if (!id || needPassword() || !confirm("Remove this passkey?")) return;
    await secCall(`/api/security/passkeys/${encodeURIComponent(id)}/remove`);
    renderSecurity();
  });
  $("#recovery-new").addEventListener("click", async () => {
    if (needPassword() || !confirm("Make 10 new recovery codes? The old ones stop working.")) return;
    showRecoveryCodes((await secCall("/api/security/recovery-codes")).recovery_codes);
    renderSecurity();
  });
  $("#recovery-copy").addEventListener("click", () => navigator.clipboard?.writeText($("#recovery-codes").textContent));
  $("#recovery-download").addEventListener("click", () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([`Document Manager by bah software: two-factor recovery codes (${location.host})\n\n${$("#recovery-codes").textContent}\n\nEach code works once.\n`], { type: "text/plain" }));
    a.download = "document-manager-2fa-recovery-codes.txt";
    a.click();
  });
  $("#token-create").addEventListener("click", async () => {
    if (needPassword()) return;
    const r = await secCall("/api/security/tokens", { name: $("#token-name").value });
    $("#token-name").value = "";
    $("#token-value").textContent = r.token;
    $("#token-show").hidden = false;
    renderSecurity();
  });
  $("#token-copy").addEventListener("click", () => navigator.clipboard?.writeText($("#token-value").textContent));
  $("#token-list").addEventListener("click", async (e) => {
    const id = e.target.dataset.tokenRevoke;
    if (!id || !confirm("Revoke this token? Scripts using it stop working.")) return;
    await secCall(`/api/security/tokens/${encodeURIComponent(id)}/revoke`);
    renderSecurity();
  });
}

// ------------------------------------------------------------------ backup
const BROWSER_TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const fmtWhen = (iso) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const fmtSize = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";

function renderBackup(b) {
  // The schedule runs in the zone saved with it; saving from this browser switches it to this browser's zone.
  $("#backup-tz").textContent = b.timezone === BROWSER_TZ ? BROWSER_TZ : `${b.timezone} (saving switches to ${BROWSER_TZ})`;
  const last = b.last;
  $("#backup-status").innerHTML = [
    last ? (last.ok ? `<span class="ok">${ICON_OK} Last snapshot ${fmtWhen(last.at)}</span> · ${fmtSize(last.size)}`
      : `<span class="bad">${ICON_WARN} Last snapshot failed ${fmtWhen(last.at)}: ${esc(last.error)}</span>`) : "No snapshot yet",
    b.enabled && b.next ? `next ${new Date(b.next) <= new Date() ? "within a minute" : fmtWhen(b.next)}` : (b.enabled ? "" : "schedule off"),
  ].filter(Boolean).join(" · ");
  const snaps = b.snapshots;
  $("#backup-snapshots").hidden = !snaps.length;
  $("#backup-snapshots summary").textContent = `${snaps.length} snapshot${snaps.length === 1 ? "" : "s"} in ${b.folder}`;
  $("#backup-snapshots ul").innerHTML = snaps.map((x) =>
    `<li><span>${fmtWhen(x.created)}</span><span class="muted">${fmtSize(x.size)}</span>
      <a href="/api/backup/snapshots/${encodeURIComponent(x.name)}" download>Download</a></li>`).join("");
}

async function backupNow() {
  const btn = $("#backup-now");
  btn.disabled = true;
  try {
    const r = await api("/api/backup/run", { method: "POST" });
    renderBackup(r.backup);
    if (r.result.ok) toast("Backup snapshot saved");
    else toast("Backup failed: " + esc(r.result.error), { error: true, ttl: 8000 });
  } catch (e) { toast("Backup failed: " + esc(e.message), { error: true, ttl: 8000 }); }
  btn.disabled = false;
}

async function checkLibrary() {
  const btn = $("#backup-check"), out = $("#backup-check-result");
  btn.disabled = true;
  out.hidden = false;
  out.innerHTML = '<span class="spinner"></span> Checking…';
  try {
    const r = await api("/api/backup/check", { method: "POST" });
    const list = (items, fmt) => `<ul>${items.slice(0, 10).map(fmt).join("")}${items.length > 10 ? `<li>… and ${items.length - 10} more</li>` : ""}</ul>`;
    out.innerHTML = [
      r.integrity === "ok" ? `<div class="ok">${ICON_OK} Database OK · ${r.documents.toLocaleString()} documents</div>`
        : `<div class="bad">${ICON_WARN} Database damaged: ${esc(r.integrity)} — restore a snapshot (see docs/MAINTENANCE.md)</div>`,
      r.missing.length ? `<div class="bad">${ICON_WARN} ${r.missing.length} document file(s) missing — restore them from a backup:</div>`
        + list(r.missing, (m) => `<li>#${m.id} ${esc(m.path)}</li>`) : "",
      r.unknown.length ? `<div class="bad">${ICON_WARN} ${r.unknown.length} file(s) not in the database — add them back with <code>python -m app.backup reimport</code>${r.encrypted ? "" : " or move them to the inbox's <i>Import as-is</i> folder"}:</div>`
        + list(r.unknown, (p) => `<li>${esc(p)}</li>`) : "",
      !r.missing.length && !r.unknown.length ? `<div class="ok">${ICON_OK} Every document file is present and accounted for</div>` : "",
    ].join("");
  } catch (e) { out.innerHTML = `<span class="bad">Check failed: ${esc(e.message)}</span>`; }
  btn.disabled = false;
}

// ------------------------------------------------------------------ selecting several documents
function setSelecting(on) {
  state.selecting = on;
  if (!on) { state.selected.clear(); state.lastPicked = null; }
  $("#list").classList.toggle("selecting", on);
  $("#btn-select").setAttribute("aria-pressed", on);
  $("#btn-select").textContent = on ? "Cancel" : "Select";
  syncSelection();
}

// Toggle one document; with Shift, everything between it and the last one picked takes its new state.
function pick(id, range) {
  const ids = state.items.map((d) => d.id);
  const on = !state.selected.has(id);
  const a = ids.indexOf(state.lastPicked), b = ids.indexOf(id);
  const span = range && a >= 0 && b >= 0 ? ids.slice(Math.min(a, b), Math.max(a, b) + 1) : [id];
  span.forEach((x) => on ? state.selected.add(x) : state.selected.delete(x));
  state.lastPicked = id;
  syncSelection();
}

function syncSelection() {  // update cards and bar without re-rendering the list
  $$("#list .doc").forEach((c) => {
    const on = state.selected.has(+c.dataset.id);
    c.classList.toggle("selected", on);
    c.querySelector(".sel").checked = on;
  });
  renderBulkBar();
}

function renderBulkBar() {
  const bar = $("#bulk-bar"), n = state.selected.size;
  bar.hidden = !state.selecting;
  if (!state.selecting) return;
  $("#bulk-count").textContent = `${n.toLocaleString()} selected`;
  const loaded = state.items.length && state.items.every((d) => state.selected.has(d.id));
  const all = $("#bulk-all");
  all.checked = loaded;
  all.indeterminate = n > 0 && !loaded;
  const more = $("#bulk-all-matching");
  more.hidden = !(loaded && state.total > state.items.length && n < state.total);
  more.textContent = `Select all ${state.total.toLocaleString()}`;
  $$("[data-lib]").forEach((b) => { b.hidden = state.trash; b.disabled = !n; });
  $$("[data-trash]").forEach((b) => { b.hidden = !state.trash; b.disabled = !n; });
}

async function selectAllMatching() {
  try {
    const p = params(); p.delete("limit"); p.set("ids", "true");
    (await api("/api/documents?" + p)).ids.forEach((id) => state.selected.add(id));
    syncSelection();
  } catch (e) { toast(esc(e.message), { error: true }); }
}

let bulkDialogDone = null;
// Ask for what an action needs (a tag, a type, ...) in a small dialog; resolves to the value, or null if cancelled.
function askBulk(title, fieldsHtml, note, read, apply = "Apply") {
  const dlg = $("#bulk-dialog");
  $("#bulk-title").textContent = title;
  $("#bulk-fields").innerHTML = fieldsHtml;
  $("#bulk-note").textContent = note;
  $("#bulk-apply").textContent = apply;
  return new Promise((resolve) => {
    let value = null;
    bulkDialogDone = () => {
      const v = read();
      if (v === "") return dlg.querySelector("input, select")?.focus();
      value = v; dlg.close();
    };
    dlg.addEventListener("close", () => { bulkDialogDone = null; resolve(value); }, { once: true });
    dlg.showModal();
    dlg.querySelector("input, select")?.focus();
  });
}

async function bulkAction(action) {
  const ids = [...state.selected];
  if (!ids.length) return;
  const n = ids.length, docs = `${n.toLocaleString()} document${n === 1 ? "" : "s"}`;
  const field = () => $("#bulk-fields").querySelector("input, select").value.trim();
  let value = null;
  if (action === "add_tags" || action === "remove_tags") {
    let list = "tag-list";
    if (action === "remove_tags") {  // suggest the tags the selected (loaded) documents have
      const have = new Set(state.items.filter((d) => state.selected.has(d.id))
        .flatMap((d) => (d.tags || "").split(",").map((t) => t.trim()).filter(Boolean)));
      list = "bulk-tag-have";
      value = await askBulk(`Remove tags from ${docs}`,
        `<label>Tags <input autocomplete="off" list="${list}" placeholder="e.g. corporate"></label>
         <datalist id="${list}">${[...have].map((t) => `<option value="${esc(t)}">`).join("")}</datalist>`,
        "Separate several tags with commas.", field, "Remove");
    } else {
      value = await askBulk(`Add tags to ${docs}`,
        `<label>Tags <input autocomplete="off" list="${list}" placeholder="e.g. corporate, 2026 taxes"></label>`,
        "Separate several tags with commas. Tags the documents already have are kept.", field, "Add");
    }
  } else if (action === "set_type") {
    value = await askBulk(`Set the type of ${docs}`,
      `<label>Type <select>${Object.entries(state.types).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("")}</select></label>`,
      "Their files are renamed to match, except documents imported as-is.", field, "Set type");
  } else if (action === "set_correspondent") {
    value = await askBulk(`Set the sender of ${docs}`,
      `<label>Sender <input autocomplete="off" list="corr-list" placeholder="e.g. Chase"></label>`,
      "Their files are renamed to match, except documents imported as-is.", field, "Set sender");
  } else if (action === "set_folder") {
    const opts = state.folders.filter((f) => f !== state.folder);
    value = await askBulk(`Move ${docs} to a folder`,
      `<label>Folder <select>${opts.map((f) => `<option value="${esc(f)}">${esc(f)}</option>`).join("")}
        <option value="+new">New folder…</option>
        <option value="-">No folder (back to All documents)</option></select></label>`,  // "-": askBulk treats "" as not entered
      "Changes where they're listed in the sidebar. Their files stay where they are in the library.", field, "Move");
  } else if (action === "reprocess") {
    value = await askBulk(`Re-analyze ${docs}`,
      `<label>How <select><option value="default">As in Settings (AI only when needed)</option>
        <option value="local">On this server only, no AI</option><option value="ai">With AI</option></select></label>`,
      "Their details are read again; changes you made to them are replaced.", field, "Re-analyze");
  } else if (action === "trash") {
    if (!confirm(`Move ${docs} to the trash? You can restore them for ${state.trashDays} days.`)) return;
    value = "";
  } else if (action === "delete_forever") {
    if (!confirm(`Delete ${docs} forever? This can't be undone.`)) return;
    value = "";
  } else value = "";
  if (value === null) return;
  if (action === "set_folder" && value === "+new") return newFolder(ids);
  const bar = $("#bulk-bar");
  bar.setAttribute("aria-busy", "true");
  $$("#bulk-bar button").forEach((b) => (b.disabled = true));
  await runBulk(ids, action, action === "set_folder" && value === "-" ? "" : value);
  bar.removeAttribute("aria-busy");
  $$("#bulk-bar button").forEach((b) => (b.disabled = false));
  renderBulkBar();
}

// One action on many documents (the selection bar, or documents dragged onto the sidebar), then a summary.
async function runBulk(ids, action, value = "", { undo = false } = {}) {
  try {
    const r = await api("/api/documents/bulk", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids, action, value }),
    });
    const verb = { add_tags: "Tagged", remove_tags: "Updated", set_type: "Updated", set_correspondent: "Updated",
      set_folder: value ? "Moved to “" + esc(value) + "”:" : "Taken out of their folder:",
      reprocess: "Re-analyzing", trash: "Moved to the trash:", restore: "Restored", delete_forever: "Deleted forever:" }[action];
    let msg = `${verb} ${r.done.toLocaleString()} document${r.done === 1 ? "" : "s"}`;
    if (r.skipped.length) {
      const why = [...new Set(r.skipped.map((x) => x.reason))].slice(0, 2).join("; ");
      msg += ` · ${r.skipped.length} skipped (${esc(why)})`;
    }
    const undone = ids.filter((id) => !r.skipped.some((x) => x.id === id));
    if (undo && r.done) msg += ` <button type="button" class="toast-btn" data-undo-ids="${undone.join(",")}">Undo</button>`;
    toast(msg, { error: !r.done && r.skipped.length > 0, ttl: r.skipped.length || undo ? 8000 : 4000 });
    state.selected.clear();
    await refresh();
    if (state.current && undone.includes(state.current.id)) {  // it's open beside the list
      if (["trash", "restore", "delete_forever"].includes(action)) closeDoc();
      else if (!unsaved()) openDoc(state.current.id);
    }
    return r;
  } catch (e) { toast(esc(e.message), { error: true }); }
}

// ------------------------------------------------------------------ sidebar folders: new, rename, delete
async function newFolder(moveIds = null) {
  const read = () => $("#bulk-fields input").value.trim();
  const name = await askBulk("New folder", `<label>Name <input maxlength="40" autocomplete="off" placeholder="e.g. Taxes 2026"></label>`,
    moveIds ? `The ${moveIds.length === 1 ? "document" : `${moveIds.length} documents`} you dragged will be moved into it.`
      : "A folder in the sidebar. Drag documents onto it, or use Select → Move to folder. To fill it from a NAS share "
        + "automatically, add a watch folder with the same name in Settings.", read, "Create");
  if (!name) return;
  try {
    const r = await api("/api/doc-folders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
    if (moveIds) await runBulk(moveIds, "set_folder", r.name);
    else { toast(`Folder “${esc(r.name)}” created`); await loadFacets(); }
  } catch (e) { toast(esc(e.message), { error: true }); }
}

function openFolderMenu(btn) {
  const menu = $("#folder-menu"), open = !menu.hidden && menu.dataset.name === btn.dataset.folderMenu;
  closeFolderMenu();
  if (open) return;
  const info = state.folderInfo?.[btn.dataset.folderMenu] || {};
  menu.dataset.name = btn.dataset.folderMenu;
  menu.querySelector('[data-fm="delete"] span').textContent = info.watched
    ? "Watched: stop watching it in Settings first" : "Its documents go back to All documents";
  menu.querySelector('[data-fm="delete"]').disabled = !!info.watched;
  const r = btn.getBoundingClientRect();
  menu.hidden = false;
  menu.style.left = `${Math.max(8, Math.min(r.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${r.bottom + menu.offsetHeight + 8 > innerHeight ? r.top - menu.offsetHeight - 4 : r.bottom + 4}px`;
  btn.setAttribute("aria-expanded", "true");
  menu.querySelector("button:not(:disabled)")?.focus();
}

function closeFolderMenu() {
  $("#folder-menu").hidden = true;
  $$("[data-folder-menu][aria-expanded=true]").forEach((b) => b.setAttribute("aria-expanded", "false"));
}

async function folderMenuAction(what, name) {
  closeFolderMenu();
  const info = state.folderInfo?.[name] || {};
  const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  try {
    if (what === "rename") {
      const new_name = await askBulk(`Rename “${name}”`, `<label>Name <input maxlength="40" autocomplete="off" value="${esc(name)}"></label>`,
        info.watched ? "It's a watched folder: its name in Settings changes too." : "", () => $("#bulk-fields input").value.trim(), "Rename");
      if (!new_name || new_name === name) return;
      const r = await post("/api/doc-folders/rename", { name, new_name });
      if (state.folder === name) state.folder = r.name;
      toast(`Renamed to “${esc(r.name)}”`);
    } else if (what === "delete") {
      const n = info.count || 0;
      if (!confirm(`Delete the folder “${name}”?` + (n ? ` Its ${n} document${n === 1 ? "" : "s"} go back to All documents.` : ""))) return;
      await post("/api/doc-folders/delete", { name });
      if (state.folder === name) state.folder = "";
      toast(`Folder “${esc(name)}” deleted`);
    }
    await refresh();
  } catch (e) { toast(esc(e.message), { error: true, ttl: 8000 }); }
}

// ------------------------------------------------------------------ dragging documents onto the sidebar
const DOC_MIME = "application/x-dm-documents";
const CAN_DRAG = !matchMedia("(pointer: coarse)").matches;  // phones and tablets: Select → Move to folder instead
const DROP_TARGETS = "[data-folder], [data-quick=all], [data-quick=trash], [data-new-folder]";

function dragStart(e) {
  const card = e.target.closest?.(".doc[draggable=true]");
  if (!card) return;
  const id = +card.dataset.id;
  const ids = state.selecting && state.selected.has(id) ? [...state.selected] : [id];
  state.dragIds = ids;
  e.dataTransfer.setData(DOC_MIME, String(ids.length));
  e.dataTransfer.effectAllowed = "move";
  const ghost = document.createElement("div");
  ghost.className = "drag-ghost";
  ghost.textContent = ids.length === 1 ? (state.items.find((d) => d.id === id)?.title || "1 document").slice(0, 60)
    : `${ids.length.toLocaleString()} documents`;
  document.body.append(ghost);
  e.dataTransfer.setDragImage(ghost, 14, 14);
  setTimeout(() => ghost.remove(), 0);
  document.body.classList.add("dragging-docs");
}

function dragEnd() {
  state.dragIds = null;
  document.body.classList.remove("dragging-docs");
  $$(".drop-hover").forEach((el) => el.classList.remove("drop-hover"));
}

function dropTarget(e) {
  const t = e.target.closest?.(DROP_TARGETS);
  if (t?.dataset.quick === "all" && !state.dragIds.some((id) => state.items.find((d) => d.id === id)?.source)) return null;  // none in a folder
  return t && !(t.dataset.folder !== undefined && t.dataset.folder === state.folder) ? t : null;  // not the folder it's in
}

function sidebarDragOver(e) {
  if (!state.dragIds) return;
  const t = dropTarget(e);
  $$(".drop-hover").forEach((el) => el !== t && el.classList.remove("drop-hover"));
  if (!t) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  t.classList.add("drop-hover");
}

function sidebarDrop(e) {
  if (!state.dragIds) return;
  const t = dropTarget(e), ids = state.dragIds;
  e.preventDefault(); e.stopPropagation();
  dragEnd();
  if (!t) return;
  if (t.dataset.folder !== undefined) runBulk(ids, "set_folder", t.dataset.folder);
  else if (t.dataset.quick === "all") runBulk(ids, "set_folder", "");  // out of its folder, back to All documents
  else if (t.dataset.quick === "trash") runBulk(ids, "trash", "", { undo: true });
  else if (t.dataset.newFolder !== undefined) newFolder(ids);
}

// ------------------------------------------------------------------ folder picker (the NAS, mounted at /nas)
const picker = { here: null, done: null };

function pickFolder(start, title) {
  $("#fp-title").textContent = title;
  $("#fp-new-name").value = "";
  const dlg = $("#folder-picker");
  return new Promise((resolve) => {
    let chosen = null;
    picker.done = (path) => { chosen = path; dlg.close(); };
    dlg.addEventListener("close", () => { picker.done = null; resolve(chosen); }, { once: true });
    dlg.showModal();
    const inRoots = start && state.nasRoots.some((r) => start === r || start.startsWith(r + "/"));
    openPickerFolder(inRoots ? start : null);
  });
}

async function openPickerFolder(path) {
  const err = $("#fp-error");
  err.hidden = true;
  let r;
  try { r = await api("/api/folders" + (path ? `?path=${encodeURIComponent(path)}` : "")); }
  catch (e) {
    if (path) return openPickerFolder(null);  // e.g. a saved folder that's gone: start at the top
    err.textContent = e.message; err.hidden = false; return;
  }
  picker.here = r;
  // breadcrumbs: NAS root, then each folder below it
  const root = r.path && r.roots.find((x) => r.path === x || r.path.startsWith(x + "/"));
  const crumbs = [];
  if (r.roots.length > 1) crumbs.push({ label: "NAS", path: "" });
  if (root) {
    crumbs.push({ label: r.roots.length > 1 ? root.split("/").pop() : "NAS", path: root, title: root });
    let acc = root;
    for (const part of r.path.slice(root.length).split("/").filter(Boolean)) { acc += "/" + part; crumbs.push({ label: part, path: acc }); }
  }
  $("#fp-crumbs").innerHTML = crumbs.map((c, i) => i === crumbs.length - 1
    ? `<span aria-current="page">${esc(c.label)}</span>`
    : `<button type="button" class="linklike" data-open="${esc(c.path)}"${c.title ? ` title="${esc(c.title)}"` : ""}>${esc(c.label)}</button>`).join('<span class="sep">/</span>');
  $("#fp-list").innerHTML = (r.parent != null ? `<li><button type="button" class="fp-item up" data-open="${esc(r.parent)}">↑ Up</button></li>` : "")
    + r.entries.map((d) => `<li><button type="button" class="fp-item${d.usable ? "" : " unusable"}" data-open="${esc(d.path)}"${d.note === "the library" ? " disabled" : ""}>
        <span class="fp-name">${ICON_FOLDER} ${esc(d.name)}</span>${d.note ? `<span class="fp-note">${esc(d.note)}</span>` : ""}</button></li>`).join("")
    + (!r.entries.length ? `<li class="muted small fp-empty">${r.error ? "" : "No subfolders"}</li>` : "");
  if (r.error) { err.textContent = r.error; err.hidden = false; }
  $(".fp-new").hidden = !r.path;
  const choose = $("#fp-choose");
  choose.disabled = !r.usable;
  choose.title = r.usable ? "" : r.path ? `Can't watch this folder: it's ${r.note || "not allowed"}` : "Open a folder first";
}

async function newPickerFolder() {
  const name = $("#fp-new-name").value.trim();
  if (!name || !picker.here?.path) return $("#fp-new-name").focus();
  try {
    const r = await api("/api/folders", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent: picker.here.path, name }) });
    $("#fp-new-name").value = "";
    openPickerFolder(r.path);
  } catch (e) { $("#fp-error").textContent = e.message; $("#fp-error").hidden = false; }
}

// ------------------------------------------------------------------ extra watch folders (Settings)
function folderStatus(f) {
  const li = f.last_import;
  return [
    !f.enabled ? "Off" : f.exists ? `<span class="ok">${ICON_OK} Watching</span>` : `<span class="bad">${ICON_WARN} Folder missing — is the share mounted?</span>`,
    f.enabled && f.exists ? `${f.imported} imported since the app started` : "",
    f.waiting ? `${f.waiting} waiting` : "",
    li ? `last: ${esc(li.file)}` : "",
    f.last_error && f.exists ? `<span class="bad">${esc(f.last_error)}</span>` : "",
  ].filter(Boolean).join(" · ");
}

function addWatchFolderRow(f = null, picked = "") {
  const path = f?.path ?? picked;
  const name = f?.name ?? (path ? path.replace(/\/+$/, "").split("/").pop() : "");
  $("#watch-folders").insertAdjacentHTML("beforeend", `<div class="watch-folder">
    <div class="watch-folder-row">
      <label>Name in the sidebar <input data-k="name" maxlength="40" value="${esc(name)}" placeholder="Work"></label>
      <label class="wide">Folder <input data-k="path" value="${esc(path)}" placeholder="/nas/Work" spellcheck="false"></label>
      <button type="button" class="btn subtle" data-browse${state.nasRoots?.length ? "" : " hidden"}>Browse…</button>
    </div>
    <div class="watch-folder-foot">
      <label class="check-row"><input type="checkbox" data-k="enabled"${f?.enabled === false ? "" : " checked"}> <span>Watch this folder</span></label>
      <button type="button" class="btn subtle danger" data-remove>Remove</button>
    </div>
    ${f ? `<div class="muted small">${folderStatus(f)}</div>` : ""}
  </div>`);
  if (!f) $("#watch-folders .watch-folder:last-child [data-k=name]").focus();
}

function renderWatchFolders(w) {
  state.watchFolders = w.folders || [];
  state.nasRoots = w.roots || [];
  $("#watch-folders").innerHTML = "";
  (w.folders || []).forEach((f) => addWatchFolderRow(f));
  $("#watch-dir-browse").hidden = !state.nasRoots.length;
  $("#watch-folders-help").innerHTML = state.nasRoots.length
    ? "Add folder… opens the NAS, so you can pick any shared folder (or make a new one)."
    : `To pick folders here, mount the NAS once in the compose file: <code>- /volume1:${esc(w.nas_dir)}</code>, then rebuild the container. After that, folders are added and changed here only.`;
}

function watchFolderValues() {
  return [...$$("#watch-folders .watch-folder")].map((row) => {
    const v = (k) => row.querySelector(`[data-k=${k}]`);
    return { name: v("name").value.trim(), path: v("path").value.trim(), enabled: v("enabled").checked };
  }).filter((f) => f.name || f.path);
}

// ------------------------------------------------------------------ wiring
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

// Row size of the document list, smallest first. Remembered in this browser.
const DENSITIES = ["list", "compact", "normal", "large"];

function setDensity(d) {
  if (!DENSITIES.includes(d)) d = "normal";
  $("#list").dataset.density = d;
  $("#density-less").disabled = d === DENSITIES[0];
  $("#density-more").disabled = d === DENSITIES[DENSITIES.length - 1];
  try { localStorage.setItem("dm-density", d); } catch (e) { /* private mode */ }
}

function stepDensity(step) {
  const i = DENSITIES.indexOf($("#list").dataset.density) + step;
  setDensity(DENSITIES[Math.max(0, Math.min(DENSITIES.length - 1, i))]);
}

function init() {
  const topbar = $(".topbar");  // sticky; the sidebar sticks just below it
  new ResizeObserver(() => document.documentElement.style.setProperty("--topbar-h", `${topbar.offsetHeight}px`)).observe(topbar);
  let saved = null;
  try { saved = localStorage.getItem("dm-density"); } catch (e) { /* private mode */ }
  setDensity(saved);
  $("#density-less").addEventListener("click", () => stepDensity(-1));
  $("#density-more").addEventListener("click", () => stepDensity(1));
  $("#q").addEventListener("input", debounce((e) => {
    state.q = e.target.value.trim();
    if (state.q && state.sort !== "relevance") { state.sort = "relevance"; $("#sort").value = "relevance"; }
    if (!state.q && state.sort === "relevance") { state.sort = "date_desc"; $("#sort").value = "date_desc"; }
    search();
  }, 200));
  $("#sort").addEventListener("change", (e) => { state.sort = e.target.value; search(); });
  $("#btn-more").addEventListener("click", () => { state.offset = state.items.length; search(true); });

  $("#sidebar").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.folderMenu !== undefined) return openFolderMenu(b);
    if (b.dataset.newFolder !== undefined) return newFolder();
    const view = b.dataset.folder !== undefined || b.dataset.quick !== undefined;
    if (b.dataset.folder !== undefined) state.folder = state.folder === b.dataset.folder ? "" : b.dataset.folder;
    else if (b.dataset.type !== undefined) state.type = state.type === b.dataset.type ? "" : b.dataset.type;
    else if (b.dataset.year !== undefined) { state.year = state.year === b.dataset.year ? "" : b.dataset.year; state.date_from = state.date_to = ""; $("#f-from").value = $("#f-to").value = ""; }
    else if (b.dataset.tag !== undefined) state.tag = state.tag === b.dataset.tag ? "" : b.dataset.tag;
    else if (b.dataset.quick === "review") state.review = !state.review;
    else if (b.dataset.quick === "trash") {
      state.trash = !state.trash;
      if (!SPLIT.matches) closeDoc();
    }
    else if (b.dataset.quick === "all" || b.id === "btn-clear") return clearFilters().then(followList);
    else return;
    refresh().then(() => { if (view) followList(); });
  });
  $("#f-corr").addEventListener("change", (e) => { state.correspondent = e.target.value; refresh(); });
  const rangeChange = () => {
    state.date_from = $("#f-from").value; state.date_to = $("#f-to").value;
    if (state.date_from || state.date_to) state.year = "";
    state.min_amount = $("#f-min").value; state.max_amount = $("#f-max").value;
    refresh();
  };
  ["#f-from", "#f-to"].forEach((s) => $(s).addEventListener("change", rangeChange));
  ["#f-min", "#f-max"].forEach((s) => $(s).addEventListener("input", debounce(rangeChange, 400)));

  $("#active-filters").addEventListener("click", (e) => {
    const k = e.target.closest("[data-clear]")?.dataset.clear;
    if (!k) return;
    if (k === "dates") { state.date_from = state.date_to = ""; $("#f-from").value = $("#f-to").value = ""; }
    else if (k === "amounts") { state.min_amount = state.max_amount = ""; $("#f-min").value = $("#f-max").value = ""; }
    else if (k === "review") state.review = false;
    else if (k === "trash") state.trash = false;
    else state[k] = "";
    refresh();
  });

  $("#list").addEventListener("click", (e) => {
    const card = e.target.closest(".doc");
    if (!card) return;
    if (state.selecting) {
      // Not on the checkbox itself: cancelling its click makes the browser undo the tick after pick() set it,
      // so a picked document looked unpicked (and ticking it again unpicked it).
      if (!e.target.closest(".sel")) e.preventDefault();
      return pick(+card.dataset.id, e.shiftKey);
    }
    if (e.target.closest(".doc-actions a")) return;  // open file: the link opens a new tab, keep the list as is
    if (e.target.closest("[data-delete]")) {
      deleteDoc(state.items.find((d) => d.id === +card.dataset.id));
      return;
    }
    if (e.target.closest("[data-restore]")) return restoreDoc(+card.dataset.id);
    openCard(card);
  });
  const openCard = (card) => {
    const id = +card.dataset.id;
    if (SPLIT.matches && state.current?.id === id) return;
    if (!mayLeave()) return;
    if (SPLIT.matches) rememberReader(true);
    openDoc(id);
  };
  $("#list").addEventListener("keydown", (e) => {
    if (!e.target.matches(".doc")) return;  // not from a button or link inside the row
    if (e.key === "Enter" || (e.key === " " && state.selecting)) {
      e.preventDefault();
      if (state.selecting) pick(+e.target.dataset.id, e.shiftKey); else openCard(e.target);
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const rows = $$("#list .doc"), to = rows[rows.indexOf(e.target) + (e.key === "ArrowDown" ? 1 : -1)];
      if (to) { e.preventDefault(); to.focus(); }
    }
  });
  $("#btn-select").addEventListener("click", () => setSelecting(!state.selecting));
  $("#list").addEventListener("dragstart", dragStart);
  $("#list").addEventListener("dragend", dragEnd);
  $("#sidebar").addEventListener("dragover", sidebarDragOver);
  $("#sidebar").addEventListener("drop", sidebarDrop);
  $("#folder-menu").addEventListener("click", (e) => {
    const b = e.target.closest("[data-fm]");
    if (b && !b.disabled) folderMenuAction(b.dataset.fm, $("#folder-menu").dataset.name);
  });
  document.addEventListener("click", (e) => {
    if (!$("#folder-menu").hidden && !e.target.closest("#folder-menu, [data-folder-menu]")) closeFolderMenu();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#folder-menu").hidden) closeFolderMenu(); });
  $("#sidebar").addEventListener("scroll", closeFolderMenu);
  $("#bulk-done").addEventListener("click", () => setSelecting(false));
  $("#bulk-all").addEventListener("change", (e) => {
    state.items.forEach((d) => e.target.checked ? state.selected.add(d.id) : state.selected.delete(d.id));
    if (!e.target.checked) state.selected.clear();
    syncSelection();
  });
  $("#bulk-all-matching").addEventListener("click", selectAllMatching);
  $$("[data-bulk]").forEach((b) => b.addEventListener("click", () => bulkAction(b.dataset.bulk)));
  $("#bulk-form").addEventListener("submit", (e) => { e.preventDefault(); bulkDialogDone?.(); });
  $("#bulk-cancel").addEventListener("click", () => $("#bulk-dialog").close());
  $("#watch-folder-add").addEventListener("click", async () => {
    if (!state.nasRoots?.length) return addWatchFolderRow();
    const path = await pickFolder(null, "Choose a folder to watch");
    if (path) addWatchFolderRow(null, path);
  });
  $("#watch-dir-browse").addEventListener("click", async () => {
    const input = $("#settings-form").watch_dir;
    const path = await pickFolder(input.value, "Choose the scanner inbox");
    if (path) input.value = path;
  });
  $("#watch-folders").addEventListener("click", async (e) => {
    const row = e.target.closest(".watch-folder");
    if (e.target.closest("[data-remove]")) return row.remove();
    if (e.target.closest("[data-browse]")) {
      const input = row.querySelector("[data-k=path]");
      const path = await pickFolder(input.value, "Choose a folder to watch");
      if (path) { input.value = path; input.dispatchEvent(new Event("change", { bubbles: true })); }
    }
  });
  $("#fp-cancel").addEventListener("click", () => $("#folder-picker").close());
  $("#folder-picker").addEventListener("click", (e) => {
    const b = e.target.closest("[data-open]");
    if (b && !b.disabled) openPickerFolder(b.dataset.open || null);
  });
  $("#fp-new").addEventListener("click", newPickerFolder);
  $("#fp-new-name").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); newPickerFolder(); } });
  $("#fp-form").addEventListener("submit", (e) => { e.preventDefault(); if (picker.here?.usable) picker.done(picker.here.path); });
  $("#watch-folders").addEventListener("change", (e) => {  // a picked folder names itself, if not named yet
    if (e.target.dataset.k !== "path") return;
    const name = e.target.closest(".watch-folder").querySelector("[data-k=name]");
    if (!name.value.trim()) name.value = e.target.value.replace(/\/+$/, "").split("/").pop();
  });
  const leaveDoc = () => {
    if (!mayLeave()) return;
    if (SPLIT.matches) rememberReader(false);
    closeDoc();
  };
  $("#d-close").addEventListener("click", leaveDoc);
  $("#drawer-backdrop").addEventListener("click", leaveDoc);
  $("#d-zoom").addEventListener("click", () => setZoom(!$("#drawer").classList.contains("zoomed")));
  $("#d-form").addEventListener("focusin", (e) => { if (e.target.name) highlight(e.target.name); });
  $("#d-form").addEventListener("input", renderNewName);
  SPLIT.addEventListener("change", () => {  // the window was resized across the limit, or a tablet turned
    renderList();
    layoutReader();
    if (state.current) openDoc(state.current.id, true);
  });
  document.addEventListener("keydown", (e) => {
    const dialog = document.querySelector("dialog[open]");
    if (e.key === "Escape" && !dialog && state.selecting && SPLIT.matches) setSelecting(false);
    else if (e.key === "Escape" && !dialog && state.current) leaveDoc();
    else if (e.key === "Escape" && !dialog && state.selecting) setSelecting(false);
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
      e.preventDefault(); $("#q").focus();
    }
  });
  $("#d-form").addEventListener("submit", saveDoc);
  $$("[data-reprocess]").forEach((b) => b.addEventListener("click", () => reprocess(b.dataset.reprocess)));
  $("#d-delete").addEventListener("click", () => deleteDoc());
  $("#d-status").addEventListener("click", (e) => { if (e.target.id === "d-restore") restoreDoc(state.current.id); });
  $("#btn-empty-trash").addEventListener("click", emptyTrash);
  $("#toasts").addEventListener("click", (e) => {
    const many = e.target.closest("[data-undo-ids]");
    if (many) {
      many.closest(".toast").remove();
      return runBulk(many.dataset.undoIds.split(",").map(Number), "restore");
    }
    const b = e.target.closest("[data-undo]");
    if (!b) return;
    b.closest(".toast").remove();
    restoreDoc(+b.dataset.undo);
  });

  let pickMode = "analyze";
  const menu = $("#upload-menu"), caret = $("#btn-upload-menu");
  const setMenu = (open) => { menu.hidden = !open; caret.setAttribute("aria-expanded", String(open)); };
  $("#btn-upload").addEventListener("click", () => { pickMode = "analyze"; $("#file-input").click(); });
  caret.addEventListener("click", (e) => { e.stopPropagation(); setMenu(menu.hidden); });
  document.addEventListener("click", (e) => { if (!e.target.closest(".split")) setMenu(false); });
  menu.addEventListener("click", (e) => {
    const b = e.target.closest("[data-upload]");
    if (!b) return;
    setMenu(false);
    if (b.dataset.upload === "asis-folder") return $("#folder-input").click();
    if (b.dataset.upload === "camera") return openScan(isTouch());
    pickMode = b.dataset.upload;
    $("#file-input").click();
  });
  $("#file-input").addEventListener("change", (e) => { uploadFiles(e.target.files, pickMode); e.target.value = ""; });
  $("#folder-input").addEventListener("change", (e) => { uploadFiles(e.target.files, "asis"); e.target.value = ""; });
  initScan();
  $("#btn-filters").addEventListener("click", () => {
    const open = $("#sidebar").classList.toggle("open");
    $("#btn-filters").setAttribute("aria-expanded", String(open));
  });
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (!e.dataTransfer?.types.includes("Files")) return;
    dragDepth++;
    const into = !state.trash && state.folder;
    $("#drop-folder").hidden = !into;
    if (into) $("#drop-folder").textContent = `Adding to the “${state.folder}” folder`;
    $("#drop-overlay").hidden = false;
  });
  window.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("#drop-overlay").hidden = true; } });
  window.addEventListener("dragover", (e) => {
    if (state.dragIds) return;  // documents being dragged: only sidebar entries take them (sidebarDragOver)
    e.preventDefault();
    const z = e.target.closest?.("[data-drop]");
    $$(".drop-zone").forEach((el) => el.classList.toggle("over", el === z));
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault(); dragDepth = 0; $("#drop-overlay").hidden = true;
    if (state.dragIds) return dragEnd();
    const mode = e.target.closest?.("[data-drop]")?.dataset.drop || "analyze";
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files, mode);
  });

  $("#btn-settings").addEventListener("click", openSettings);
  $("#settings-form").addEventListener("submit", saveSettings);
  $("#sign-out").addEventListener("click", signOut);
  $("#change-password").addEventListener("click", openPasswordDialog);
  initSecurity();
  initAIKey();
  $("#password-form").addEventListener("submit", changePassword);
  $("#password-cancel").addEventListener("click", () => $("#password-dialog").close());
  $("#backup-now").addEventListener("click", backupNow);
  $("#backup-check").addEventListener("click", checkLibrary);
}

function clearFilters() {
  Object.assign(state, { folder: "", type: "", correspondent: "", tag: "", year: "", date_from: "", date_to: "", min_amount: "", max_amount: "", review: false, trash: false });
  ["#f-from", "#f-to", "#f-min", "#f-max"].forEach((s) => ($(s).value = ""));
  return refresh();
}

// ------------------------------------------------------------------ installed app & share target
// The service worker (sw.js) makes the app installable and receives files shared to it from other Android apps.
// It keeps them in this browser's storage and opens /?shared=N; here they're uploaded, then deleted from the phone.
function registerServiceWorker() {
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => { /* the app works without it */ });
  }
}

function takeSharedFiles() {
  return new Promise((resolve) => {
    if (!window.indexedDB) return resolve([]);
    const req = indexedDB.open("dm-share", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("files", { autoIncrement: true });
    req.onerror = () => resolve([]);
    req.onsuccess = () => {
      const db = req.result, tx = db.transaction("files", "readwrite"), store = tx.objectStore("files"), out = [];
      store.getAll().onsuccess = (e) => {
        for (const x of e.target.result) out.push(new File([x.blob], x.name, { type: x.type || x.blob.type }));
        store.clear();
      };
      tx.oncomplete = () => { db.close(); resolve(out); };
      tx.onerror = () => { db.close(); resolve(out); };
    };
  });
}

async function receiveShared() {
  const shared = new URLSearchParams(location.search).get("shared");
  if (shared === null) return;
  history.replaceState(null, "", "/" + location.hash);
  if (shared === "lost") { toast("The shared files didn't arrive. Please share them again.", { error: true, ttl: 8000 }); return; }
  if (shared === "none") { toast("Only PDFs and pictures can be shared to Document Manager.", { error: true }); return; }
  if (/^server\d+$/.test(shared)) { toast(`Added ${shared.slice(6)} shared document(s). Reading them now…`); return; }
  const files = await takeSharedFiles();
  if (!files.length) { toast("Those shared files were already added."); return; }
  const skipped = files.filter((f) => !ALLOWED.test(f.name)).length;
  if (skipped) toast(skipped > 1 ? `Skipped ${skipped} shared files that aren't PDFs or pictures.`
    : "Skipped 1 shared file that isn't a PDF or picture.", { error: true, ttl: 8000 });
  if (skipped < files.length) await uploadFiles(files);
}

(async function main() {
  registerServiceWorker();
  init();
  const s = await api("/api/settings");
  state.types = s.doc_types;
  applyListFields(s.list_fields);
  $("#d-type").innerHTML = Object.entries(s.doc_types).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  await refresh();
  const m = location.hash.match(/^#doc=(\d+)$/);
  if (m) openDoc(+m[1]);
  else if (location.hash !== "#scan") followList();
  if (location.hash === "#scan") openScan(false);
  await receiveShared();
})();
