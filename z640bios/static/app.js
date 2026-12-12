"use strict";
(() => {
const $ = (id) => document.getElementById(id);
const PRESETS = "Presets", IMPORT = "Import and export", HISTORY = "History and snapshots";

let view = null;              // last /api/state
let staged = new Map();       // setting name -> new value (string)
let section = null;
let query = "";
const revealed = new Set();
const helpOpen = new Set();   // settings whose explanation is showing
let importResult = null, historyData = null, snapshotDiff = null, presetData = null;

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
  const opt = body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Z640-Bios": "1"},
    body: JSON.stringify(body),
  };
  const res = await fetch(path, Object.assign({credentials: "same-origin"}, opt));
  let data = {};
  try { data = await res.json(); } catch (e) { /* not JSON */ }
  if (res.status === 401 && path !== "api/login") { showLogin(); throw new Error("Signed out"); }
  if (!res.ok) { const err = new Error(data.error || ("HTTP " + res.status)); err.data = data; throw err; }
  return data;
}

function toast(msg, bad) {
  const t = $("toast");
  t.textContent = msg; t.className = bad ? "bad" : ""; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { t.hidden = true; }, 5000);
}

function when(t) { return t ? new Date(t * 1000).toLocaleString() : ""; }
const byName = (name) => view.settings.find((s) => s.name === name);
const labelOf = (name) => (byName(name) || {label: name}).label;

// ---- sign-in -------------------------------------------------------------

function showLogin() { $("app").hidden = true; $("login").hidden = false; $("login-token").focus(); }

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("api/login", {token: $("login-token").value.trim()});
    $("login-token").value = "";
    $("login").hidden = true;
    await load();
  } catch (e) { $("login-error").textContent = e.message; }
});

$("logout").addEventListener("click", async () => { try { await api("api/logout", {}); } catch (e) {} showLogin(); });

// ---- loading and layout ----------------------------------------------------

async function load(fresh) {
  $("refresh").disabled = true;
  try {
    view = await api("api/state" + (fresh ? "?fresh=1" : ""));
  } finally { $("refresh").disabled = false; }
  for (const [name, value] of [...staged]) {
    const s = byName(name);
    if (!s || s.value === value) staged.delete(name);
  }
  presetData = null;
  if (!section) section = view.categories[0];
  $("app").hidden = false;
  render();
}

$("refresh").addEventListener("click", () => load(true).then(() => toast("Settings read again")).catch((e) => toast(e.message, true)));
$("search").addEventListener("input", (ev) => { query = ev.target.value.trim().toLowerCase(); renderMain(); renderNav(); });

function render() { renderHeader(); renderNav(); renderMain(); renderStage(); }

function badge(text, kind, title) { return h("span", {class: "badge " + (kind || ""), title}, text); }

function renderHeader() {
  const m = view.machine;
  $("m-product").textContent = m.product || "HP machine";
  $("m-detail").textContent = ["BIOS " + (m.bios || "?"), view.hostname].join("  ·  ");
  document.title = "BIOS setup · " + view.hostname;
  const b = $("badges"); b.replaceChildren();
  const headless = byName("Headless Boot");
  if (headless) {
    const on = headless.value === "Enable";
    b.append(badge("Headless Boot: " + headless.value, on ? "good" : (view.has_vga ? "" : "warn"),
      on ? "The machine can start with no graphics card" : "Without a graphics card the machine may not start"));
  }
  if (!view.has_vga) b.append(badge("No VGA adapter", "", "No device that can show the BIOS screen is fitted"));
  if (!view.can_write) b.append(badge("Read-only", "warn", "The server is not running as root, so nothing can be changed"));
  const owed = view.changed_since_boot || [];
  if (owed.length || view.pending_reboot) {
    b.append(badge(owed.length ? owed.length + " change" + (owed.length > 1 ? "s" : "") + " waiting for a reboot" : "Reboot pending",
      "warn", owed.map(labelOf).join(", ")));
    if (view.allow_reboot) b.append(h("button", {class: "small", onclick: askReboot}, "Reboot…"));
  }
}

function matches(s) {
  if (!query) return true;
  return (s.label + " " + s.value + " " + (s.possible_values || []).join(" ") + " " + (s.help || "")).toLowerCase().includes(query);
}

function renderNav() {
  const nav = $("nav"); nav.replaceChildren();
  const item = (name, count, changed) => h("button", {
    class: "navitem" + (section === name && !query ? " current" : ""),
    "aria-current": section === name && !query ? "page" : null,
    onclick: () => { section = name; query = ""; $("search").value = ""; render(); $("main").scrollTop = 0; },
  }, h("span", {}, name), changed ? h("span", {class: "dot", title: changed + " staged"}) : null,
     count !== null ? h("span", {class: "count"}, count) : null);
  for (const cat of view.categories) {
    const rows = view.settings.filter((s) => s.category === cat);
    nav.append(item(cat, rows.length, rows.filter((s) => staged.has(s.name)).length));
  }
  nav.append(h("hr"), item(PRESETS, null), item(IMPORT, null), item(HISTORY, null));
}

function renderMain() {
  const main = $("main"); main.replaceChildren();
  if (query) {
    const rows = view.settings.filter(matches);
    main.append(h("h2", {}, rows.length + " setting" + (rows.length === 1 ? "" : "s") + " matching “" + query + "”"));
    main.append(settingList(rows, true));
  } else if (section === PRESETS) renderPresets(main);
  else if (section === IMPORT) renderImport(main);
  else if (section === HISTORY) renderHistory(main);
  else {
    main.append(h("h2", {}, section));
    main.append(settingList(view.settings.filter((s) => s.category === section)));
  }
}

function settingList(rows, showCategory) {
  if (!rows.length) return h("p", {class: "dim"}, "Nothing here.");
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
  const info = s.help ? h("button", {class: "info", type: "button", "aria-expanded": open ? "true" : "false",
    "aria-controls": id + "-help", "aria-label": "What " + s.label + " means", title: "What this setting means",
    onclick: () => {
      if (helpOpen.has(s.name)) helpOpen.delete(s.name); else helpOpen.add(s.name);
      row.replaceWith(settingRow(s, showCategory));
      const again = document.querySelector('[data-name="' + CSS.escape(s.name) + '"] .info');
      if (again) again.focus();
    }}, "i") : null;
  row.append(h("div", {class: "what"},
    h("div", {class: "name"}, h("label", {for: id}, s.label), info),
    showCategory ? h("div", {class: "dim small"}, s.category) : null,
    s.note ? h("div", {class: "note"}, s.note) : null,
    open ? h("div", {class: "help", id: id + "-help"}, s.help) : null,
    changed ? h("div", {class: "was"}, "Now: ", h("code", {}, display(s, s.value)), " ",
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
  $("stage-count").textContent = staged.size + " change" + (staged.size === 1 ? "" : "s") + " staged. Nothing is written until you apply.";
}

$("discard").addEventListener("click", () => { staged.clear(); render(); });
$("save-preset").addEventListener("click", askSavePreset);
$("review").addEventListener("click", review);

function openDialog(...content) {
  $("dlg-body").replaceChildren(...content.flat().filter(Boolean));
  if (!$("dlg").open) $("dlg").showModal();
}
const closeDialog = () => $("dlg").close();

function changeTable(rows) {
  return h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Setting"), h("th", {}, "Now"), h("th", {}, "New"))),
    h("tbody", {}, rows.map((r) => {
      const s = byName(r.name) || {label: r.name, type: "string"};
      return h("tr", {class: r.error ? "problem" : ""},
        h("td", {}, s.label, r.risk ? h("div", {class: "warn small"}, "⚠ " + r.risk) : null,
          r.error ? h("div", {class: "bad small"}, r.error) : null),
        h("td", {}, h("code", {}, display(s, r.current))), h("td", {}, h("code", {}, display(s, r.new))));
    })));
}

async function review() {
  let chk;
  try { chk = await api("api/check", {changes: Object.fromEntries(staged)}); }
  catch (e) { return toast(e.message, true); }
  const rows = [...staged].map(([name, value]) => ({name, current: byName(name).value, new: value,
    risk: chk.risks[name], error: chk.problems[name]}));
  const risky = Object.keys(chk.risks).length, broken = Object.keys(chk.problems).length;
  const confirm = h("input", {type: "checkbox", id: "confirm-risky"});
  const pw = h("input", {type: "password", id: "setup-pw", autocomplete: "off", placeholder: "BIOS Setup Password"});
  const pwSet = view.auth.setup_password_set;
  const go = h("button", {class: "primary", disabled: broken > 0 || risky > 0}, "Write " + rows.length + " change" + (rows.length === 1 ? "" : "s"));
  confirm.addEventListener("change", () => { go.disabled = broken > 0 || !confirm.checked; });
  go.addEventListener("click", async () => {
    go.disabled = true; go.textContent = "Writing…";
    try {
      const out = await api("api/apply", {changes: Object.fromEntries(staged),
        setup_password: pw.value || undefined, confirm_risky: confirm.checked ? Object.keys(chk.risks) : []});
      showResults(out);
    } catch (e) {
      const d = e.data || {};
      openDialog(h("h2", {}, "Nothing was written"), h("p", {class: "bad"}, e.message),
        h("ul", {}, Object.entries(Object.assign({}, d.problems, d.risks)).map(([n, why]) => h("li", {}, h("b", {}, labelOf(n)), ": " + why))),
        h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Close")));
    }
  });
  openDialog(
    h("h2", {}, "Review changes"),
    changeTable(rows),
    broken ? h("p", {class: "bad"}, "Fix the values marked above before applying.") : null,
    risky ? h("label", {class: "confirm"}, confirm,
      " I have read the warnings above. This machine may need a graphics card and a screen to recover if one of them goes wrong.") : null,
    pwSet ? h("p", {}, h("label", {for: "setup-pw"}, "A BIOS Setup Password is set. Enter it to authorise the change: "), pw)
          : h("details", {}, h("summary", {}, "This BIOS has a Setup Password"),
              h("p", {class: "dim small"}, "The driver reports that none is set. If that is wrong, enter it here."), pw),
    h("p", {class: "dim small"}, "A snapshot of every setting is saved first. Changes take effect at the next boot."),
    h("div", {class: "actions"}, h("button", {onclick: closeDialog}, "Cancel"), go));
}

function showResults(out) {
  const failed = out.results.filter((r) => !r.ok);
  for (const r of out.results) if (r.ok) staged.delete(r.name);
  openDialog(
    h("h2", {}, failed.length ? failed.length + " of " + out.results.length + " changes failed" : "Changes written"),
    h("ul", {class: "results"}, out.results.map((r) => h("li", {class: r.ok ? "good" : "bad"},
      h("b", {}, labelOf(r.name)), r.ok ? [" is now ", h("code", {}, display(byName(r.name) || {}, r.readback))] : [": " + r.error],
      r.ok && !r.verified ? h("div", {class: "warn small"}, "The firmware accepted the write but reads back a different value than requested.") : null,
      r.used_placeholder_credential ? h("div", {class: "dim small"}, "The firmware refused the bare write, then accepted it with a placeholder credential.") : null,
      r.kernel ? h("div", {class: "dim small"}, "Kernel log: " + r.kernel) : null))),
    out.snapshot ? h("p", {class: "dim small"}, "Snapshot " + out.snapshot + " holds the values from before.") : null,
    out.results.some((r) => r.ok) ? h("p", {}, "The new values take effect at the next boot.") : null,
    h("div", {class: "actions"},
      view.allow_reboot && out.results.some((r) => r.ok) ? h("button", {onclick: askReboot}, "Reboot…") : null,
      h("button", {class: "primary", onclick: closeDialog}, "Done")));
  historyData = null;
  load(true).catch((e) => toast(e.message, true));
}

function askReboot() {
  const box = h("input", {type: "text", placeholder: "reboot", "aria-label": "Type reboot to confirm"});
  const go = h("button", {class: "danger", disabled: true}, "Reboot now");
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

function stageMany(changes) {
  let n = 0;
  for (const c of changes) {
    const s = byName(c.name);
    if (!s || s.readonly || c.error) continue;
    if (c.new === s.value) staged.delete(c.name); else { staged.set(c.name, c.new); n++; }
  }
  render();
  toast(n + " change" + (n === 1 ? "" : "s") + " staged. Review them before applying.");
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
    ? h("span", {class: "badge warn"}, plan.changes.length + " of " + total + " differ")
    : h("span", {class: "badge good"}, plan.unknown.length === total ? "Not for this machine" : "This machine matches");
  const rows = Object.entries(p.values).map(([name, value]) => {
    const s = byName(name), c = differs.get(name);
    return h("tr", {class: c && c.error ? "problem" : ""},
      h("td", {}, s ? s.label : name.replace(/!/g, "/"),
        c && c.risk ? h("div", {class: "warn small"}, "⚠ " + c.risk) : null,
        c && c.error ? h("div", {class: "bad small"}, c.error) : null),
      h("td", {}, h("code", {}, s ? display(s, value) : value)),
      h("td", {class: "dim"}, !s ? "not on this machine" : c ? ["now ", h("code", {}, display(s, c.current))] : "already set"));
  });
  return h("section", {class: "preset", "data-preset": p.id},
    h("div", {class: "preset-head"}, h("h3", {}, p.name), h("span", {class: "badge"}, p.builtin ? "Built-in" : "Yours"), status),
    p.description ? h("p", {}, p.description) : null,
    h("details", {}, h("summary", {}, total + " setting" + (total === 1 ? "" : "s")),
      h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Setting"), h("th", {}, "Preset value"), h("th", {}, "This machine"))), h("tbody", {}, rows))),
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
    h("p", {}, h("label", {}, redact, " Leave out serial number, UUID, MAC address and licence marker"), h("br"),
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

async function renderHistory(main) {
  main.append(h("h2", {}, HISTORY));
  if (!historyData) {
    main.append(h("p", {class: "dim"}, "Loading…"));
    try { historyData = await api("api/history"); } catch (e) { return toast(e.message, true); }
    if (section === HISTORY && !query) renderMain();
    return;
  }
  const d = historyData;
  main.append(h("h3", {}, "Changes made through this tool"));
  main.append(d.history.length ? h("table", {}, h("thead", {}, h("tr", {}, ["When", "Setting", "From", "To", "Result", "By"].map((t) => h("th", {}, t)))),
    h("tbody", {}, d.history.map((e) => h("tr", {class: e.ok ? "" : "problem"},
      h("td", {}, when(e.time)), h("td", {}, labelOf(e.name)), h("td", {}, h("code", {}, e.old ?? "")), h("td", {}, h("code", {}, e.new ?? "")),
      h("td", {class: e.ok ? "good" : "bad"}, e.ok ? "written" : (e.error || "failed")), h("td", {class: "dim"}, e.source || "")))))
    : h("p", {class: "dim"}, "No changes yet."));
  main.append(h("h3", {}, "Snapshots"), h("p", {class: "dim small"}, "A snapshot of every setting is saved before each batch of changes."));
  main.append(d.snapshots.length ? h("table", {}, h("tbody", {}, d.snapshots.map((s) => h("tr", {},
      h("td", {}, when(s.taken)), h("td", {}, s.reason || ""),
      h("td", {}, h("button", {class: "small", onclick: async () => {
        try { snapshotDiff = await api("api/snapshot?id=" + encodeURIComponent(s.id)); renderMain(); } catch (e) { toast(e.message, true); }
      }}, "Compare with now"))))))
    : h("p", {class: "dim"}, "No snapshots yet."));
  if (snapshotDiff) {
    const c = snapshotDiff.changes;
    main.append(h("h3", {}, "Going back to " + when(snapshotDiff.taken)),
      c.length ? changeTable(c) : h("p", {}, "The machine matches this snapshot."),
      c.length && view.can_write ? h("p", {class: "buttons"}, h("button", {class: "primary", onclick: () => stageMany(c)}, "Stage these " + c.length + " to go back")) : null);
  }
}

// ---- start --------------------------------------------------------------------------

window.addEventListener("beforeunload", (ev) => { if (staged.size) { ev.preventDefault(); ev.returnValue = ""; } });

(async () => {
  try {
    const s = await api("api/session");
    if (s.authenticated) await load(); else showLogin();
  } catch (e) { showLogin(); $("login-error").textContent = e.message === "Signed out" ? "" : e.message; }
})();
})();
