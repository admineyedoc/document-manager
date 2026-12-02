"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => n == null ? "" : n.toLocaleString(undefined, { style: "currency", currency: "USD" });
const fmtDate = (d) => d ? new Date(d + "T00:00:00").toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "No date";
const PAGE = 50;
const usd = (n) => "$" + (n >= 1 || n === 0 ? (n || 0).toFixed(2) : n.toFixed(n < 0.01 ? 4 : 3));
const ktok = (n) => n >= 1e6 ? (n / 1e6).toFixed(2) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n || 0);
function usageTooltip(u) {
  const m = u.this_month, a = u.all_time;
  return `This month: ${m.calls} AI calls, ${ktok(m.input_tokens)} in / ${ktok(m.output_tokens)} out tokens\n` +
    `All time: ${a.calls} calls, ${usd(a.cost_usd)}\nEstimated from list prices — see Settings for details.`;
}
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
  q: "", type: "", correspondent: "", tag: "", year: "", date_from: "", date_to: "",
  min_amount: "", max_amount: "", review: false, sort: "date_desc", offset: 0,
  items: [], total: 0, types: {}, current: null,
};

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
  $("#toasts").append(el);
  if (ttl) setTimeout(() => el.remove(), ttl);
  return el;
}

// ------------------------------------------------------------------ search
function params(extra = {}) {
  const p = new URLSearchParams();
  for (const k of ["q", "type", "correspondent", "tag", "year", "date_from", "date_to", "min_amount", "max_amount", "sort"])
    if (state[k] !== "" && state[k] != null) p.set(k, state[k]);
  if (state.review) p.set("review", "true");
  p.set("limit", PAGE);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p;
}

let searchSeq = 0;
async function search(append = false) {
  const seq = ++searchSeq;
  if (!append) state.offset = 0;
  const data = await api("/api/documents?" + params({ offset: state.offset }));
  if (seq !== searchSeq) return;
  state.total = data.total;
  state.items = append ? state.items.concat(data.items) : data.items;
  renderList();
  renderActiveFilters();
  schedulePoll();
}

function renderList() {
  const list = $("#list");
  const anyFilter = state.q || state.type || state.correspondent || state.tag || state.year || state.date_from ||
    state.date_to || state.min_amount || state.max_amount || state.review;
  $("#empty").hidden = !!(state.items.length || anyFilter);
  $("#result-count").textContent = state.total || anyFilter
    ? `${state.total.toLocaleString()} document${state.total === 1 ? "" : "s"}` : "";
  if (!state.items.length && anyFilter) {
    list.innerHTML = `<div class="empty"><h2>No matches</h2><p>Try fewer words or clear some filters.</p></div>`;
  } else {
    list.innerHTML = state.items.map(docCard).join("");
  }
  $("#btn-more").hidden = state.items.length >= state.total;
}

const ICON_OPEN = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 01-1 1H5a1 1 0 01-1-1V7a1 1 0 011-1h5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const ICON_DELETE = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a1 1 0 001 1h8a1 1 0 001-1l1-12M9 7V4h6v3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

function docCard(d) {
  const busy = d.status === "queued" || d.status === "processing";
  const typeLabel = state.types[d.doc_type] || "Document";
  const badges = [];
  if (busy) badges.push(`<span class="badge busy">${d.status === "queued" ? "Queued" : "Reading…"}</span>`);
  if (d.status === "error") badges.push(`<span class="badge err">Error</span>`);
  if (d.import_mode === "asis" && !busy) badges.push(`<span class="badge asis" title="Imported as-is: original file and name kept, not analyzed">As-is</span>`);
  if (d.ai_used) badges.push(`<span class="badge ai" title="${esc(d.ai_reason || "")}">AI</span>`);
  if (d.method && d.method.startsWith("ocr")) badges.push(`<span class="badge ocr">OCR</span>`);
  if (d.needs_review && !busy) badges.push(`<span class="badge review">Review</span>`);
  const thumb = busy
    ? `<div class="thumb loading"><span class="spinner"></span></div>`
    : `<div class="thumb" style="background-image:url('/api/documents/${d.id}/thumb?v=${encodeURIComponent(d.updated_at)}')"></div>`;
  const tags = (d.tags || "").split(",").map((t) => t.trim()).filter(Boolean).slice(0, 6)
    .map((t) => `<span class="tag">${esc(t)}</span>`).join("");
  const title = busy ? esc(d.original_name) : esc(d.title || d.original_name);
  const snippet = d.snippet ? d.snippet.replace(/<(?!\/?mark>)/g, "&lt;") : esc(d.summary || "");
  return `<article class="doc" data-id="${d.id}">
    ${thumb}
    <div class="doc-main">
      <div class="doc-title">${title}</div>
      <div class="doc-sub">
        ${busy ? "<span>Analyzing…</span>" : `<span>${esc(typeLabel)}</span>${d.correspondent ? `<span>${esc(d.correspondent)}</span>` : ""}<span>${fmtDate(d.doc_date)}</span>${d.pages ? `<span>${d.pages} page${d.pages > 1 ? "s" : ""}</span>` : ""}`}
      </div>
      ${snippet ? `<div class="doc-snippet">${snippet}</div>` : ""}
      ${tags ? `<div class="doc-tags">${tags}</div>` : ""}
    </div>
    <div class="doc-right">
      <div class="amount">${money(d.amount)}</div>
      <div class="badges">${badges.join("")}</div>
      <div class="doc-actions">
        <a class="act" href="/api/documents/${d.id}/file" target="_blank" rel="noopener" title="Open file" aria-label="Open file: ${title}">${ICON_OPEN}</a>
        ${busy ? "" : `<button type="button" class="act del" data-delete title="Delete" aria-label="Delete: ${title}">${ICON_DELETE}</button>`}
      </div>
    </div>
  </article>`;
}

function renderActiveFilters() {
  const f = [];
  const add = (key, label) => f.push(`<button class="chip" data-clear="${key}">${esc(label)} ✕</button>`);
  if (state.type) add("type", state.types[state.type] || state.type);
  if (state.correspondent) add("correspondent", state.correspondent);
  if (state.tag) add("tag", "#" + state.tag);
  if (state.year) add("year", state.year);
  if (state.date_from || state.date_to) add("dates", `${state.date_from || "…"} → ${state.date_to || "…"}`);
  if (state.min_amount || state.max_amount) add("amounts", `$${state.min_amount || "0"} – $${state.max_amount || "∞"}`);
  if (state.review) add("review", "Needs review");
  $("#active-filters").innerHTML = f.join("");
  $("#filter-count").textContent = f.length ? `(${f.length})` : "";
}

// ------------------------------------------------------------------ facets
async function loadFacets() {
  const f = await api("/api/facets");
  const s = f.stats;
  const u = f.ai_usage, m = u.this_month, all = u.all_time;
  $("#stats").innerHTML = `
    <div class="stat"><b>${s.total}</b><span>documents</span></div>
    <button class="stat stat-btn" id="usage-card" title="${esc(usageTooltip(u))}">
      <b>${usd(m.cost_usd)}</b><span>AI this month</span></button>
    <div class="usage-line">${s.ai} doc${s.ai === 1 ? "" : "s"} used AI · ${usd(all.cost_usd)} all time</div>`;
  $("#review-count").textContent = s.review || "";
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
  $$("[data-quick]").forEach((b) => b.classList.toggle("active", b.dataset.quick === "review" ? state.review : false));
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
  const verb = asis ? "Importing" : "Uploading";
  const t = toast(`${verb} ${files.length} file${files.length > 1 ? "s" : ""}…`, { spin: true, ttl: 0 });
  const results = [];
  try {
    for (let i = 0; i < files.length; i += BATCH) {
      const fd = new FormData();
      files.slice(i, i + BATCH).forEach((f) => fd.append("files", f));
      const r = await api(`/api/upload?mode=${asis ? "asis" : "analyze"}`, { method: "POST", body: fd });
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
  if (added) toast(asis ? `Imported ${added} document${added > 1 ? "s" : ""} as-is. Indexing text for search…`
    : `Added ${added} document${added > 1 ? "s" : ""}. Reading them now…`);
  if (dups.length > 3) toast(`${dups.length} files were already in the library`);
  else dups.forEach((d) => toast(`Already in library: ${esc(d.file)}`));
  errs.slice(0, 5).forEach((e) => toast(`${esc(e.file)}: ${esc(e.error)}`, { error: true, ttl: 8000 }));
  state.sort = state.q ? state.sort : "added_desc";
  $("#sort").value = state.sort;
  await refresh();
}

// ------------------------------------------------------------------ camera scan (phones)
const scan = { pages: [] };  // [{ file, url }]
const isTouch = () => matchMedia("(pointer: coarse)").matches;

function openScan(takePhotoNow) {
  const dlg = $("#scan-dialog");
  if (!dlg.open) dlg.showModal();
  renderScan();
  if (takePhotoNow) $("#camera-input").click();  // must run inside the tap that opened the sheet
}

function renderScan() {
  const n = scan.pages.length;
  $("#scan-count").textContent = n ? `${n} page${n > 1 ? "s" : ""}` : "";
  $("#scan-take-label").textContent = n ? "Add page" : "Take photo";
  $("#scan-save").disabled = !n;
  $("#scan-pages").innerHTML = n ? scan.pages.map((p, i) => `
    <figure class="scan-page">
      <img src="${p.url}" alt="Page ${i + 1}">
      <figcaption>${i + 1}</figcaption>
      <button type="button" class="scan-x" data-remove="${i}" aria-label="Remove page ${i + 1}">✕</button>
      ${i > 0 ? `<button type="button" class="scan-left" data-left="${i}" aria-label="Move page ${i + 1} earlier">◀</button>` : ""}
    </figure>`).join("")
    : `<div class="scan-empty">No pages yet</div>`;
}

function addScanPages(files) {
  for (const f of files) if (f.type.startsWith("image/") || /\.(heic|heif)$/i.test(f.name)) scan.pages.push({ file: f, url: URL.createObjectURL(f) });
  renderScan();
}

function clearScan() {
  scan.pages.forEach((p) => URL.revokeObjectURL(p.url));
  scan.pages = [];
}

async function shrinkPhoto(file, max = 2400, quality = 0.85) {
  // Phone photos are 3–8 MB; ~2400px JPEG keeps OCR quality and uploads fast. Falls back to the original.
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const k = Math.min(1, max / Math.max(bmp.width, bmp.height));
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
    const fd = new FormData();
    for (const p of scan.pages) {
      const f = await shrinkPhoto(p.file);
      fd.append("files", f, f.name === "page.jpg" ? "page.jpg" : p.file.name);
    }
    const r = (await api("/api/upload?combine=true", { method: "POST", body: fd })).results[0];
    if (r.error) throw new Error(r.error);
    $("#scan-dialog").close();
    clearScan();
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

function initScan() {
  $("#btn-camera").addEventListener("click", () => openScan(true));
  $("#scan-take").addEventListener("click", () => $("#camera-input").click());
  $("#scan-photos").addEventListener("click", () => $("#photos-input").click());
  $("#camera-input").addEventListener("change", (e) => { addScanPages(e.target.files); e.target.value = ""; });
  $("#photos-input").addEventListener("change", (e) => { addScanPages(e.target.files); e.target.value = ""; });
  $("#scan-pages").addEventListener("click", (e) => {
    const rm = e.target.closest("[data-remove]"), left = e.target.closest("[data-left]");
    if (rm) { const [p] = scan.pages.splice(+rm.dataset.remove, 1); URL.revokeObjectURL(p.url); }
    else if (left) { const i = +left.dataset.left; [scan.pages[i - 1], scan.pages[i]] = [scan.pages[i], scan.pages[i - 1]]; }
    else return;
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
async function openDoc(id, silent = false) {
  let d;
  try { d = await api(`/api/documents/${id}`); } catch (e) { toast(esc(e.message), { error: true }); return; }
  const prev = state.current;
  state.current = d;
  if (location.hash !== `#doc=${d.id}`) history.replaceState(null, "", `#doc=${d.id}`);
  const drawer = $("#drawer");
  if (!silent || !drawer.classList.contains("open")) {
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    $("#drawer-backdrop").hidden = false;
  }
  const busy = d.status === "queued" || d.status === "processing";
  $("#d-title").textContent = busy ? d.original_name : (d.title || d.original_name);
  $("#d-filename").textContent = busy ? "Analyzing…" : `${d.stored_name}  ·  originally “${d.original_name}”`;

  // Only reload the preview when the file changed (avoids flicker while polling)
  const fileKey = `${d.id}:${d.stored_path}`;
  const pv = $("#d-preview");
  if (pv.dataset.key !== fileKey) {
    pv.dataset.key = fileKey;
    const url = `/api/documents/${d.id}/file`;
    pv.innerHTML = d.ext === ".pdf" ? `<iframe src="${url}#view=FitH" title="Preview"></iframe>`
      : `<img src="${url}" alt="Document preview">`;
  }
  $("#d-download").href = `/api/documents/${d.id}/file?download=true`;
  $("#d-open").href = `/api/documents/${d.id}/file`;

  // Status / provenance
  const facts = [];
  const methodLabel = { text: "Embedded text", ocr: "Local OCR", mixed: "Text + local OCR" };
  if (d.method) facts.push(methodLabel[d.method.replace("+ai", "")] + (d.method.endsWith("+ai") ? " + AI" : ""));
  if (d.ocr_confidence != null) facts.push(`OCR confidence ${Math.round(d.ocr_confidence * 100)}%`);
  if (d.confidence != null) facts.push(`Match confidence ${Math.round(d.confidence * 100)}%`);
  if (d.ai_usage?.calls) facts.push(`AI cost ${usd(d.ai_usage.cost_usd)} (${d.ai_usage.calls} call${d.ai_usage.calls > 1 ? "s" : ""}, ${ktok(d.ai_usage.input_tokens + d.ai_usage.output_tokens)} tokens)`);
  let cls = "", headline = "Analyzed on this computer";
  if (busy) { headline = '<span class="spinner"></span> Reading document…'; }
  else if (d.status === "error") { cls = "warn"; headline = "Processing failed"; }
  else if (d.import_mode === "asis") { headline = "Imported as-is — original file and name kept, no AI. Details come from the filename and PDF metadata."; }
  else if (d.ai_used) { cls = "ai"; headline = `AI-assisted — ${esc(d.ai_reason || "")}`; }
  else if (d.needs_review) { cls = "warn"; headline = "Please check these details"; }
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
  }
  $$("#d-form input, #d-form select, #d-form textarea, #d-form button, [data-reprocess], #d-delete")
    .forEach((el) => (el.disabled = busy));
  schedulePoll();
}

function closeDoc() {
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#drawer-backdrop").hidden = true;
  $("#d-preview").innerHTML = "";
  $("#d-preview").dataset.key = "";
  state.current = null;
  history.replaceState(null, "", location.pathname + location.search);
}

async function saveDoc(e) {
  e.preventDefault();
  const f = e.target;
  const body = {
    title: f.title.value, doc_type: f.doc_type.value, doc_date: f.doc_date.value || null,
    correspondent: f.correspondent.value, account: f.account.value, tags: f.tags.value,
    summary: f.summary.value, notes: f.notes.value, auto_rename: f.auto_rename.checked,
  };
  if (f.amount.value === "") body.clear_amount = true; else body.amount = parseFloat(f.amount.value);
  try {
    const d = await api(`/api/documents/${state.current.id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    toast(`Saved${body.auto_rename ? ` as ${esc(d.stored_name)}` : ""}`);
    await refresh();
    openDoc(d.id, false);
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

async function deleteDoc(d = state.current) {
  if (!d || !confirm(`Delete “${d.title || d.original_name}”? The file will be removed from the library.`)) return;
  try {
    await api(`/api/documents/${d.id}`, { method: "DELETE" });
    if (state.current?.id === d.id) closeDoc();
    toast("Deleted");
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
  form.watch_enabled.checked = s.watch.enabled;
  form.watch_dir.value = s.watch.folder;
  const w = s.watch, li = w.last_import;
  $("#watch-status").innerHTML = [
    w.enabled ? (w.exists ? '<span class="ok">✓ Watching</span>' : '<span class="bad">⚠ Folder missing</span>') : "Off",
    `${w.imported} imported${w.duplicates ? `, ${w.duplicates} duplicate${w.duplicates > 1 ? "s" : ""} skipped` : ""} since the app started`,
    w.waiting ? `${w.waiting} waiting` : "",
    li ? `last: ${esc(li.file)}` : "",
    w.last_error ? `<span class="bad">${esc(w.last_error)}</span>` : "",
  ].filter(Boolean).join(" · ");
  $("#settings-status").innerHTML = `
    <div class="${s.local_ocr ? "ok" : "bad"}">${s.local_ocr ? `✓ Local OCR: ${esc(s.ocr_engine)}` : "⚠ No local OCR engine — scanned documents need AI"}</div>
    <div class="${s.ai_credentials ? "ok" : "bad"}">${s.ai_credentials ? "✓ Anthropic credentials found" : "⚠ No Anthropic credentials — set ANTHROPIC_API_KEY in the container, then restart it"}</div>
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
  $("#app-version").textContent = `Document Manager ${s.version}${s.commit ? ` · ${s.commit}` : ""}`;
  try { $("#settings-usage").innerHTML = usageTable(await api("/api/usage")); } catch {}
  $("#settings").showModal();
}

async function saveSettings(e) {
  if (e.submitter?.value !== "save") return;
  const form = $("#settings-form");
  api("/api/settings", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ai_mode: form.querySelector("input[name=ai_mode]:checked").value, ai_model: form.ai_model.value,
      watch_enabled: form.watch_enabled.checked, watch_dir: form.watch_dir.value,
      backup_enabled: form.backup_enabled.checked, backup_time: form.backup_time.value,
      backup_keep: +form.backup_keep.value, backup_timezone: BROWSER_TZ,
    }),
  }).then(() => toast("Settings saved"), (err) => { toast("Settings not saved: " + esc(err.message), { error: true, ttl: 8000 }); });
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
    last ? (last.ok ? `<span class="ok">✓ Last snapshot ${fmtWhen(last.at)}</span> · ${fmtSize(last.size)}`
      : `<span class="bad">⚠ Last snapshot failed ${fmtWhen(last.at)}: ${esc(last.error)}</span>`) : "No snapshot yet",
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
      r.integrity === "ok" ? `<div class="ok">✓ Database OK · ${r.documents.toLocaleString()} documents</div>`
        : `<div class="bad">⚠ Database damaged: ${esc(r.integrity)} — restore a snapshot (see docs/MAINTENANCE.md)</div>`,
      r.missing.length ? `<div class="bad">⚠ ${r.missing.length} document file(s) missing — restore them from a backup:</div>`
        + list(r.missing, (m) => `<li>#${m.id} ${esc(m.path)}</li>`) : "",
      r.unknown.length ? `<div class="bad">⚠ ${r.unknown.length} file(s) not in the database — move them to the inbox's <i>Import as-is</i> folder:</div>`
        + list(r.unknown, (p) => `<li>${esc(p)}</li>`) : "",
      !r.missing.length && !r.unknown.length ? '<div class="ok">✓ Every document file is present and accounted for</div>' : "",
    ].join("");
  } catch (e) { out.innerHTML = `<span class="bad">Check failed: ${esc(e.message)}</span>`; }
  btn.disabled = false;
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
    if (b.dataset.type !== undefined) state.type = state.type === b.dataset.type ? "" : b.dataset.type;
    else if (b.dataset.year !== undefined) { state.year = state.year === b.dataset.year ? "" : b.dataset.year; state.date_from = state.date_to = ""; $("#f-from").value = $("#f-to").value = ""; }
    else if (b.dataset.tag !== undefined) state.tag = state.tag === b.dataset.tag ? "" : b.dataset.tag;
    else if (b.dataset.quick === "review") state.review = !state.review;
    else if (b.dataset.quick === "all" || b.id === "btn-clear") return clearFilters();
    else return;
    refresh();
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
    else state[k] = "";
    refresh();
  });

  $("#list").addEventListener("click", (e) => {
    const card = e.target.closest(".doc");
    if (!card) return;
    if (e.target.closest(".doc-actions a")) return;  // open file: the link opens a new tab, keep the list as is
    if (e.target.closest("[data-delete]")) {
      deleteDoc(state.items.find((d) => d.id === +card.dataset.id));
      return;
    }
    openDoc(+card.dataset.id);
  });
  $("#d-close").addEventListener("click", closeDoc);
  $("#drawer-backdrop").addEventListener("click", closeDoc);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.current) closeDoc();
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
      e.preventDefault(); $("#q").focus();
    }
  });
  $("#d-form").addEventListener("submit", saveDoc);
  $$("[data-reprocess]").forEach((b) => b.addEventListener("click", () => reprocess(b.dataset.reprocess)));
  $("#d-delete").addEventListener("click", () => deleteDoc());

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
  window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types.includes("Files")) { dragDepth++; $("#drop-overlay").hidden = false; } });
  window.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("#drop-overlay").hidden = true; } });
  window.addEventListener("dragover", (e) => {
    e.preventDefault();
    const z = e.target.closest?.("[data-drop]");
    $$(".drop-zone").forEach((el) => el.classList.toggle("over", el === z));
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault(); dragDepth = 0; $("#drop-overlay").hidden = true;
    const mode = e.target.closest?.("[data-drop]")?.dataset.drop || "analyze";
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files, mode);
  });

  $("#btn-settings").addEventListener("click", openSettings);
  $("#stats").addEventListener("click", (e) => { if (e.target.closest("#usage-card")) openSettings(); });
  $("#settings-form").addEventListener("submit", saveSettings);
  $("#sign-out").addEventListener("click", signOut);
  $("#change-password").addEventListener("click", openPasswordDialog);
  $("#password-form").addEventListener("submit", changePassword);
  $("#password-cancel").addEventListener("click", () => $("#password-dialog").close());
  $("#backup-now").addEventListener("click", backupNow);
  $("#backup-check").addEventListener("click", checkLibrary);
}

function clearFilters() {
  Object.assign(state, { type: "", correspondent: "", tag: "", year: "", date_from: "", date_to: "", min_amount: "", max_amount: "", review: false });
  ["#f-from", "#f-to", "#f-min", "#f-max"].forEach((s) => ($(s).value = ""));
  refresh();
}

(async function main() {
  init();
  const s = await api("/api/settings");
  state.types = s.doc_types;
  $("#d-type").innerHTML = Object.entries(s.doc_types).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  await refresh();
  const m = location.hash.match(/^#doc=(\d+)$/);
  if (m) openDoc(+m[1]);
  if (location.hash === "#scan") openScan(false);
})();
