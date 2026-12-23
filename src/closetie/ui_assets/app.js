"use strict";
(function () {
  const TOKEN = document.querySelector('meta[name="closetie-token"]').content;
  const BOOT = JSON.parse(document.getElementById("boot").textContent);
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const icon = (body) => `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${body}</svg>`;
  const I = {
    home: icon('<path class="tint" d="M6 11h12v9H6z"/><path d="M3 11.5 12 4l9 7.5M6 10v10h12V10M10 20v-5h4v5"/>'),
    cleanup: icon('<rect class="tint" x="5" y="4" width="14" height="17" rx="2"/><rect x="5" y="4" width="14" height="17" rx="2"/><path d="m8 10 1.5 1.5L12 9M8 16l1.5 1.5L12 15M14 10.5h2M14 16.5h2"/>'),
    binder: icon('<path class="tint" d="M5 4h4v16H5z"/><rect x="5" y="3.5" width="14" height="17" rx="2"/><path d="M9 3.5v17M12 8h4M12 12h4"/>'),
    clearing: icon('<circle class="tint" cx="12" cy="12" r="8"/><path d="M4 9h14l-3.5-3.5M20 15H6l3.5 3.5"/>'),
    tb: icon('<path class="tint" d="m3 13 3.5-7L10 13zM14 13l3.5-7 3.5 7z"/><path d="M12 4v16M8 20h8M4.5 6h15M3 13a3.5 3 0 0 0 7 0L6.5 6zM14 13a3.5 3 0 0 0 7 0L17.500 6z"/>'),
    flag: icon('<path class="tint" d="M6 4h12l-3 4.500 3 4.500H6z"/><path d="M6 21V4h12l-3 4.500 3 4.500H6"/>'),
    journal: icon('<path class="tint" d="M7 3h11v15H7z"/><path d="M6 3h12v15H7a2 2 0 0 0 0 3h11M6 3a1 1 0 0 0-1 1v15M9 8h6M11 12h4"/>'),
    reports: icon('<path class="tint" d="M6 3h8l4 4v5H6z"/><path d="M14 3H6v18h12V7zM14 3v4h4M12 11v6M9.500 14.500 12 17l2.500-2.500"/>'),
    settings: icon('<circle class="tint" cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="3"/><path d="M12 2.500v3M12 18.500v3M2.500 12h3M18.500 12h3M5.300 5.300l2.100 2.100M16.600 16.600l2.100 2.100M5.300 18.700l2.100-2.100M16.600 7.400l2.100-2.100"/>'),
    bank: icon('<path class="tint" d="M3 6h18v4H3z"/><rect x="3" y="5" width="18" height="13" rx="2"/><path d="M3 9.500h18M6.500 14h4"/><circle cx="16.500" cy="16.500" r="3.500"/><path d="m19 19 2.500 2.500"/>'),
    forensic: icon('<path class="tint" d="M4 3h9v12H4z"/><path d="M13 3H4v12h4M13 3v4M11 9h9v12h-9zM13.500 18h4l-2-4z"/>'),
    statements: icon('<path class="tint" d="M3 4h8v16H3z"/><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16M6 9h3M6 13h3M15 9h3M15 13h3"/>'),
    tax: icon('<path class="tint" d="M5 3h14v18H5z"/><path d="M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2zM9 9l6 6M9.5 9.5h.01M14.5 14.5h.01"/>'),
    folderSmall: icon('<path class="tint" d="M3 7h18v12H3z"/><path d="M3 6h6l2 2h10v11H3z"/>'),
    quit: icon('<path d="M10 4H5v16h5M14 8l4 4-4 4M18 12H9"/>'),
    calendar: icon('<path class="tint" d="M4 6h16v4H4z"/><rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4M16 3v4M4 10h16"/>'),
    lock: icon('<rect class="tint" x="5" y="11" width="14" height="9" rx="2"/><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>'),
    folder: '<svg width="86" height="62" viewBox="0 0 86 62" aria-hidden="true"><path d="M6 14a6 6 0 0 1 6-6h18l7 7h32a6 6 0 0 1 6 6v29a6 6 0 0 1-6 6H12a6 6 0 0 1-6-6z" fill="#E5E0D5"/><rect x="24" y="4" width="34" height="34" rx="4" fill="#fff" stroke="#18191B" stroke-width="1.6"/><path d="M30 13h22M30 20h22M30 27h14M42 8v26" stroke="#A8A29E" stroke-width="1.4"/><path d="M6 27h74l-5 25a6 6 0 0 1-6 4H13a6 6 0 0 1-6-5z" fill="#26282C"/></svg>',
  };

  // [view, label, icon] is a screen; a string is a group title
  const NAV = ["Workspace", ["home", "Home", I.home], "Close & Audits", ["cleanup", "Cleanup Audit", I.cleanup], ["binder", "Close Binder", I.binder],
    ["clearing", "Clearing Reconciliation", I.clearing], ["bank", "Bank & AI-Blunder Audit", I.bank], ["forensic", "Forensic Diff", I.forensic],
    ["queue", "Categorizer Review Queue", I.cleanup],
    "Intelligence & Reporting", ["advisor", "Entry Advisor & Doc Extractor", I.binder], ["tax", "US Tax & Nexus (2026)", I.tax], ["uk_tax", "UK Tax 2026/27", I.tax],
    ["statements", "Statements & Ratios", I.statements], ["register", "Exception Register", I.flag], ["journals", "Journal Entries", I.journal],
    ["tb", "Trial Balance", I.tb], ["reports", "Reports & Exports", I.reports], "Controls", ["settings", "Settings", I.settings]];
  const PILL = { cleanup: "Forensic Cleanup & Migration Audit", binder: "Month-End Close Binder", clearing: "3-Way Clearing Reconciliation",
    bank: "Bank Feed & AI-Blunder Audit", forensic: "Forensic Diff & Anomalies", tax: "US Tax & Nexus (2026)", uk_tax: "UK Tax 2026/27" };
  const KPI_LABELS = { "TB Difference": "TB difference", "3-Way Matched": "3-way matched", "1099-NEC To File": "1099-NEC to file", "M-1 Add-Back": "M-1 add-back", "Net VAT": "Net VAT", "Corporation Tax": "Corporation Tax", "Section 455": "Section 455" };
  const DEFAULTS = { date_format: "auto-iso", materiality_pct: "15", materiality_amt: "500", currency: "" };

  let settings = DEFAULTS;
  try { settings = Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem("closetie.settings") || "{}")); } catch (e) { /* private window */ }
  const state = { view: "home", session: null, recent: BOOT.recent || [], filter: "all", query: "", tab: "ajes", selected: null,
    pending: null, params: {}, module: "", tag: "", noteOpen: false, busy: false, statements: null, drill: null,
    lookup: { state: "", customer_type: "", date: "", rows: null },
    form: {}, queue: null, exported: null, doc: null, events: null, blueprint: null, erp: "qbo", fin: null };

  // ---------------------------------------------------------------- server
  // Two transports for the same requests: this computer's server, or Python running inside the browser (offline app).
  const OFFLINE = !!document.querySelector('meta[name="closetie-mode"][content="offline"]');
  let worker = null, sent = 0;
  const waiting = new Map();
  function engine() {
    if (!worker) {
      worker = new Worker("worker.js", { type: "module" });
      worker.onmessage = (e) => { const w = waiting.get(e.data.id); if (w) { waiting.delete(e.data.id); w(e.data); } };
    }
    return worker;
  }
  const ask = (method, path, body) => new Promise((done) => {
    const id = ++sent;
    waiting.set(id, done);
    engine().postMessage({ id, method, path, body });
  });

  const toBase64 = (file) => new Promise((done, fail) => {
    const reader = new FileReader();
    reader.onload = () => done(String(reader.result).split(",")[1] || "");
    reader.onerror = () => fail(new Error("could not read " + file.name));
    reader.readAsDataURL(file);
  });

  async function api(path, body) {
    if (OFFLINE) {
      let payload = body || {};
      if (body instanceof FormData) {
        payload = { files: [] };
        for (const [key, value] of body.entries()) {
          if (key === "files") payload.files.push({ name: value.name, content_base64: await toBase64(value) }); else payload[key] = value;
        }
      }
      const answer = await ask("POST", path, JSON.stringify(payload));
      const data = JSON.parse(new TextDecoder().decode(answer.body));
      if (answer.status !== 200) throw new Error(data.error || "request failed");
      return data;
    }
    const form = body instanceof FormData;
    const headers = { "X-CloseTie-Token": TOKEN };
    if (!form) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await fetch(path, { method: "POST", headers, body: form ? body : JSON.stringify(body || {}) });
    } catch (e) {
      throw new Error("CloseTie is not running. Start it again, then reload this page.");
    }
    const data = await response.json().catch(() => ({ error: "unreadable answer" }));
    if (!response.ok) throw new Error(data.error || "request failed");
    return data;
  }

  async function fileFrom(path) {
    const answer = await ask("GET", path);
    if (answer.status !== 200) throw new Error("that file is no longer available: run the check again");
    return { name: answer.name, url: URL.createObjectURL(new Blob([answer.body], { type: answer.ctype })) };
  }

  async function download(path) {
    if (!OFFLINE) { window.location.href = path; return; }
    const file = await fileFrom(path);
    const link = document.createElement("a");
    link.href = file.url;
    link.download = file.name;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  async function openPage(path, print) {
    let page;
    if (OFFLINE) {
      page = window.open("", "_blank");
      if (page) page.location = (await fileFrom(path)).url;
    } else page = window.open(path, "_blank");
    if (!page) return toast("Allow pop-ups for this page to open the report.", true);
    if (print) page.addEventListener("load", () => page.print());
    return undefined;
  }

  function toast(text, bad) {
    const t = $("toast");
    t.textContent = text;
    t.className = bad ? "bad" : "";
    t.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { t.hidden = true; }, bad ? 9000 : 4000);
  }

  async function guard(work) {
    try { await work(); } catch (e) { toast(e.message, true); }
  }

  function setSession(view) {
    state.session = view;
    state.selected = null; state.tab = "ajes"; state.filter = "all"; state.query = ""; state.noteOpen = false;
    state.statements = null; state.drill = null;
    state.recent = [{ id: view.id, module: view.module, module_label: view.module_label, entity: view.entity, subtitle: view.subtitle, counts: view.counts }]
      .concat(state.recent.filter((r) => r.id !== view.id));
  }

  async function openSession(id, view) {
    setSession(await api("/api/review-state", { session_id: id }));
    state.view = view || state.session.module;
    render();
  }

  // ---------------------------------------------------------------- uploading
  async function addFiles(files) {
    if (!files.length) return;
    const form = new FormData();
    for (const f of files) form.append("files", f, f.name);
    if (state.pending) form.append("upload_id", state.pending.upload_id);
    form.append("date_format", state.params.date_format || settings.date_format);
    await inspected(await api("/api/inspect", form));
  }

  async function inspected(result) {
    if (!state.pending || state.pending.upload_id !== result.upload_id) { state.pending = { upload_id: result.upload_id, files: [] }; state.params = {}; }
    for (const file of result.files) {
      let info = file;
      if (state.tag && state.tag !== "aging" && info.kind !== state.tag) {
        info = (await api("/api/inspect", { upload_id: result.upload_id, file_id: file.file_id, kind: state.tag })).files[0];
      }
      const at = state.pending.files.findIndex((x) => x.file_id === info.file_id);
      if (at < 0) state.pending.files.push(info); else state.pending.files[at] = info;
    }
    state.tag = "";
    state.module = state.pending.files[state.pending.files.length - 1].module;
    preflight();
  }

  async function reinspect(fileId, change) {
    const old = state.pending.files.find((f) => f.file_id === fileId);
    const body = Object.assign({ upload_id: state.pending.upload_id, file_id: fileId, kind: old.kind, sheet: old.sheet, mapping: old.overrides || {},
      date_format: state.params.date_format || settings.date_format }, change);
    const info = (await api("/api/inspect", body)).files[0];
    info.overrides = body.mapping;
    state.pending.files[state.pending.files.indexOf(old)] = info;
    if (change.kind) state.module = info.module;
    preflight();
  }

  function closeModal() { $("modal").hidden = true; $("modal").innerHTML = ""; }

  function pasteModal() {
    $("modal").innerHTML = `<div class="card" role="dialog" aria-label="Paste data"><h2>Paste rows from Excel or Google Sheets</h2>
      <p class="note">Select the cells including the column names, copy, then paste here.</p>
      <textarea id="paste-box" placeholder="account&#9;account_type&#9;debit&#9;credit"></textarea>
      <div class="row center"><button class="btn primary" data-act="paste-go">Check pasted data</button><button class="btn" data-act="close">Cancel</button></div></div>`;
    $("modal").hidden = false;
    $("paste-box").focus();
  }

  const KINDS_FOR = { cleanup: ["trial_balance", "general_ledger", "ar_aging", "ap_aging"], binder: ["tb_current", "tb_prior", "schedules", "intercompany"],
    clearing: ["processor_payouts", "bank_deposits", "clearing_gl"],
    bank: ["bank_feed", "posted_gl"], forensic: ["gl_before", "gl_after", "tb_before", "tb_after"], tax: [], uk_tax: [] };

  function field(key, label, type, fallback) {
    const value = state.params[key] ?? fallback ?? "";
    return `<label>${esc(label)}<input type="${type}" data-param="${key}" value="${esc(value)}"></label>`;
  }
  function choice(key, label, options, fallback) {
    const value = state.params[key] ?? fallback;
    return `<label>${esc(label)}<select data-param="${key}">${options.map(([v, t]) => `<option value="${v}"${v === value ? " selected" : ""}>${esc(t)}</option>`).join("")}</select></label>`;
  }
  const DATE_OPTIONS = [["auto-iso", "YYYY-MM-DD (ISO)"], ["mdy", "MM/DD/YYYY (US)"], ["dmy", "DD/MM/YYYY (UK / India / Intl)"]];

  function columnChip(file, column) {
    const index = file.mapping[column.name];
    const options = ['<option value="">Not in file</option>'].concat(file.headers.map((h, i) => `<option value="${i}"${i === index ? " selected" : ""}>${esc(h || "(column " + (i + 1) + ")")}</option>`));
    const ok = index !== undefined || (column.matched && column.required);
    const cls = !ok && column.required ? "col bad" : "col";
    return `<span class="${cls}">${ok ? "<b>&#10003;</b> " : ""}${esc(column.name.replace(/_/g, " "))}${column.required ? "" : " (optional)"}
      <select data-map="${esc(column.name)}" data-file="${file.file_id}">${options.join("")}</select></span>`;
  }

  function preflight(error) {
    const p = state.pending;
    const kinds = p.files[0].kinds;
    const have = p.files.map((f) => f.kind);
    const missing = KINDS_FOR[state.module].filter((k) => !have.includes(k)).map((k) => kinds[k]);
    const cards = p.files.map((f) => `<div class="file"><div class="row"><strong>${esc(f.name)}</strong>
        <select data-kind="${f.file_id}" aria-label="Document type">${Object.entries(kinds).map(([k, v]) => `<option value="${k}"${k === f.kind ? " selected" : ""}>${esc(v)}</option>`).join("")}</select>
        ${f.sheets.length > 1 ? `<select data-sheet="${f.file_id}" aria-label="Worksheet">${f.sheets.map((s) => `<option${s === f.sheet ? " selected" : ""}>${esc(s)}</option>`).join("")}</select>` : ""}
        <button class="btn" data-act="drop-file" data-id="${f.file_id}">Remove</button></div>
      <div class="cols">${f.columns.map((c) => columnChip(f, c)).join("")}</div>
      ${f.preview.length ? `<div class="scroll"><table><thead><tr>${f.headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${f.preview.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : ""}
      ${f.notes.map((n) => `<div class="note">${esc(n)}</div>`).join("")}
      ${f.problems.map((n) => `<div class="problem">${esc(n)}</div>`).join("")}</div>`).join("");
    const m = state.module;
    const inputs = (m === "cleanup" ? field("company", "Company name", "text") + field("period_end", "Period end date", "date") + field("lock_date", "Books locked through", "date")
      : m === "binder" ? field("group", "Group name", "text") + field("period_end", "Period end date", "date") + field("materiality_pct", "Materiality %", "number", settings.materiality_pct) + field("materiality_amt", "Materiality amount", "number", settings.materiality_amt)
      : m === "bank" ? field("company", "Company name", "text") + field("owners", "Owner name(s), comma separated", "text") + field("mixed_threshold", "Receipt review above", "number", "250")
      : m === "forensic" ? field("company", "Company name", "text") + field("lock_date", "Books locked through", "date") + field("approval_threshold", "Purchase approval limit", "number", "5000") + field("weekend_materiality", "Weekend entry materiality", "number", "500")
      : m === "tax" ? field("company", "Company name", "text") + field("as_of", "Sales counted up to", "date")
      : m === "uk_tax" ? field("company", "Company name", "text") + field("as_of", "Review as of", "date")
      : choice("processor", "Processor", [["stripe", "Stripe"], ["paypal", "PayPal"]], "stripe") + field("period_end", "Period end date", "date"))
      + choice("date_format", "Dates in your files", DATE_OPTIONS, settings.date_format);
    $("modal").innerHTML = `<div class="card" role="dialog" aria-label="Pre-flight check"><h2>Pre-flight check</h2>
      <div class="seg">${Object.entries(PILL).map(([k, v]) => `<button class="${k === m ? "on" : ""}" aria-pressed="${k === m}" data-act="module" data-id="${k}">${esc(v)}</button>`).join("")}</div>
      ${cards}
      ${missing.length ? `<div class="problem">Still needed: ${esc(missing.join(", "))}.</div>` : ""}
      <div class="fields">${inputs}</div>
      ${error ? `<div class="problem error">${esc(error)}</div>` : ""}
      <div class="row center"><button class="btn primary" data-act="run">Run check</button><button class="btn" data-act="browse">Add more files</button>
      <button class="btn" data-act="paste">Paste data</button><button class="btn" data-act="cancel-upload">Cancel</button></div></div>`;
    $("modal").hidden = false;
  }

  async function run() {
    const p = state.pending;
    const params = Object.assign({ date_format: settings.date_format, processor: "stripe", materiality_pct: settings.materiality_pct, materiality_amt: settings.materiality_amt }, state.params);
    try {
      const view = await api("/api/run", { module: state.module, upload_id: p.upload_id, params,
        files: p.files.map((f) => ({ file_id: f.file_id, kind: f.kind, sheet: f.sheets.length > 1 ? f.sheet : "", mapping: f.overrides || {} })) });
      closeModal();
      state.pending = null;
      setSession(view);
      state.view = view.module;
      render();
    } catch (e) {
      preflight(e.message);
    }
  }

  async function sample(module) {
    const result = await api("/api/sample", { module });
    const views = result.sessions || [result];
    views.slice().reverse().forEach(setSession);
    state.view = views[0].module;
    render();
    toast("Sample data loaded (fictional Northstar companies).");
  }

  // ---------------------------------------------------------------- views
  const money = (v) => (settings.currency && v !== "" ? settings.currency + v : v);
  const SEV = { block: "Blocking", warn: "Warning", info: "Info" };
  const sev = (k) => `<span class="sev ${k}">${SEV[k]}</span>`;
  const tally = (c) => `<span class="tally">${c.block} blocking &middot; ${c.warn} warnings &middot; ${c.info} info</span>`;

  function homeView() {
    const tiles = [["trial_balance", "Trial Balance", I.tb], ["general_ledger", "General Ledger", I.journal], ["aging", "AR / AP Aging", I.calendar], ["processor_payouts", "Processor Payouts", I.clearing]];
    const tools = [["cleanup", "Forensic Cleanup &amp; Migration Audit", "Find what is broken before you close or migrate.", I.cleanup, ["Blocking", "Warning", "Info"]],
      ["binder", "Multi-Entity Month-End Close Binder", "Schedules, flux and intercompany in one binder.", I.binder, ["BS Tie-Out", "Flux Analysis"]],
      ["clearing", "3-Way Stripe &amp; PayPal Clearing", "Payouts against bank and clearing account.", I.clearing, ["Stripe Payouts", "Fees &amp; Reserves", "Timing Walk"]],
      ["bank", "Bank Feed &amp; AI-Blunder Audit", "Clean payees, catch miscoding, match lump sums.", I.bank, ["10 Checks", "Exact Matching"]],
      ["forensic", "Forensic Diff &amp; Anomalies", "What changed between two snapshots, and what looks unusual.", I.forensic, ["Lock Firewall", "TB Delta"]],
      ["tax", "US Tax &amp; Nexus (2026)", "State thresholds, SaaS tax, 1099-NEC and Schedule M-1.", I.tax, ["50 States + DC", "1099-NEC"]],
      ["uk_tax", "UK Tax 2026/27", "VAT boxes, Corporation Tax, director's loans, payroll and CIS.", I.tax, ["VAT Boxes 1-9", "Marginal Relief"]],
      ["advisor", "Entry Advisor &amp; Doc Extractor", "Read a check, bill, payroll or statement and see exactly what to enter.", I.binder, ["4 Systems", "Proved Math"]],
      ["queue", "Categorizer Review Queue", "Suggested accounts for bank lines, approved by you.", I.cleanup, ["Client Memory", "Lump Sums"]],
      ["statements", "Split-View Financial Statements", "P&amp;L beside Balance Sheet, drillable to the ledger line.", I.statements, ["Net Income Cross-Tie"]],
      ["reports", "Compliance Lock &amp; Audit Trails", "Workpaper packs with input file fingerprints.", I.lock, ["SHA-256 Validated", "Partner Sign-Off"]]];
    const recent = state.recent.length ? `<div class="card recent"><h2>Recent Local Sessions</h2><ul>${state.recent.slice(0, 5).map((r) =>
      `<li><span><strong>${esc(r.entity)}</strong><span class="meta">${esc(r.module_label)}</span>${tally(r.counts)}</span><button class="btn" data-act="resume" data-id="${r.id}">Resume Session</button></li>`).join("")}</ul></div>` : "";
    return `<div class="home-grid"><section class="card"><h2>Start a New Audit or Reconciliation</h2>
      <button class="drop" data-act="browse">${I.folder}<h3>Drop CSV or Excel (.xlsx) exports anywhere</h3><p>Drag files anywhere on this page, or upload from your device (.csv, .xlsx)</p></button>
      <div class="tiles">${tiles.map(([k, t, ic]) => `<button class="tile" data-act="tile" data-id="${k}">${ic}${t}</button>`).join("")}</div>
      <div class="row center"><button class="btn primary" data-act="browse">Browse Files</button><button class="btn" data-act="paste">Paste Data</button><button class="btn" data-act="sample" data-id="cleanup">Try Sample Data</button></div>
      <div class="trust"><span><b>&#10003;</b>Exact Decimal Math</span><span><b>&#10003;</b>Draft-Only Review</span><span><b>&#10003;</b>SHA-256 Audit Trail</span></div></section>
      <section><h2>Accounting Tools &amp; Workflows</h2>${tools.map(([k, t, note, ic, tags]) =>
        `<button class="tool" data-act="nav" data-id="${k}"><span class="box">${ic}</span><span class="body"><strong>${t}</strong><small>${note}</small>${tags.map((x) => `<span class="tag">${x}</span>`).join("")}</span><span class="go">&rarr;</span></button>`).join("")}${recent}</section></div>`;
  }

  // ---------------------------------------------------------------- financial statements
  function statementTable(sections, rows) {
    return `<table class="stmt"><tbody>${sections.map((s) => `<tr class="head"><th colspan="2">${esc(s.title)}</th></tr>${s.lines.map((l) =>
      `<tr class="line" data-act="drill" data-id="${esc(l.account)}" tabindex="0"><td>${esc(l.account)}</td><td class="n">${esc(money(l.amount))}</td></tr>`).join("")}
      <tr class="sum"><td>Total ${esc(s.title)}</td><td class="n">${esc(money(s.total))}</td></tr>`).join("")}${rows.map(([k, v]) =>
      `<tr class="grand"><td>${esc(k)}</td><td class="n">${esc(money(v))}</td></tr>`).join("")}</tbody></table>`;
  }

  function drawer() {
    const d = state.drill;
    if (!d) return "";
    return `<aside class="drawer" aria-label="Transactions behind the balance"><div class="row between"><h2>${esc(d.account)}</h2><button class="btn" data-act="drill-close">Close</button></div>
      <p class="tie ${d.tied ? "ok" : "bad"}">${d.tied ? `Ledger lines tie to the trial balance: ${esc(money(d.trial_balance))} &#10003;`
        : `Trial balance ${esc(money(d.trial_balance))}; ledger lines ${esc(money(d.ledger_total))}; not in this ledger: ${esc(money(d.variance))}`}</p>
      <div class="scroll"><table><thead><tr><th>Date</th><th>Transaction</th><th>Name &amp; Memo</th><th class="n">Debit</th><th class="n">Credit</th><th class="n">Balance</th></tr></thead><tbody>${d.entries.map((e) =>
      `<tr><td>${esc(e.date)}</td><td>${esc(e.txn_id)}</td><td>${esc(e.name)}<span class="meta">${esc(e.memo)}</span></td><td class="n">${esc(money(e.debit))}</td><td class="n">${esc(money(e.credit))}</td><td class="n">${esc(e.balance)}</td></tr>`).join("")
      || '<tr><td colspan="6" class="empty">No ledger lines for this account in the file.</td></tr>'}</tbody></table></div></aside>`;
  }

  const fileInput = (slot, label, accept) => `<label><span>${esc(label)}</span><input type="file" data-up="${slot}" accept="${accept || ".csv,.xlsx,.tsv,.txt"}"></label>`;
  const textInput = (key, label, type) => `<label>${esc(label)}<input type="${type || "text"}" data-form="${key}" value="${esc(state.form[key] || "")}"></label>`;
  const dateFormat = () => `<label>Dates in your files<select data-form="date_format">${DATE_OPTIONS.map(([v, t]) =>
    `<option value="${v}"${v === (state.form.date_format || settings.date_format) ? " selected" : ""}>${esc(t)}</option>`).join("")}</select></label>`;

  // The offline app reads PDFs and pictures in the browser; only their text reaches the Python checks.
  const reader = () => import("./doc_ocr.js");
  const PICTURES = ".png,.jpg,.jpeg,.webp";

  async function uploads() {
    const files = [];
    for (const input of document.querySelectorAll("[data-up]")) {
      for (let f of input.files) {
        if (OFFLINE && input.dataset.up === "bank_feed" && /\.pdf$/i.test(f.name)) {
          toast("Reading the statement\u2026");
          const csv = await (await reader()).statementToCsv(f, state.form.date_format || settings.date_format);
          f = new File([csv], f.name.replace(/\.pdf$/i, ".csv"), { type: "text/csv" });
        }
        files.push({ slot: input.dataset.up, name: f.name, content_base64: await toBase64(f) });
      }
    }
    return files;
  }

  const fileButtons = (result) => result.files.length ? `<div class="row">${result.files.map((n) =>
    `<button class="btn" data-act="get-file" data-id="${result.id}/${esc(n)}">${esc(n)}</button>`).join("")}
    <button class="btn primary" data-act="get-zip" data-id="${result.id}">All files (.zip)</button></div>` : "";

  // ---------------------------------------------------------------- financial statements and ratios
  async function runFinance() {
    state.fin = await api("/api/finance", { files: await uploads(), months: state.form.months, date_format: state.form.date_format || settings.date_format,
      session_id: "" });
    state.drill = null;
    render();
  }

  const BADGE = { Healthy: "good", Watch: "watch", Risk: "bad" };

  function statementsView() {
    const session = state.session && state.session.has_statements ? state.session : null;
    const load = `<section class="card"><h2>Trial balances</h2><div class="slots">${fileInput("current", "Current trial balance")}
      ${fileInput("prior", "Prior trial balance (for cash flow and comparisons)")}${fileInput("gl", "General ledger (for drill-down)")}</div>
      <div class="fields">${textInput("months", "Months of profit and loss in the current balance", "number")}${dateFormat()}</div>
      <div class="row"><button class="btn primary" data-act="fin-run">Build statements</button><button class="btn" data-act="fin-sample">Try Sample Data</button>
      ${session ? `<button class="btn" data-act="fin-session">Use ${esc(session.entity)} files</button>` : ""}</div></section>`;
    const r = state.fin;
    if (!r) return `<div class="full">${load}</div>`;
    const t = r.statements;
    const pill = (ok, good, bad) => `<span class="tie ${ok ? "ok" : "bad"}">${ok ? good + " &#10003;" : bad}</span>`;
    const other = t.unclassified.length ? `<section class="card"><h2>Unclassified accounts</h2><p class="note">Give these an account type to place them on a statement.</p>
      <table class="stmt"><tbody>${t.unclassified.map((l) => `<tr><td>${esc(l.account)}</td><td class="n">${esc(l.amount)}</td></tr>`).join("")}</tbody></table></section>` : "";
    const flow = r.cash_flow ? `<section class="card"><h2>Statement of Cash Flows (indirect)</h2>
      <div class="row">${pill(r.cash_flow.tied, `Cash ties: ${esc(money(r.cash_flow.beginning_cash))} + ${esc(money(r.cash_flow.net_change))} = ${esc(money(r.cash_flow.ending_cash))}`, "Cash does not tie")}</div>
      <table class="stmt"><tbody>${r.cash_flow.sections.map((s) => `<tr class="head"><th colspan="2">${esc(s.title)}</th></tr>${s.lines.map((l) =>
      `<tr><td>${esc(l.account)}</td><td class="n">${esc(money(l.amount))}</td></tr>`).join("")}<tr class="sum"><td>Net cash from ${esc(s.title.toLowerCase())}</td><td class="n">${esc(money(s.total))}</td></tr>`).join("")}
      <tr class="grand"><td>Ending cash</td><td class="n">${esc(money(r.cash_flow.ending_cash))}</td></tr></tbody></table></section>` : "";
    const ratios = r.ratios.length ? `<section class="card"><h2>Financial Ratios</h2><div class="scroll"><table class="ratios"><thead><tr><th>Ratio</th><th class="n">Value</th><th>Status</th><th>What changed</th></tr></thead><tbody>${r.ratios.map((x) =>
      `<tr><td><strong>${esc(x.name)}</strong><span class="meta">${esc(x.category)} &middot; ${esc(x.formula)}</span></td><td class="n">${esc(x.value)}</td><td>${x.badge ? `<span class="badge ${BADGE[x.badge]}">${x.badge}</span>` : ""}</td><td>${esc(x.note)}</td></tr>`).join("")}</tbody></table></div></section>` : "";
    return `<div class="full">${load}</div><div class="row center">${pill(t.tied, `P&amp;L Net Income ${esc(money(t.net_income))} = Balance Sheet Net Income`,
        `Untied: P&amp;L ${esc(money(t.net_income))}, Balance Sheet ${esc(money(t.balance_sheet_net_income))}, variance ${esc(money(t.variance))}`)}</div>
      <p class="note center">Click any account to see the ledger lines behind it.</p><div class="split">
      <section class="card"><h2>Profit &amp; Loss</h2>${statementTable(t.profit_and_loss, [["Gross Profit", t.gross_profit], ["Net Income", t.net_income]])}</section>
      <section class="card"><h2>Balance Sheet</h2>${statementTable(t.balance_sheet, [["Current-Period Net Income", t.balance_sheet_net_income], ["Total Assets", t.total_assets], ["Total Liabilities & Equity", t.total_liabilities_and_equity]])}</section></div>
      ${other}<div class="full">${flow}${ratios}${r.notes.map((n) => `<div class="problem">${esc(n)}</div>`).join("")}${fileButtons(r)}</div>${drawer()}`;
  }

  // ---------------------------------------------------------------- categorizer review queue
  const country = () => `<label>Tax rules<select data-form="jurisdiction">${[["US", "United States"], ["UK", "United Kingdom"]].map(([v, t]) =>
    `<option value="${v}"${v === (state.form.jurisdiction || "US") ? " selected" : ""}>${t}</option>`).join("")}</select></label>`;

  async function runQueue() {
    state.queue = await api("/api/categorize", { files: await uploads(), company: state.form.company, jurisdiction: state.form.jurisdiction || "US",
      date_format: state.form.date_format || settings.date_format });
    state.exported = null;
    render();
  }

  const TIER = { CLIENT_HISTORY: "Client history", MERCHANT_RULE: "Merchant rule", MCC: "Category code", SIMILARITY: "Similar postings", OPEN_ITEMS: "Open items", NONE: "No match" };
  const ACTION = { CATEGORIZE: "Categorize", TRANSFER: "Transfer", SPLIT_REQUIRED: "Split required", MATCH_INVOICE_OR_BILL: "Match invoice or bill", REVIEW_RECEIPT: "Review receipt" };
  const STATE_OF = { SUGGESTED: ["Suggested", "info"], NEEDS_HUMAN_REVIEW: ["Needs review", "watch"], APPROVED: ["Approved", "good"] };

  function queueView() {
    const load = `<section class="card"><h2>Bank and card lines</h2><div class="slots">${fileInput("bank_feed", OFFLINE ? "Bank or card feed (file or PDF statement)" : "Bank or card feed", OFFLINE ? ".csv,.xlsx,.tsv,.txt,.pdf" : "")}
      ${fileInput("posted_gl", "Historical general ledger (teaches the client's habits)")}${fileInput("open_ar_ap", "Open invoices and bills (for lump sums)")}</div>
      <div class="fields">${textInput("company", "Client company name")}${country()}${dateFormat()}</div>
      <div class="row"><button class="btn primary" data-act="queue-run">Categorize</button><button class="btn" data-act="queue-sample">Try Sample Data</button></div></section>`;
    const q = state.queue;
    if (!q) return `<div class="full">${load}</div>`;
    const approved = q.rows.filter((r) => r.status === "APPROVED").length;
    const rows = q.rows.map((r) => {
      const names = [...new Set([r.account, ...r.candidates.map((c) => c.account), ...q.accounts].filter(Boolean))];
      const match = r.match ? `<span class="meta">${esc(r.match.status.replace(/_/g, " "))}: ${esc(r.match.combinations.map((c) => c.map((d) => d.doc_id).join(" + ")).join("  or  "))}</span>` : "";
      const near = !r.account && r.candidates.length ? `<span class="meta">Closest: ${esc(r.candidates.map((c) => `${c.account} (${c.score})`).join(", "))}</span>` : "";
      return `<tr><td>${esc(r.date)}<span class="meta">${esc(r.description)}</span></td><td class="n">${esc(money(r.amount))}</td>
        <td><select data-account="${r.n}" aria-label="Account"${r.status === "APPROVED" ? " disabled" : ""}><option value="">Choose an account</option>${names.map((a) => `<option${a === r.account ? " selected" : ""}>${esc(a)}</option>`).join("")}</select>
          <span class="meta">${esc([r.account_code, r.sub_category, r.class, r.deductible_pct ? r.deductible_pct + "% deductible" : "", r.is_1099 ? "1099" : ""].filter(Boolean).join(" · "))}</span></td>
        <td>${esc(ACTION[r.action] || r.action)}<span class="meta">${esc(TIER[r.tier] || r.tier)}: ${esc(r.why)}</span>${match}${near}${r.flags.map((f) => `<span class="tag">${esc(f.replace(/_/g, " "))}</span>`).join("")}</td>
        <td><span class="badge ${STATE_OF[r.status][1]}">${STATE_OF[r.status][0]}</span></td>
        <td>${r.status === "APPROVED" ? "" : `<button class="btn" data-act="queue-approve" data-id="${r.n}">Approve</button>`}</td></tr>`;
    }).join("");
    const out = state.exported ? `<section class="card"><h2>Import files</h2>${fileButtons(state.exported)}${state.exported.held.map((h) => `<p class="note">${esc(h)}</p>`).join("")}</section>` : "";
    return `<div class="full">${load}</div><section class="card register"><div class="head"><h2>Review Queue: ${esc(q.company)}</h2><div class="toolbar">
      <span class="note">${approved} of ${q.rows.length} approved</span><button class="btn" data-act="queue-approve-all">Approve all suggested</button>
      <button class="btn primary" data-act="queue-export">Export approved (QBO, Xero, NetSuite, Tally)</button></div></div>
      <div class="scroll"><table class="queue"><thead><tr><th>Line</th><th class="n">Amount</th><th>Account</th><th>Action and reason</th><th>State</th><th></th></tr></thead><tbody>${rows}</tbody></table></div></section>${out}`;
  }

  // ---------------------------------------------------------------- entry advisor and document reader
  const DOC_KINDS = [["", "Work it out"], ["check", "Check"], ["bill", "Vendor Bill or Invoice"], ["payroll", "Payroll Summary"], ["bank_statement", "Bank Statement"], ["loan_statement", "Loan Statement"]];
  const ERP = [["qbo", "QuickBooks Online"], ["xero", "Xero"], ["netsuite", "NetSuite"], ["tally", "TallyPrime"]];

  async function readDocument(dropped) {
    const input = document.querySelector('[data-up="document"]');
    const picked = dropped || (input && input.files[0]);
    let files;
    state.readNotes = [];
    if (OFFLINE && picked && /\.(pdf|png|jpe?g|webp)$/i.test(picked.name)) {
      state.doc = null;
      render();
      const read = await (await reader()).readDocument(picked, (text) => toast(text));
      state.form.text = read.text;
      state.readNotes = read.notes;
      toast("Document read.");
      files = [];
    } else {
      files = dropped ? [{ slot: "document", name: dropped.name, content_base64: await toBase64(dropped) }] : await uploads();
    }
    state.doc = await api("/api/document", { files, text: state.form.text || "", kind: state.form.kind || "", company: state.form.company || "",
      lock_date: state.form.lock_date || "", jurisdiction: state.form.jurisdiction || "US", date_format: state.form.date_format || settings.date_format });
    render();
  }

  function blueprintCard(b) {
    const cell = (v) => (v ? esc(/^-?[0-9.]+$/.test(v) ? money(v) : v) : "&mdash;");
    return `<section class="card" id="blueprint"><h2>${esc(b.title)}</h2><p class="note">${esc(b.domain)} &middot; ${esc(b.event_id)}${b.total ? ` &middot; Balanced: ${esc(money(b.total))}` : ""}</p>
      <h4>Field guide</h4><table class="walk"><tbody>${b.field_guide.filter(([, v]) => v).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>
      <h4>Entry</h4><table class="entry"><thead><tr><th>Account</th><th class="n">Debit</th><th class="n">Credit</th></tr></thead><tbody>${b.journal.map((l) =>
      `<tr><td>${esc(l.code)} ${esc(l.account)}</td><td class="n">${cell(l.debit)}</td><td class="n">${cell(l.credit)}</td></tr>`).join("")}</tbody></table>
      ${(b.notes || []).map((n) => `<div class="problem">${esc(n)}</div>`).join("")}
      ${b.steps ? `<h4>Screen by screen</h4><div class="seg">${ERP.map(([k, t]) => `<button class="${state.erp === k ? "on" : ""}" aria-pressed="${state.erp === k}" data-act="erp" data-id="${k}">${t}</button>`).join("")}</div>
      <ol>${b.steps[state.erp].map((s) => `<li>${esc(s)}</li>`).join("")}</ol>
      <h4>Statement impact</h4><table class="walk"><tbody>${[["Profit and loss", b.impact.pl], ["Balance sheet", b.impact.bs], ["Cash flow", b.impact.cf], ["Sub-ledger", b.impact.subledger]].map(([k, v]) => `<tr><td>${k}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>` : ""}
      <h4>Common mistakes</h4><ul>${b.mistakes.map((m) => `<li>${esc(m)}</li>`).join("")}</ul></section>`;
  }

  function advisorView() {
    const d = state.doc;
    const load = `<section class="card"><h2>Read a document</h2><p class="note">Drop a file on this page, choose one, or paste the text.</p>
      <div class="slots">${fileInput("document", "Check, bill, payroll summary or statement", ".txt,.csv,.xlsx,.tsv,.pdf" + (OFFLINE ? "," + PICTURES : ""))}</div>
      <textarea data-form="text" aria-label="Document text" placeholder="Paste the text of the document here">${esc(state.form.text || "")}</textarea>
      <div class="fields"><label>Document type<select data-form="kind">${DOC_KINDS.map(([v, t]) => `<option value="${v}"${v === (state.form.kind || "") ? " selected" : ""}>${t}</option>`).join("")}</select></label>
      ${textInput("company", "Your company name")}${textInput("lock_date", "Books locked through", "date")}${country()}${dateFormat()}</div>
      ${(state.readNotes || []).map((n) => `<p class="note">${esc(n)}</p>`).join("")}
      <div class="row"><button class="btn primary" data-act="doc-read">Check the math and draft the entry</button></div>
      <p class="note">Samples: ${DOC_KINDS.slice(1).map(([v, t]) => `<button class="link" data-act="doc-sample" data-id="${v}">${t}</button>`).join(" &middot; ")}</p></section>`;
    const result = d ? `<section class="card"><h2>${esc(d.label)}</h2><span class="badge ${d.quarantined ? "bad" : "good"}">${d.quarantined ? "Quarantined" : "Math verified"}</span>
      <table class="walk"><tbody>${d.fields.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>
      ${d.findings.map((f) => `<div class="problem ${f.severity === "block" ? "error" : ""}">${sev(f.severity)} <code>${esc(f.code)}</code> ${esc(f.message)}</div>`).join("")}
      ${d.files.length ? "<h4>Import files</h4>" + fileButtons(d) : ""}${d.held.map((h) => `<p class="note">${esc(h)}</p>`).join("")}</section>` : "";
    const blueprint = d && d.blueprint ? d.blueprint : state.blueprint;
    const events = `<section class="card"><h2>Find an accounting event</h2><div class="fields">${textInput("query", "What happened? For example: customer refund, loan payment")}</div>
      <div class="row"><button class="btn" data-act="advisor-search">Search the ${state.form.jurisdiction === "UK" ? "UK" : "40"} events</button></div>
      <div class="events">${(state.events || []).map((e) => `<button class="link" data-act="advisor-open" data-id="${e.event_id}">${esc(e.title)} <span class="meta">${esc(e.domain)}</span></button>`).join("")}</div></section>`;
    return `<div class="full">${load}${result}${blueprint ? blueprintCard(blueprint) : ""}${events}</div>`;
  }

  const strip = (module) => `<div class="dock"><span>Drop CSV or Excel (.xlsx) files here</span><span class="row">
    <button class="link" data-act="browse">Browse</button>&middot;<button class="link" data-act="paste">Paste</button>&middot;<button class="link" data-act="sample" data-id="${module}">Try Sample Data</button></span></div>`;

  function visible() {
    const q = state.query.toLowerCase();
    return state.session.findings.filter((f) => (state.filter === "all" || f.severity === state.filter)
      && (!q || (f.title + " " + f.code + " " + f.ref + " " + f.message).toLowerCase().includes(q)));
  }

  function findingRows() {
    const rows = visible();
    if (!rows.length) return '<tr><td colspan="5" class="empty">Nothing to show with this filter.</td></tr>';
    return rows.map((f) => {
      const mark = (state.session.review[f.key] || {}).status || f.aje_ids.map((a) => (state.session.review[a] || {}).status).find(Boolean);
      return `<tr class="${f.severity}${state.selected === f.key ? " on" : ""}" data-act="finding" data-id="${f.key}" tabindex="0">
        <td class="c-no num">${state.session.findings.indexOf(f) + 1}</td><td>${sev(f.severity)}${mark ? `<span class="tag">${esc(mark)}</span>` : ""}</td>
        <td><strong>${esc(f.title)}</strong><span class="meta">Ref: ${esc(f.ref || "n/a")}</span><span class="meta"><code>${esc(f.code)}</code></span></td>
        <td>${esc(f.message)}${f.how_to_fix.length ? `<span class="next">Next: ${esc(f.how_to_fix[0])}</span>` : ""}</td>
        <td class="n impact">${esc(money(f.impact))}</td></tr>`;
    }).join("");
  }

  function register() {
    const c = state.session.counts;
    const filters = [["all", "All", state.session.findings.length], ["block", "Blocking", c.block], ["warn", "Warnings", c.warn], ["info", "Info", c.info]];
    return `<section class="card register"><div class="head"><h2>Prioritized Exception Register</h2><div class="toolbar"><div class="seg">${filters.map(([k, t, n]) =>
      `<button class="${state.filter === k ? "on" : ""}" aria-pressed="${state.filter === k}" data-act="filter" data-id="${k}">${t} (${n})</button>`).join("")}</div>
      <input type="search" id="search" placeholder="Search" aria-label="Search findings" value="${esc(state.query)}"></div></div>
      <div class="scroll"><table class="exceptions"><thead><tr><th class="c-no">#</th><th class="c-sev">Severity</th><th class="c-issue">Issue &amp; Reference</th><th>Explanation &amp; Next Steps</th><th class="c-money n">$ Impact</th></tr></thead>
      <tbody id="rows">${findingRows()}</tbody></table></div></section>`;
  }

  function jeCard(a) {
    const status = (state.session.review[a.id] || {}).status;
    const badge = status === "approved" ? "Approved" : status === "flagged" ? "Flagged for Partner Review" : a.badge;
    const dash = (v) => (v ? esc(money(v)) : "&mdash;");
    return `<article class="je"><header><strong>${esc(a.id)} &middot; Balanced: ${esc(money(a.total))}</strong><span class="tag">${esc(badge)}</span></header>
      <table><thead><tr><th>Account</th><th class="n">Debit</th><th class="n">Credit</th></tr></thead><tbody>${a.lines.map((l) => {
        const credit = l.credit && !l.debit;
        return `<tr><td class="${credit ? "cr" : ""}">${credit ? "To " : ""}${esc(l.account)}${l.entity ? `<span class="meta">${esc(l.entity)}</span>` : ""}</td><td class="n">${dash(l.debit)}</td><td class="n">${dash(l.credit)}</td></tr>`;
      }).join("")}</tbody></table><div class="memo-foot"><strong>Memo:</strong> ${esc(a.memo)} <span class="meta">Dated ${esc(a.date)}</span></div></article>`;
  }

  function tbCard() {
    const tb = state.session.tb;
    if (!(tb.summary_lines || []).length) {
      return `<div class="tb-card"><h4>${esc(tb.title)}</h4>${tbTable(tb)}${tb.note ? `<p class="note">${esc(tb.note)}</p>` : ""}</div>`;
    }
    const heading = state.session.module === "cleanup" ? "Before vs. After Trial Balance" : "Combined vs. Consolidated Trial Balance";
    return `<div class="tb-card"><h4>${heading}</h4>${tb.summary_lines.map((l) =>
      `<div class="tb-line"><strong>${esc(l.label)}:</strong> Dr ${esc(money(l.debit))} | Cr ${esc(money(l.credit))} (Diff: ${esc(money(l.diff))})</div>`).join("")}<p class="note">${esc(tb.note)}</p></div>`;
  }

  function tbTable(tb) {
    const columns = tb.columns.map((_, i) => i);
    const isMoney = (i) => (tb.numeric ? tb.numeric.includes(i) : i >= (tb.columns.length > 2 ? 2 : 1));
    const numeric = (i) => (isMoney(i) ? " class=\"n\"" : "");
    const cells = (r, tag) => columns.map((i) => `<${tag}${numeric(i)}>${esc(numeric(i) && tag === "td" ? money(r[i]) : r[i])}</${tag}>`).join("");
    const rows = tb.rows;
    return `<div class="scroll"><table><thead><tr>${cells(tb.columns, "th")}</tr></thead><tbody>${rows.map((r) => `<tr>${cells(r, "td")}</tr>`).join("")}
      ${tb.total ? `<tr class="total">${cells(tb.total, "td")}</tr>` : ""}</tbody></table></div>`;
  }

  function inspector() {
    const f = state.session.findings.find((x) => x.key === state.selected);
    if (!f) return '<div class="empty">Choose a row in the register to inspect it.</div>';
    const ajes = state.session.ajes.filter((a) => f.aje_ids.includes(a.id));
    const item = ajes.length ? ajes[0].id : f.key;
    const review = state.session.review[item] || { status: "", note: "", checks: [] };
    const done = (state.session.review[f.key] || { checks: [] }).checks;
    return `<strong>${esc(f.title)}</strong><div class="row">${sev(f.severity)}<span class="note">Code: ${esc(f.code)} &middot; Ref: ${esc(f.ref || "n/a")} &middot; $ Impact ${esc(money(f.impact))}</span></div><p>${esc(f.message)}</p>
      ${ajes.length ? "<h4>Draft entry</h4>" + ajes.map(jeCard).join("") : ""}
      <h4>Reconciliation math walk</h4><table class="walk"><tbody>${f.walk.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>
      <h4>How to Fix in QBO / Xero</h4><div class="checks">${f.how_to_fix.map((s, i) => `<label><input type="checkbox" data-check="${i}"${done.includes(i) ? " checked" : ""}>${esc(s)}</label>`).join("")}</div>
      <h4>Review</h4><div class="row">${ajes.length ? `<button class="btn primary" data-act="approve" data-id="${item}">${review.status === "approved" ? "Approved (undo)" : "Approve Entry"}</button>` : ""}
      <button class="btn" data-act="flag" data-id="${item}">${review.status === "flagged" ? "Flagged (undo)" : "Flag for Partner Review"}</button><button class="btn" data-act="note">Add Reviewer Note</button></div>
      ${state.noteOpen || review.note ? `<p><textarea id="note" maxlength="4000" placeholder="Reviewer note">${esc(review.note)}</textarea></p><button class="btn" data-act="save-note" data-id="${item}">Save note</button>` : ""}`;
  }

  function sidePanel() {
    const s = state.session;
    const tab = (id, text) => `<button class="${state.tab === id ? "on" : ""}" aria-pressed="${state.tab === id}" data-act="tab" data-id="${id}">${text}</button>`;
    const overview = s.side
      ? `<div class="tb-card"><h4>${esc(s.side.title)}</h4>${s.side.rows.length ? tbTable(s.side) : '<div class="empty">None.</div>'}<p class="note">${esc(s.side.note)}</p></div>`
      : (s.ajes.length ? s.ajes.map(jeCard).join("") : '<div class="empty">No entries drafted.</div>') + tbCard();
    return `<section class="card" id="side"><div class="seg wide">${tab("ajes", s.side ? "Overview" : `All AJEs (${s.ajes.length})`)}${tab("inspect", "Inspector")}</div>
      ${state.tab === "ajes" ? overview : inspector()}</section>`;
  }

  function kpiCard(k) {
    const value = k.label === "Cleanup Risk Grade" ? "Grade " + k.value : k.money ? money(k.value) : k.value;
    const label = KPI_LABELS[k.label] || k.label.charAt(0) + k.label.slice(1).toLowerCase();
    return `<button class="kpi ${k.tone}" data-act="kpi" data-id="${k.action}"><em>&#8599;</em><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(k.sub || "")}</small></button>`;
  }

  function auditView() {
    const s = state.session;
    if (!s || s.module !== state.view) {
      return strip(state.view) + `<div class="card empty">No ${esc(PILL[state.view])} has been run yet. Add your files or try the sample data.</div>`;
    }
    return strip(state.view) + `<div class="kpis">${s.kpis.map(kpiCard).join("")}</div><div class="bench">${register()}${sidePanel()}</div>`;
  }

  function needSession(body) {
    return state.session ? body(state.session) : '<div class="card empty">Run a check first, or try the sample data from Home.</div>';
  }

  const VIEWS = {
    home: homeView, cleanup: auditView, binder: auditView, clearing: auditView, bank: auditView, forensic: auditView,
    tax: () => auditView() + taxLookup(), uk_tax: auditView, queue: queueView, advisor: advisorView,
    statements: statementsView,
    tb: () => needSession((s) => `<section class="card"><h2>${esc(s.tb.title)}</h2>${tbTable(s.tb)}<p class="note">${esc(s.tb.note)}</p>
      ${(s.tb.causes || []).length ? `<h4>Candidate causes of unexplained residual</h4><table class="walk"><tbody>${s.tb.causes.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(money(v))}</td></tr>`).join("")}</tbody></table>` : ""}</section>`),
    register: () => needSession(() => `<div class="bench">${register()}${sidePanel()}</div>`),
    journals: () => needSession((s) => `<section class="full">${s.ajes.length ? s.ajes.map(jeCard).join("") : '<div class="card empty">No entries drafted.</div>'}
      <p class="note">Drafts only. Nothing is posted anywhere.</p></section>`),
    reports: () => needSession((s) => `<div class="full"><section class="card"><h2>Workpapers</h2><div class="row">
      <button class="btn" data-act="report">Open Report</button><button class="btn" data-act="print">Print PDF</button><button class="btn primary" data-act="download">Download Pack (.zip)</button></div>
      <p class="note">The pack holds: ${esc(s.files.join(", "))}, reviewer_notes.csv and reviewer_notes.json.</p></section><br>
      <section class="card"><h2>SHA-256 audit trail</h2><table><thead><tr><th>Input file</th><th class="n">Data rows</th><th>SHA-256 (first 16)</th></tr></thead><tbody>${s.inputs.map((i) =>
      `<tr><td>${esc(i.file)}</td><td class="n">${i.rows}</td><td><code>${esc(i.sha256)}</code></td></tr>`).join("")}</tbody></table><p class="note">Run at ${esc(s.run_at)} (UTC).</p>
      ${s.notes.map((n) => `<div class="note">${esc(n)}</div>`).join("")}</section></div>`),
    settings: () => `<section class="card full"><h2>Settings</h2><div class="fields">
      <label>Default date format<select data-setting="date_format">${DATE_OPTIONS.map(([v, t]) => `<option value="${v}"${v === settings.date_format ? " selected" : ""}>${t}</option>`).join("")}</select></label>
      <label>Flux materiality %<input type="number" min="0" data-setting="materiality_pct" value="${esc(settings.materiality_pct)}"></label>
      <label>Flux materiality amount<input type="number" min="0" data-setting="materiality_amt" value="${esc(settings.materiality_amt)}"></label>
      <label>Currency symbol (screen only)<select data-setting="currency">${["", "$", "\u00a3", "\u20ac", "\u20b9"].map((c) => `<option value="${c}"${c === settings.currency ? " selected" : ""}>${c || "None"}</option>`).join("")}</select></label></div>
      <div class="row"><button class="btn" data-act="clear">Clear Session Data</button><button class="btn" data-act="forget">Forget Client Vendor Memory</button></div><p class="note">Deletes every uploaded file and result held by this run.</p></section>`,
  };

  // ---------------------------------------------------------------- state tax lookup
  const STATES = BOOT.states || [];
  function taxLookup() {
    const l = state.lookup;
    return `<section class="card"><h2>SaaS taxability by state</h2><div class="fields">
      <label>State<select data-lookup="state"><option value="">Choose a state</option>${STATES.map(([c, n]) => `<option value="${c}"${c === l.state ? " selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label>Customer<select data-lookup="customer_type">${[["", "Not known"], ["b2b", "Business"], ["b2c", "Consumer"]].map(([v, t]) => `<option value="${v}"${v === l.customer_type ? " selected" : ""}>${t}</option>`).join("")}</select></label>
      <label>Sale date<input type="date" data-lookup="date" value="${esc(l.date)}"></label></div>
      ${l.rows ? `<table class="walk"><tbody>${l.rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>` : ""}</section>`;
  }

  // ---------------------------------------------------------------- frame
  function render() {
    const s = state.session;
    const sideAt = $("side") && state.tab === "inspect" && state.lastSelected === state.selected ? $("side").scrollTop : 0;
    state.lastSelected = state.selected;
    $("nav").innerHTML = NAV.map((n) => typeof n === "string" ? `<div class="group">${esc(n)}</div>`
      : `<button data-act="nav" data-id="${n[0]}" class="${state.view === n[0] ? "on" : ""}">${n[2]}<span>${esc(n[0] === "tb" && s && s.module === "bank" ? "Suggestions" : n[0] === "tb" && s && s.module === "tax" ? "Nexus Table" : n[0] === "tb" && s && s.module === "uk_tax" ? "VAT Return" : n[1])}</span></button>`).join("");
    const TITLES = { queue: "Categorizer Review Queue", advisor: "Entry Advisor & Document Extractor", statements: "Financial Statements & Ratios" };
    const home = state.view === "home" || !!TITLES[state.view];
    const moduleView = PILL[state.view] ? state.view : "";
    const mod = home ? "" : moduleView || (s && s.module) || "";
    const show = !home && s && (!moduleView || s.module === moduleView) ? s : null;
    $("top-title").textContent = show ? `${show.entity} \u00b7 ${PILL[mod]}` : mod ? PILL[mod] : TITLES[state.view] || "CloseTie \u00b7 Local Workbench";
    $("top-sub").textContent = show ? show.subtitle.replace("Lock Date:", "Books Locked Through:") : "";
    $("foot-entity").textContent = s ? s.entity : "No client loaded";
    $("quit").innerHTML = I.quit + "Quit Server";
    $("quit").hidden = OFFLINE;
    const off = show ? "" : " disabled";
    $("top-actions").innerHTML = (home ? '<button class="btn" data-act="sample" data-id="everything">Try Sample Pack</button>' : "")
      + `<button class="btn" data-act="report"${off}>Open Report</button><button class="btn" data-act="print"${off}>Print PDF</button><button class="btn" data-act="download"${off}>Download Pack (.zip)</button>`;
    $("view").innerHTML = VIEWS[state.view]();
    if ($("side")) $("side").scrollTop = sideAt;
  }

  async function review(item, change) {
    const result = await api("/api/review-state", Object.assign({ session_id: state.session.id, item }, change));
    state.session.review = result.review;
    render();
  }

  const ACTIONS = {
    nav: (id) => {
      if (PILL[id]) {
        const match = state.recent.find((r) => r.module === id);
        if (match && (!state.session || state.session.module !== id)) return openSession(match.id, id);
      }
      state.view = id; render(); window.scrollTo(0, 0);
    },
    browse: () => $("picker").click(),
    tile: (id) => { state.tag = id; $("picker").click(); },
    paste: pasteModal,
    "paste-go": async () => {
      const text = $("paste-box").value;
      if (!text.trim()) return toast("Paste some rows first.", true);
      await inspected(await api("/api/inspect", { paste: text, name: "pasted data", date_format: state.params.date_format || settings.date_format, upload_id: state.pending && state.pending.upload_id }));
    },
    close: () => (state.pending ? preflight() : closeModal()),
    "cancel-upload": () => { state.pending = null; closeModal(); },
    "drop-file": (id) => { state.pending.files = state.pending.files.filter((f) => f.file_id !== id); if (state.pending.files.length) preflight(); else ACTIONS["cancel-upload"](); },
    module: (id) => { state.module = id; preflight(); },
    run,
    sample,
    "get-file": (id) => download("/api/file/" + id),
    "get-zip": (id) => download("/api/download/" + id + ".zip"),
    "queue-sample": async () => { state.queue = await api("/api/categorize", { sample: true, jurisdiction: state.form.jurisdiction || "US" }); state.exported = null; render(); },
    "queue-run": runQueue,
    "queue-approve": async (n) => {
      const pick = document.querySelector(`[data-account="${n}"]`);
      state.queue.rows = (await api("/api/approve", { id: state.queue.id, n: Number(n), account: pick ? pick.value : "" })).rows;
      state.exported = null;
      render();
    },
    "queue-approve-all": async () => {
      for (const r of state.queue.rows.filter((x) => x.status === "SUGGESTED" && x.account)) {
        state.queue.rows = (await api("/api/approve", { id: state.queue.id, n: r.n })).rows;
      }
      state.exported = null;
      render();
    },
    "queue-export": async () => { state.exported = await api("/api/export-queue", { id: state.queue.id }); render(); },
    "doc-sample": async (id) => { state.readNotes = []; state.doc = await api("/api/document", { sample: id, jurisdiction: state.form.jurisdiction || "US" }); render(); },
    "doc-read": () => readDocument(),
    erp: (id) => { state.erp = id; render(); },
    "advisor-search": async () => { state.events = (await api("/api/advisor", { query: state.form.query || "", jurisdiction: state.form.jurisdiction || "US" })).events; state.blueprint = null; render(); },
    "advisor-open": async (id) => { state.blueprint = (await api("/api/advisor", { event_id: id })).blueprint; render(); $("blueprint").scrollIntoView(); },
    "fin-sample": async () => { state.fin = await api("/api/finance", { sample: true }); state.drill = null; render(); },
    "fin-run": runFinance,
    "fin-session": async () => { state.fin = await api("/api/finance", { session_id: state.session.id, months: state.form.months }); state.drill = null; render(); },
    resume: (id) => openSession(id),
    filter: (id) => { state.filter = id; render(); },
    finding: (id) => { state.selected = id; state.tab = "inspect"; state.noteOpen = false; render(); },
    tab: (id) => { state.tab = id; render(); },
    drill: async (id) => { state.drill = await api("/api/finance", { id: state.fin.id, account: id }); render(); },
    "drill-close": () => { state.drill = null; render(); },
    kpi: (id) => {
      if (id === "tb" || id === "reports") state.view = id; else state.filter = id || "all";
      render();
    },
    approve: (id) => review(id, { status: (state.session.review[id] || {}).status === "approved" ? "" : "approved" }),
    flag: (id) => review(id, { status: (state.session.review[id] || {}).status === "flagged" ? "" : "flagged" }),
    note: () => { state.noteOpen = true; render(); $("note").focus(); },
    "save-note": async (id) => { await review(id, { note: $("note").value }); toast("Note saved for this session and its download."); },
    report: () => openPage("/api/report/" + state.session.id),
    print: () => openPage("/api/report/" + state.session.id, true),
    download: () => download("/api/download/" + state.session.id + ".zip"),
    forget: async () => {
      await api("/api/forget-memory", {});
      state.queue = null; state.exported = null;
      toast("Vendor memory deleted.");
    },
    clear: async () => {
      await api("/api/clear-session", {});
      try { localStorage.removeItem("closetie.settings"); } catch (e) { /* nothing stored */ }
      settings = DEFAULTS; state.session = null; state.recent = []; state.pending = null; state.params = {}; render(); toast("Session data deleted.");
    },
    quit: async () => {
      await api("/api/shutdown", {});
      document.body.innerHTML = '<div class="card empty">CloseTie has stopped and its temporary files are deleted. You can close this tab.</div>';
    },
  };

  document.addEventListener("click", (event) => {
    const target = event.target.closest("[data-act]");
    if (!target || target.disabled || state.busy) return;
    const work = ACTIONS[target.dataset.act];
    if (!work) return;
    const slow = ["run", "sample", "paste-go", "queue-sample", "queue-run", "queue-approve", "queue-approve-all", "doc-sample", "doc-read", "fin-sample", "fin-run"].includes(target.dataset.act);
    if (slow) state.busy = true;
    guard(async () => { await work(target.dataset.id); }).finally(() => { if (slow) state.busy = false; });
  });
  document.addEventListener("input", (event) => {
    const t = event.target;
    if (t.id === "search") { state.query = t.value; $("rows").innerHTML = findingRows(); }
    if (t.dataset.param) state.params[t.dataset.param] = t.value;
    if (t.dataset.form) state.form[t.dataset.form] = t.value;
  });
  document.addEventListener("change", (event) => {
    const t = event.target;
    if (t.id === "picker") {
      const files = Array.from(t.files);
      t.value = "";
      guard(() => addFiles(files));
    } else if (t.dataset.form) {
      state.form[t.dataset.form] = t.value;
    } else if (t.dataset.lookup) {
      state.lookup[t.dataset.lookup] = t.value;
      if (state.lookup.state) guard(async () => { state.lookup.rows = (await api("/api/tax-lookup", state.lookup)).rows; render(); });
    } else if (t.dataset.kind) {
      guard(() => reinspect(t.dataset.kind, { kind: t.value, mapping: {} }));
    } else if (t.dataset.sheet) {
      guard(() => reinspect(t.dataset.sheet, { sheet: t.value, mapping: {} }));
    } else if (t.dataset.map) {
      const file = state.pending.files.find((f) => f.file_id === t.dataset.file);
      const mapping = Object.assign({}, file.overrides, { [t.dataset.map]: t.value === "" ? "" : Number(t.value) });
      guard(() => reinspect(t.dataset.file, { mapping }));
    } else if (t.dataset.param === "date_format" && state.pending) {
      state.params.date_format = t.value;
      guard(async () => { for (const f of state.pending.files.slice()) await reinspect(f.file_id, {}); });
    } else if (t.dataset.setting) {
      settings = Object.assign({}, settings, { [t.dataset.setting]: t.value });
      try { localStorage.setItem("closetie.settings", JSON.stringify(settings)); } catch (e) { /* private window */ }
      toast("Saved.");
    } else if (t.dataset.check !== undefined) {
      const checks = Array.from(document.querySelectorAll("[data-check]")).filter((c) => c.checked).map((c) => Number(c.dataset.check));
      guard(() => review(state.selected, { checks }));
    }
  });

  let depth = 0;
  const carriesFiles = (e) => Array.from((e.dataTransfer || {}).types || []).includes("Files");
  document.addEventListener("dragenter", (e) => { if (carriesFiles(e)) { depth += 1; $("drop-veil").hidden = false; } });
  document.addEventListener("dragleave", (e) => { if (carriesFiles(e) && --depth <= 0) { depth = 0; $("drop-veil").hidden = true; } });
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => {
    e.preventDefault(); depth = 0; $("drop-veil").hidden = true;
    const files = Array.from((e.dataTransfer || {}).files || []);
    if (state.view === "advisor" && files.length === 1) return void guard(() => readDocument(files[0]));
    if (["queue", "statements"].includes(state.view)) return void toast("Choose the file in its box on this screen.", true);
    guard(() => addFiles(files));
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("modal").hidden) ACTIONS.close();
    else if (e.key === "Escape" && state.drill) ACTIONS["drill-close"]();
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches("tr[data-act]")) { e.preventDefault(); e.target.click(); }
  });

  if (VIEWS[location.hash.slice(1)]) state.view = location.hash.slice(1);
  render();
  if (OFFLINE && "serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => toast("Offline use is not available in this window.", true));
  if (OFFLINE) engine();
})();
