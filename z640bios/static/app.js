"use strict";
(() => {
const $ = (id) => document.getElementById(id);
const PRESETS = "Presets", IMPORT = "Import and export", HISTORY = "History and snapshots";

let view = null;              // last /api/state
let staged = new Map();       // setting name -> new value (string)
let section = null;
let query = "";
const filters = {changed: false, risky: false};
const revealed = new Set();
const helpOpen = new Set();   // settings whose explanation is showing
let importResult = null, historyData = null, snapshotDiff = null, presetData = null;
let embedded = false;         // the parent site signed the person in
let hostHeaders = {};         // extra headers the parent site asked for
let firstLoad = true;
let lastPosted = null;
const STORE = "z640bios.staged";
const inFrame = window.parent !== window;

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(path, body) {
  const opt = body === undefined ? {headers: Object.assign({}, hostHeaders)} : {
    method: "POST",
    headers: Object.assign({}, hostHeaders, {"Content-Type": "application/json", "X-Z640-Bios": "1"}),
    body: JSON.stringify(body),
  };
  const res = await fetch(path, Object.assign({credentials: "same-origin"}, opt));
  let data = {};
  try { data = await res.json(); } catch (e) { /* not JSON */ }
  if (res.status === 401 && path !== "api/login") {
    if (!embedded && path !== "api/session") { showLogin(); throw new Error("Signed out"); }
    throw new Error("The parent site did not say who you are. Sign in there, then try again.");
  }
  if (!res.ok) { const err = new Error(data.error || ("HTTP " + res.status)); err.data = data; err.status = res.status; throw err; }
  return data;
}

// A normal message is announced politely, an error at once (two live regions).
function toast(msg, bad) {
  const t = $(bad ? "toast-bad" : "toast");
  $(bad ? "toast" : "toast-bad").textContent = "";
  t.textContent = (bad ? "✕ " : "") + msg;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { t.textContent = ""; }, bad ? 9000 : 5000);
}

// ---- talking to the parent site ------------------------------------------------

function tell(msg) {
  if (inFrame) window.parent.postMessage(Object.assign({source: "z640bios"}, msg), location.origin);
}

window.addEventListener("message", (ev) => {
  if (ev.origin !== location.origin || !inFrame || ev.source !== window.parent) return;
  const m = ev.data;
  if (!m || m.source !== "z640bios-host" || m.type !== "config") return;
  if (m.headers && typeof m.headers === "object") {
    hostHeaders = {};
    for (const [k, v] of Object.entries(m.headers)) if (typeof v === "string") hostHeaders[k] = v;
  }
  if (m.theme === "light" || m.theme === "dark") document.documentElement.dataset.theme = m.theme;
  if (configWaiter) configWaiter();
});
let configWaiter = null;

function when(t) { return t ? new Date(t * 1000).toLocaleString() : ""; }
const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
const byName = (name) => view.settings.find((s) => s.name === name);
const labelOf = (name) => (byName(name) || {label: name}).label;

// ---- which screen is showing ----------------------------------------------

function show(which) {
  for (const id of ["loading", "fail", "login", "app"]) $(id).hidden = id !== which;
}

function showLogin() { show("login"); $("login-token").focus(); }

function showFail(e) {
  $("fail-msg").textContent = e.message;
  $("fail-hint").textContent = embedded || inFrame
    ? "If the parent site has signed you out, sign in there first."
    : "Check that the server is still running, then try again.";
  show("fail");
  $("retry").focus();
}

$("retry").addEventListener("click", start);

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("api/login", {token: $("login-token").value.trim()});
    $("login-token").value = "";
  } catch (e) { $("login-error").textContent = e.message; return; }
  show("loading");
  try { await load(); } catch (e) { showFail(e); }
});

$("logout").addEventListener("click", async () => { try { await api("api/logout", {}); } catch (e) {} showLogin(); });

// ---- staged changes survive a reload ----------------------------------------------
// Names and values only. The BIOS Setup Password is never kept, and neither is
// the value of a setting the page masks.

function persist() {
  try {
    const keep = [...staged].filter(([n]) => !(byName(n) || {sensitive: true}).sensitive);
    if (keep.length) sessionStorage.setItem(STORE, JSON.stringify(Object.fromEntries(keep)));
    else sessionStorage.removeItem(STORE);
  } catch (e) { /* storage is off: staging still works, it just will not survive a reload */ }
}

function restore() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(STORE) || "{}");
    for (const [name, value] of Object.entries(saved)) {
      const s = byName(name);
      if (s && !s.readonly && !s.sensitive && typeof value === "string" && value !== s.value && !staged.has(name)) staged.set(name, value);
    }
  } catch (e) { /* unreadable: start clean */ }
}

// ---- loading and layout ----------------------------------------------------

async function load(fresh) {
  $("refresh").disabled = true;
  try {
    view = await api("api/state" + (fresh ? "?fresh=1" : ""));
  } finally { $("refresh").disabled = false; }
  embedded = view.embedded;
  let restored = 0;
  if (firstLoad) { firstLoad = false; restore(); restored = staged.size; }
  for (const [name, value] of [...staged]) {
    const s = byName(name);
    if (!s || s.value === value) staged.delete(name);
  }
  presetData = null;
  if (!section) section = view.categories[0];
  show("app");
  render();
  if (restored && staged.size) toast(plural(staged.size, "staged change") + " restored. Nothing has been written.");
}

async function start() {
  show("loading");
  try {
    if (inFrame) await new Promise((done) => { configWaiter = done; setTimeout(done, 400); });
    const s = await api("api/session");
    embedded = s.embedded;
    if (!s.authenticated) return showLogin();
    await load();
  } catch (e) { if (e.message !== "Signed out") showFail(e); }
}

$("refresh").addEventListener("click", () => load(true).then(() => toast("Settings read again")).catch((e) => toast(e.message, true)));
$("search").addEventListener("input", (ev) => { query = ev.target.value.trim().toLowerCase(); renderMain(); renderNav(); });
$("search").addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || !ev.target.value) return;
  ev.preventDefault(); ev.target.value = ""; query = ""; renderMain(); renderNav();
});
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "/" || ev.ctrlKey || ev.metaKey || ev.altKey || $("app").hidden || $("dlg").open) return;
  const t = ev.target;
  if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
  ev.preventDefault(); $("search").focus(); $("search").select();
});

function render() { renderHeader(); renderNav(); renderMain(); renderStage(); }

function badge(text, kind, title) { return h("span", {class: "badge " + (kind || ""), title}, text); }

function renderHeader() {
  const m = view.machine;
  $("m-product").textContent = m.product || "HP machine";
  $("m-detail").textContent = ["BIOS " + (m.bios || "?"), view.hostname].join("  ·  ");
  document.title = "BIOS setup · " + view.hostname;
  $("logout").hidden = embedded;
  const who = $("who");
  who.hidden = !(embedded && view.actor);
  who.textContent = embedded && view.actor ? "Signed in through the parent site as " + view.actor : "";
  const banner = $("banner");
  banner.hidden = view.can_write;
  banner.replaceChildren(...(view.can_write ? [] : [
    "⚠ Read-only. This server is not running as root, so nothing can be changed. Start it with write access: ",
    h("code", {}, "sudo python3 -m z640bios serve")]));
  const b = $("badges"); b.replaceChildren();
  const headless = byName("Headless Boot");
  if (headless) {
    const on = headless.value === "Enable";
    b.append(badge((on ? "✓ " : (view.has_vga ? "" : "⚠ ")) + "Headless Boot: " + headless.value, on ? "good" : (view.has_vga ? "" : "warn"),
      on ? "The machine can start with no graphics card" : "Without a graphics card the machine may not start"));
  }
  if (!view.has_vga) b.append(badge("⚠ No VGA adapter", "", "No device that can show the BIOS screen is fitted"));
  if (!view.can_write) b.append(badge("⚠ Read-only", "warn"));
  const owed = view.changed_since_boot || [];
  if (owed.length || view.pending_reboot) {
    b.append(h("button", {class: "badge warn", type: "button", "aria-haspopup": "dialog", onclick: showPending},
      "⚠ " + (owed.length ? plural(owed.length, "change") + " waiting for a reboot" : "Reboot pending") + " — see which"));
    if (view.allow_reboot) b.append(h("button", {class: "small", type: "button", onclick: askReboot}, "Reboot…"));
  }
}

function showPending() {
  const pending = view.pending || [];
  openDialog(h("h2", {}, "Waiting for a reboot"),
    pending.length
      ? [h("p", {}, "These values were written since the machine started. They take effect at the next boot."),
         tableWrap(h("table", {}, h("thead", {}, h("tr", {}, ["Setting", "From → to", "When", "By"].map((t) => h("th", {}, t)))),
             h("tbody", {}, pending.map((e) => h("tr", {}, h("td", {}, labelOf(e.name)),
               h("td", {}, h("code", {}, e.old ?? ""), " → ", h("code", {}, e.new ?? "")),
               h("td", {}, when(e.time)), h("td", {class: "dim"}, (e.source || "").replace(/^web /, "")))))), "Changes waiting for a reboot", true)]
      : h("p", {}, "The firmware says a reboot is pending, but this tool did not write anything since the machine started."),
    h("div", {class: "actions"},
      view.allow_reboot ? h("button", {type: "button", onclick: askReboot}, "Reboot…") : null,
      h("button", {type: "button", class: "primary", "data-focus": true, onclick: closeDialog}, "Close")));
}

function filtersOn() { return filters.changed || filters.risky; }

function matches(s) {
  if (filters.changed && !staged.has(s.name)) return false;
  if (filters.risky && !s.risky) return false;
  if (!query) return true;
  return (s.label + " " + s.value + " " + (s.possible_values || []).join(" ") + " " + (s.help || "")).toLowerCase().includes(query);
}

function goSection(name) {
  section = name; query = ""; $("search").value = "";
  filters.changed = filters.risky = false;
  render(); window.scrollTo(0, 0); $("main").scrollTop = 0;
}

function renderNav() {
  const nav = $("nav"); nav.replaceChildren();
  const list = h("div", {class: "navlist"});
  const sel = h("select", {id: "navsel", class: "navsel", onchange: (ev) => goSection(ev.target.value)});
  const current = (name) => section === name && !query && !filtersOn();
  const entry = (name, count, changed) => {
    list.append(h("button", {type: "button",
      class: "navitem" + (current(name) ? " current" : ""),
      "aria-current": current(name) ? "page" : null,
      onclick: () => goSection(name),
    }, h("span", {}, name), changed ? h("span", {class: "staged-pill"}, changed + " staged") : null,
       count !== null ? h("span", {class: "count"}, count) : null));
    const o = h("option", {value: name}, name + (count !== null ? " (" + count + ")" : "") + (changed ? " · " + changed + " staged" : ""));
    o.selected = section === name; sel.append(o);
  };
  for (const cat of view.categories) {
    const rows = view.settings.filter((s) => s.category === cat);
    entry(cat, rows.length, rows.filter((s) => staged.has(s.name)).length);
  }
  list.append(h("hr"));
  for (const name of [PRESETS, IMPORT, HISTORY]) entry(name, null, 0);
  nav.append(h("label", {class: "navsel-label", for: "navsel"}, "Section"), sel, list);
}

function renderMain() {
  const main = $("main"); main.replaceChildren();
  if (query || filtersOn()) {
    const rows = view.settings.filter(matches);
    const what = [];
    if (filters.changed) what.push("staged");
    if (filters.risky) what.push("with a warning");
    main.append(h("h2", {"aria-live": "polite"}, plural(rows.length, "setting") +
      (query ? " matching “" + query + "”" : "") + (what.length ? (query ? ", " : " ") + what.join(" and ") : "")));
    main.append(filterRow(), settingList(rows, true));
  } else if (section === PRESETS) renderPresets(main);
  else if (section === IMPORT) renderImport(main);
  else if (section === HISTORY) renderHistory(main);
  else {
    main.append(h("h2", {}, section), filterRow());
    main.append(settingList(view.settings.filter((s) => s.category === section)));
  }
}

function filterRow() {
  const toggle = (key, text, n) => h("button", {type: "button", class: "toggle", "data-filter": key,
    "aria-pressed": filters[key] ? "true" : "false",
    onclick: () => {
      filters[key] = !filters[key]; renderMain(); renderNav();
      const again = document.querySelector('[data-filter="' + key + '"]'); if (again) again.focus();
    }}, (filters[key] ? "✓ " : "") + text + " (" + n + ")");
  return h("div", {class: "filters", role: "group", "aria-label": "Show only"},
    h("span", {class: "lbl"}, "Show only:"),
    toggle("changed", "Changed", staged.size),
    toggle("risky", "⚠ Has a warning", view.settings.filter((s) => s.risky).length));
}

function settingList(rows, showCategory) {
  if (!rows.length) return h("p", {class: "dim"}, filters.changed && !query ? "No changes are staged." : "Nothing here.");
  return h("div", {class: "settings"}, rows.map((s) => settingRow(s, showCategory)));
}

// ---- one setting -----------------------------------------------------------

function stage(s, value) {
  if (value === s.value) staged.delete(s.name); else staged.set(s.name, value);
  renderStage(); renderNav();
  const row = document.querySelector('[data-name="' + CSS.escape(s.name) + '"]');
  if (row) row.replaceWith(settingRow(s, row.dataset.cat === "1"));
}

function settingRow(s, showCategory) {
  const changed = staged.has(s.name);
  const value = changed ? staged.get(s.name) : s.value;
  const id = "f-" + s.name.replace(/[^A-Za-z0-9]+/g, "-");
  const row = h("div", {class: "row" + (changed ? " changed" : "") + (s.readonly ? " ro" : ""),
                        "data-name": s.name, "data-cat": showCategory ? "1" : "0"});
  const open = helpOpen.has(s.name);
  const toggleHelp = (cls) => () => {
    if (helpOpen.has(s.name)) helpOpen.delete(s.name); else helpOpen.add(s.name);
    row.replaceWith(settingRow(s, showCategory));
    const again = document.querySelector('[data-name="' + CSS.escape(s.name) + '"] .' + cls);
    if (again) again.focus();
  };
  const info = s.help ? h("button", {class: "info", type: "button", "aria-expanded": open ? "true" : "false",
    "aria-controls": id + "-help", "aria-label": "What " + s.label + " means", title: "What this setting means",
    onclick: toggleHelp("info")}, "i") : null;
  const critical = s.risk_level === "critical";
  const mark = s.risky ? h("button", {class: "riskmark", type: "button", "aria-expanded": open ? "true" : "false",
    "aria-controls": id + "-help", title: critical ? "Some values of this setting can lock you out. Press for details." : "Some values of this setting need care. Press for details.",
    onclick: toggleHelp("riskmark")}, critical ? "⚠ Can lock you out" : "⚠ Take care") : null;
  row.append(h("div", {class: "what"},
    h("div", {class: "name"}, h("label", {for: id}, s.label), info, mark),
    showCategory ? h("div", {class: "dim small"}, s.category) : null,
    s.note ? h("div", {class: "note"}, s.note) : null,
    open ? h("div", {class: "help", id: id + "-help"}, s.help ? h("p", {}, s.help) : null,
      s.risky ? h("p", {}, critical
        ? "⚠ Some values of this setting can stop a headless machine starting or cut your way in. The review step shows the exact warning and asks for the machine's name before anything is written."
        : "⚠ Some values of this setting have side effects worth reading first. The review step shows the exact warning and asks you to confirm before anything is written.") : null) : null,
    changed ? h("div", {class: "was"}, "Staged change. Now: ", h("code", {}, display(s, s.value)), " ",
      h("button", {class: "link", onclick: () => stage(s, s.value)}, "Undo")) : null));
  row.append(h("div", {class: "control"}, control(s, value, id)));
  return row;
}

function display(s, v) {
  if (s.sensitive && !revealed.has(s.name) && v) return "••••••••";
  if (s.type === "ordered-list") return v.split(";").join(" → ");
  return v === "" ? "(empty)" : v;
}

function control(s, value, id) {
  const locked = s.readonly || !view.can_write;
  if (s.sensitive && !revealed.has(s.name)) {
    return h("div", {class: "masked"}, h("span", {id}, value ? "••••••••" : "(empty)"),
      h("button", {class: "link", onclick: () => { revealed.add(s.name); stage(s, value); }}, "Show"));
  }
  if (s.type === "ordered-list") return orderControl(s, value, id, locked);
  if (locked) return h("span", {id, class: "value"}, value === "" ? "(empty)" : value);
  if (s.type === "enumeration") {
    const opts = s.possible_values.includes(value) ? s.possible_values : [value, ...s.possible_values];
    return h("select", {id, onchange: (ev) => stage(s, ev.target.value)},
      opts.map((o) => { const el = h("option", {value: o}, o + (o === s.value ? "  (current)" : "")); el.selected = o === value; return el; }));
  }
  if (s.type === "integer") {
    const capped = s.lower_bound !== null && s.upper_bound !== null && s.upper_bound >= s.lower_bound;
    const hint = capped ? s.lower_bound + " to " + s.upper_bound : "";
    return h("div", {}, h("input", {id, type: "number", value, min: s.lower_bound, max: capped ? s.upper_bound : null,
      step: 1, onchange: (ev) => stage(s, ev.target.value.trim())}),
      hint ? h("span", {class: "dim small"}, " " + hint) : null);
  }
  return h("input", {id, type: "text", value, maxlength: s.max_length || null, spellcheck: "false",
    onchange: (ev) => stage(s, ev.target.value)});
}

function orderControl(s, value, id, locked) {
  const items = value ? value.split(";") : [];
  if (locked) return h("ol", {id, class: "order"}, items.map((i) => h("li", {}, i)));
  const set = (next) => stage(s, next.join(";"));
  const spare = (s.elements || []).filter((e) => !items.includes(e));
  const list = h("ol", {id, class: "order"}, items.map((item, i) => h("li", {},
    h("span", {class: "grow"}, item),
    h("button", {class: "small", disabled: i === 0, "aria-label": "Move " + item + " up",
      onclick: () => { const n = items.slice(); [n[i - 1], n[i]] = [n[i], n[i - 1]]; set(n); }}, "↑"),
    h("button", {class: "small", disabled: i === items.length - 1, "aria-label": "Move " + item + " down",
      onclick: () => { const n = items.slice(); [n[i + 1], n[i]] = [n[i], n[i + 1]]; set(n); }}, "↓"),
    h("button", {class: "small", disabled: items.length === 1, "aria-label": "Remove " + item,
      onclick: () => set(items.filter((_, j) => j !== i))}, "×"))));
  const add = spare.length ? h("select", {"aria-label": "Add an entry to " + s.label,
    onchange: (ev) => { if (ev.target.value) set(items.concat(ev.target.value)); }},
    h("option", {value: ""}, "Add an entry…"), spare.map((e) => h("option", {value: e}, e))) : null;
  return h("div", {}, list, add);
}

// ---- staged changes ----------------------------------------------------------

function renderStage() {
  $("stagebar").hidden = staged.size === 0;
  $("stage-count").textContent = plural(staged.size, "change") + " staged. Nothing is written until you apply.";
  persist();
  if (lastPosted !== staged.size) { lastPosted = staged.size; tell({type: "staged", count: staged.size}); }
}

$("discard").addEventListener("click", () => { staged.clear(); render(); });
$("save-preset").addEventListener("click", askSavePreset);
$("review").addEventListener("click", () => review());

let opener = null;
$("dlg").addEventListener("close", () => {
  const back = opener; opener = null;
  if (back && document.contains(back) && back.getClientRects().length) back.focus(); else $("main").focus();
});

// The first heading names the dialog. Focus goes to the control the person
// most likely wants (marked data-focus, else the primary button, else the first
// button), and back to what opened it when the dialog closes.
function openDialog(...content) {
  const body = $("dlg-body");
  body.replaceChildren(...content.flat().filter(Boolean));
  $("dlg").scrollTop = 0;
  const title = body.querySelector("h2");
  if (title) title.id = "dlg-title";
  if (!$("dlg").open) { opener = document.activeElement; $("dlg").showModal(); }
  const target = body.querySelector("[data-focus]") || body.querySelector(".actions .primary:not(:disabled)")
    || body.querySelector(".actions button");
  if (target) target.focus();
}
const closeDialog = () => $("dlg").close();

function tableWrap(table, label, wide) {
  return h("div", {class: "tablewrap" + (wide ? " wide" : ""), tabindex: "0", role: "region", "aria-label": label}, table);
}

// critical: names whose warning is of the critical level, when the server said.
function changeTable(rows, critical) {
  const level = (n) => !critical ? "" : (critical.includes(n) ? "Critical: " : "Caution: ");
  return tableWrap(h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Setting"), h("th", {}, "Now"), h("th", {}, "New"))),
    h("tbody", {}, rows.map((r) => {
      const s = byName(r.name) || {label: r.name, type: "string"};
      return h("tr", {class: r.error ? "problem" : (r.risk ? "risk" : "")},
        h("td", {}, s.label, r.risk ? h("div", {class: "warn small"}, "⚠ " + level(r.name) + r.risk) : null,
          r.error ? h("div", {class: "bad small"}, "✕ " + r.error) : null),
        h("td", {class: "val"}, h("code", {}, display(s, r.current))), h("td", {class: "val"}, h("code", {}, display(s, r.new))));
    }))), "Changes");
}

// notice: said first when the warnings changed since the person last looked.
async function review(notice) {
  let chk;
  try { chk = await api("api/check", {changes: Object.fromEntries(staged)}); }
  catch (e) { return toast(e.message, true); }
  const critical = chk.critical || [];
  const rows = [...staged].map(([name, value]) => ({name, current: byName(name).value, new: value,
    risk: chk.risks[name], error: chk.problems[name]}));
  rows.sort((a, b) => Number(!!b.risk) - Number(!!a.risk));
  const shown = Object.keys(chk.risks);
  const risky = shown.length, broken = Object.keys(chk.problems).length;
  const confirm = h("input", {type: "checkbox", id: "confirm-risky"});
  const host = h("input", {type: "text", id: "confirm-host", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
    placeholder: view.hostname, "aria-describedby": "confirm-host-why"});
  const pw = h("input", {type: "password", id: "setup-pw", autocomplete: "off", placeholder: "BIOS Setup Password"});
  const pwSet = view.auth.setup_password_set;
  const go = h("button", {class: "primary", type: "button", disabled: true}, "Write " + plural(rows.length, "change"));
  const ready = () => broken === 0 && (!risky || confirm.checked) && (!critical.length || host.value.trim() === view.hostname);
  const update = () => { go.disabled = !ready(); };
  confirm.addEventListener("change", update);
  host.addEventListener("input", update);
  update();
  go.addEventListener("click", async () => {
    go.disabled = true; go.textContent = "Writing…";
    try {
      const out = await api("api/apply", {changes: Object.fromEntries(staged),
        setup_password: pw.value || undefined, confirm_risky: shown});
      showResults(out);
    } catch (e) {
      const d = e.data || {};
      // The machine or the batch changed since the check: show the new warnings.
      if (e.status === 409 && d.risks && Object.keys(d.risks).some((n) => !shown.includes(n))) {
        return review("The warnings changed since you last looked. Nothing was written. Read them again.");
      }
      openDialog(h("h2", {}, "✕ Nothing was written"), h("p", {class: "bad"}, e.message),
        h("ul", {}, Object.entries(Object.assign({}, d.problems, d.risks)).map(([n, why]) => h("li", {}, h("b", {}, labelOf(n)), ": " + why))),
        h("div", {class: "actions"}, h("button", {type: "button", onclick: closeDialog}, "Close")));
    }
  });
  openDialog(
    h("h2", {}, "Review changes"),
    notice ? h("p", {class: "warn", role: "alert"}, "⚠ " + notice) : null,
    changeTable(rows, critical),
    broken ? h("p", {class: "bad"}, "✕ Fix the values marked above before applying.") : null,
    risky ? h("label", {class: "confirm"}, confirm,
      " I have read the warnings above. This machine may need a graphics card and a screen to recover if one of them goes wrong.") : null,
    critical.length ? h("div", {class: "confirm"},
      h("p", {id: "confirm-host-why"}, "⚠ At least one change can stop the machine starting or cut your way in. To show you mean it, type the machine's name (",
        h("code", {}, view.hostname), ") to enable writing."),
      h("label", {for: "confirm-host", class: "small dim"}, "Machine name"), h("br"), host) : null,
    pwSet ? h("p", {}, h("label", {for: "setup-pw"}, "A BIOS Setup Password is set. Enter it to authorize the change: "), pw)
          : h("details", {}, h("summary", {}, "This BIOS has a Setup Password"),
              h("p", {class: "dim small"}, "The driver reports that none is set. If that is wrong, enter it here."), pw),
    h("p", {class: "dim small"}, "A snapshot of every setting is saved first. Changes take effect at the next boot."),
    h("div", {class: "actions"}, h("button", {type: "button", "data-focus": true, onclick: closeDialog}, "Cancel"), go));
  const first = risky ? (critical.length ? host : confirm) : null;
  if (first) first.focus();
}

function showResults(out) {
  const failed = out.results.filter((r) => !r.ok);
  const written = out.results.filter((r) => r.ok);
  for (const r of written) staged.delete(r.name);
  const reload = load(true).catch((e) => toast(e.message, true));
  const back = async () => {
    try {
      const diff = await api("api/snapshot?id=" + encodeURIComponent(out.snapshot));
      await reload;
      const names = new Set(written.map((r) => r.name));
      for (const r of out.results) staged.delete(r.name);   // the failed forward changes are dropped too
      closeDialog();
      stageMany(diff.changes.filter((c) => names.has(c.name)), "to go back");
    } catch (e) { toast(e.message, true); }
  };
  openDialog(
    h("h2", {}, failed.length ? "⚠ " + failed.length + " of " + out.results.length + " changes failed" : "✓ Changes written"),
    h("ul", {class: "results"}, out.results.map((r) => h("li", {class: r.ok ? "good" : "bad"},
      r.ok ? "✓ Written: " : "✕ Failed: ",
      h("b", {}, labelOf(r.name)), r.ok ? [" is now ", h("code", {}, display(byName(r.name) || {}, r.readback))] : [": " + r.error],
      r.ok && !r.verified ? h("div", {class: "warn small"}, "⚠ The firmware accepted the write but reads back a different value than requested.") : null,
      r.used_placeholder_credential ? h("div", {class: "dim small"}, "The firmware refused the bare write, then accepted it with a placeholder credential.") : null,
      r.kernel ? h("div", {class: "dim small"}, "Kernel log: " + r.kernel) : null))),
    failed.length && written.length && out.snapshot ? h("p", {}, "Some changes were written and some were not, so the machine is part way between the old settings and the new ones. ",
      "“Stage the way back” puts the written ones back to their old values and drops the failed ones. You review it before anything is written.") : null,
    out.snapshot ? h("p", {class: "dim small"}, "Snapshot " + out.snapshot + " holds the values from before.") : null,
    written.length ? h("p", {}, "The new values take effect at the next boot.") : null,
    h("div", {class: "actions"},
      failed.length && written.length && out.snapshot ? h("button", {type: "button", onclick: back}, "Stage the way back") : null,
      view.allow_reboot && written.length ? h("button", {type: "button", onclick: askReboot}, "Reboot…") : null,
      h("button", {type: "button", class: "primary", onclick: closeDialog}, "Done")));
  historyData = null;
}

function askReboot() {
  const box = h("input", {type: "text", placeholder: "reboot", "aria-label": "Type reboot to confirm", "data-focus": true});
  const go = h("button", {class: "danger", type: "button", disabled: true}, "Reboot now");
  box.addEventListener("input", () => { go.disabled = box.value.trim() !== "reboot"; });
  go.addEventListener("click", async () => {
    try { await api("api/reboot", {confirm: "reboot"}); openDialog(h("h2", {}, "Rebooting"),
      h("p", {}, view.hostname + " is going down. Reload this page in a few minutes."),
      h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Close"))); }
    catch (e) { toast(e.message, true); }
  });
  openDialog(h("h2", {}, "Reboot " + view.hostname + "?"),
    h("p", {}, "Everything running on the machine stops. If a setting you changed prevents start-up, the machine will not come back by itself."),
    h("p", {}, "Type ", h("code", {}, "reboot"), " to confirm: ", box),
    h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Cancel"), go));
}

function stageMany(changes, how) {
  let n = 0;
  for (const c of changes) {
    const s = byName(c.name);
    if (!s || s.readonly || c.error) continue;
    if (c.new === s.value) staged.delete(c.name); else { staged.set(c.name, c.new); n++; }
  }
  render();
  toast(plural(n, "change") + " staged" + (how ? " " + how : "") + ". Review them before applying.");
}

// ---- presets ---------------------------------------------------------------------

async function renderPresets(main) {
  main.append(h("h2", {}, PRESETS),
    h("p", {}, "A preset is a named group of settings applied together. Choosing one stages its differences from this machine; nothing is written until you review and apply."),
    h("p", {class: "dim small"}, "To make your own, change the settings you want, then choose “Save as preset…” in the bar at the bottom."));
  if (!presetData) {
    main.append(h("p", {class: "dim"}, "Loading…"));
    try { presetData = await api("api/presets"); } catch (e) { return toast(e.message, true); }
    if (section === PRESETS && !query) renderMain();
    return;
  }
  for (const p of presetData.presets) main.append(presetCard(p));
}

function presetCard(p) {
  const plan = p.plan, ok = plan.changes.filter((c) => !c.error), total = Object.keys(p.values).length;
  const differs = new Map(plan.changes.map((c) => [c.name, c]));
  const status = plan.changes.length
    ? h("span", {class: "badge warn"}, "⚠ " + plan.changes.length + " of " + total + " differ")
    : h("span", {class: plan.unknown.length === total ? "badge" : "badge good"}, plan.unknown.length === total ? "✕ Not for this machine" : "✓ This machine matches");
  const rows = Object.entries(p.values).map(([name, value]) => {
    const s = byName(name), c = differs.get(name);
    return h("tr", {class: c && c.error ? "problem" : ""},
      h("td", {}, s ? s.label : name.replace(/!/g, "/"),
        c && c.risk ? h("div", {class: "warn small"}, "⚠ " + c.risk) : null,
        c && c.error ? h("div", {class: "bad small"}, "✕ " + c.error) : null),
      h("td", {}, h("code", {}, s ? display(s, value) : value)),
      h("td", {class: "dim"}, !s ? "not on this machine" : c ? ["now ", h("code", {}, display(s, c.current))] : "already set"));
  });
  return h("section", {class: "preset", "data-preset": p.id},
    h("div", {class: "preset-head"}, h("h3", {}, p.name), h("span", {class: "badge"}, p.builtin ? "Built-in" : "Yours"), status),
    p.description ? h("p", {}, p.description) : null,
    h("details", {}, h("summary", {}, plural(total, "setting")),
      tableWrap(h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Setting"), h("th", {}, "Preset value"), h("th", {}, "This machine"))), h("tbody", {}, rows)), p.name + " settings")),
    h("p", {class: "buttons"},
      ok.length && view.can_write ? h("button", {class: "primary", onclick: () => stageMany(ok)},
        "Stage " + ok.length + " change" + (ok.length === 1 ? "" : "s")) : null,
      h("button", {title: "A file HP's own tools can import", onclick: () => { location.href = "api/preset-export?id=" + encodeURIComponent(p.id); }}, "Download as HPSETUP"),
      p.builtin ? null : h("button", {onclick: () => askDeletePreset(p)}, "Delete")));
}

function askDeletePreset(p) {
  openDialog(h("h2", {}, "Delete the preset “" + p.name + "”?"),
    h("p", {}, "Only the preset is removed. No BIOS setting changes."),
    h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Cancel"),
      h("button", {class: "danger", onclick: async () => {
        try { await api("api/presets/delete", {id: p.id}); presetData = null; closeDialog(); renderMain(); toast("Preset deleted"); }
        catch (e) { toast(e.message, true); }
      }}, "Delete preset")));
}

function askSavePreset() {
  const values = Object.fromEntries(staged);
  const name = h("input", {type: "text", id: "preset-name", maxlength: 60, required: true});
  const desc = h("input", {type: "text", id: "preset-desc", maxlength: 400});
  const replace = h("input", {type: "checkbox", id: "preset-replace"});
  const err = h("p", {class: "bad", role: "alert"});
  const save = async () => {
    err.textContent = "";
    try {
      await api("api/presets", {name: name.value, description: desc.value, values, replace: replace.checked});
      presetData = null; closeDialog(); toast("Preset saved. The changes are still staged.");
      if (section === PRESETS) renderMain();
    } catch (e) { err.textContent = e.message; }
  };
  openDialog(h("h2", {}, "Save as preset"),
    h("p", {}, "Keeps the " + staged.size + " staged value" + (staged.size === 1 ? "" : "s") + " under a name, to apply again later or after a BIOS reset. Saving writes nothing to the BIOS."),
    h("ul", {class: "small"}, [...staged].map(([n, v]) => { const s = byName(n); return h("li", {}, s.label + ": ", h("code", {}, display(s, v))); })),
    h("p", {}, h("label", {for: "preset-name"}, "Name"), h("br"), name),
    h("p", {}, h("label", {for: "preset-desc"}, "What it is for (optional)"), h("br"), desc),
    h("p", {}, h("label", {}, replace, " Replace a preset of the same name")),
    err,
    h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Cancel"), h("button", {class: "primary", onclick: save}, "Save preset")));
  name.focus();
}

// ---- import and export ---------------------------------------------------------

function decodeFile(buf) {
  const b = new Uint8Array(buf);
  if (b[0] === 0xFF && b[1] === 0xFE) return new TextDecoder("utf-16le").decode(b.subarray(2));
  if (b[0] === 0xFE && b[1] === 0xFF) return new TextDecoder("utf-16be").decode(b.subarray(2));
  if (b.length > 1 && b[1] === 0) return new TextDecoder("utf-16le").decode(b);
  return new TextDecoder("utf-8").decode(b);
}

function renderImport(main) {
  const redact = h("input", {type: "checkbox", id: "x-redact", checked: true});
  const ro = h("input", {type: "checkbox", id: "x-ro"});
  const link = (fmt, text) => h("button", {onclick: () => {
    location.href = "api/export?format=" + fmt + "&redact=" + (redact.checked ? 1 : 0) + "&readonly=" + (ro.checked ? 1 : 0);
  }}, text);
  const area = h("textarea", {rows: 10, spellcheck: "false", "aria-label": "HPSETUP text",
    placeholder: "Headless Boot\n\tDisable\n\t*Enable"});
  const pick = h("input", {type: "file", "aria-label": "Choose an HPSETUP.TXT file", onchange: async (ev) => {
    const f = ev.target.files[0]; if (f) area.value = decodeFile(await f.arrayBuffer());
  }});
  main.append(
    h("h2", {}, "Export"),
    h("p", {}, "Saves the settings as an ", h("code", {}, "HPSETUP.TXT"), " file, the format HP's own tools read (hp-repsetup, BiosConfigUtility, the F10 menu's Replicated Setup)."),
    h("p", {}, h("label", {}, redact, " Leave out serial number, UUID, MAC address and license marker"), h("br"),
      h("label", {}, ro, " Include read-only information fields")),
    h("p", {class: "buttons"}, link("utf16", "Download (UTF-16, for HP tools)"), link("ascii", "Download (plain text)")),
    h("h2", {}, "Import"),
    h("p", {}, "Choose or paste an HPSETUP file. It is compared with this machine and the differences are staged for review. Nothing is written at this step. A file can be trimmed to just the settings you care about."),
    h("p", {}, pick), area,
    h("p", {class: "buttons"}, h("button", {class: "primary", onclick: async () => {
      if (!area.value.trim()) return toast("Paste or choose a file first", true);
      try { importResult = await api("api/import", {text: area.value}); renderMain(); }
      catch (e) { toast(e.message, true); }
    }}, "Compare with this machine")));
  if (importResult) {
    const r = importResult, ok = r.changes.filter((c) => !c.error);
    main.append(h("h2", {}, "Comparison"),
      h("p", {}, r.changes.length + " differ, " + r.unchanged + " already match, " + r.unknown.length +
        " are not settings of this machine, " + r.readonly_differs.length + " differ but are read-only."),
      r.changes.length ? changeTable(r.changes) : null,
      r.unknown.length ? h("details", {}, h("summary", {}, "Not on this machine (" + r.unknown.length + ")"), h("p", {class: "small"}, r.unknown.join(", "))) : null,
      r.readonly_differs.length ? h("details", {}, h("summary", {}, "Read-only and different (" + r.readonly_differs.length + ")"), h("p", {class: "small"}, r.readonly_differs.map(labelOf).join(", "))) : null,
      ok.length && view.can_write ? h("p", {class: "buttons"}, h("button", {class: "primary", onclick: () => stageMany(ok)}, "Stage " + ok.length + " change" + (ok.length === 1 ? "" : "s"))) : null);
  }
}

// ---- history ----------------------------------------------------------------------

// Consecutive entries that share a snapshot were one batch.
function batches(entries) {
  const out = [];
  for (const e of entries) {
    const last = out[out.length - 1];
    if (last && e.snapshot && last.snapshot === e.snapshot) last.entries.push(e);
    else out.push({snapshot: e.snapshot || null, entries: [e]});
  }
  return out;
}

const byWhom = (e) => e.actor || (e.source || "").replace(/^web /, "");

async function renderHistory(main) {
  main.append(h("h2", {}, HISTORY));
  if (!historyData) {
    main.append(h("p", {class: "dim"}, "Loading…"));
    try { historyData = await api("api/history"); } catch (e) { return toast(e.message, true); }
    if (section === HISTORY && !query && !filtersOn()) renderMain();
    return;
  }
  const d = historyData;
  const compare = async (id) => {
    try { snapshotDiff = await api("api/snapshot?id=" + encodeURIComponent(id)); renderMain(); } catch (e) { toast(e.message, true); }
  };
  const diffBox = () => {
    const c = snapshotDiff.changes;
    return h("div", {class: "diff", id: "snapshot-diff", tabindex: "-1"}, h("h3", {}, "Going back to " + when(snapshotDiff.taken)),
      c.length ? changeTable(c) : h("p", {}, "✓ The machine matches this snapshot."),
      c.length && view.can_write ? h("p", {class: "buttons"}, h("button", {type: "button", class: "primary", onclick: () => stageMany(c, "to go back")}, "Stage these " + c.length + " to go back")) : null);
  };
  let diffShown = false;
  main.append(h("h3", {}, "Changes made through this tool"));
  if (!d.history.length) main.append(h("p", {class: "dim"}, "No changes yet."));
  for (const b of batches(d.history)) {
    const first = b.entries[0], bad = b.entries.filter((e) => !e.ok).length;
    const here = snapshotDiff && b.snapshot && snapshotDiff.id === b.snapshot;
    if (here) diffShown = true;
    main.append(h("section", {class: "batch"},
      h("div", {class: "batch-head"},
        h("h4", {}, when(first.time)),
        byWhom(first) ? h("span", {class: "dim"}, "by " + byWhom(first)) : null,
        h("span", {}, plural(b.entries.length, "change") + (bad ? ", " + bad + " failed" : "")),
        b.snapshot ? h("button", {type: "button", class: "small", onclick: () => compare(b.snapshot)}, "Compare with now") : null),
      tableWrap(h("table", {}, h("thead", {}, h("tr", {}, ["Setting", "From", "To", "Result"].map((t) => h("th", {}, t)))),
        h("tbody", {}, b.entries.map((e) => h("tr", {class: e.ok ? "" : "problem"},
          h("td", {}, labelOf(e.name)), h("td", {}, h("code", {}, e.old ?? "")), h("td", {}, h("code", {}, e.new ?? "")),
          h("td", {class: e.ok ? "good" : "bad"}, e.ok ? "✓ written" : "✕ " + (e.error || "failed")))))),
        "Changes in this batch", true),
      here ? diffBox() : null));
  }
  main.append(h("h3", {}, "Snapshots"), h("p", {class: "dim small"}, "A snapshot of every setting is saved before each batch of changes."));
  main.append(d.snapshots.length ? tableWrap(h("table", {}, h("tbody", {}, d.snapshots.map((s) => h("tr", {},
      h("td", {}, when(s.taken)), h("td", {}, s.reason || ""),
      h("td", {}, h("button", {type: "button", class: "small", onclick: () => compare(s.id)}, "Compare with now")))))), "Snapshots")
    : h("p", {class: "dim"}, "No snapshots yet."));
  if (snapshotDiff && !diffShown) main.append(diffBox());
  const box = document.getElementById("snapshot-diff");
  if (box && snapshotDiff && !snapshotDiff.seen) { snapshotDiff.seen = true; box.scrollIntoView({block: "nearest"}); box.focus({preventScroll: true}); }
}

// ---- start --------------------------------------------------------------------------

window.addEventListener("beforeunload", (ev) => { if (staged.size) { ev.preventDefault(); ev.returnValue = ""; } });

tell({type: "ready"});
start();
})();
