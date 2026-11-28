// SPDX-FileCopyrightText: © 2026 Prajesh-47
// SPDX-License-Identifier: Apache-2.0
// The playground page: picks a preset, sends assembly to the worker, and shows what comes back.
"use strict";

const $ = (id) => document.getElementById(id);
const worker = new Worker("worker.js");
const pending = new Map();
let nextId = 1;
let presets = [];
let lastSvg = "";

function ask(cmd, request) {
  const id = nextId++;
  worker.postMessage({ id, cmd, request });
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

worker.onmessage = (event) => {
  const { id, ok, result, error } = event.data;
  const p = pending.get(id);
  if (!p) return;
  pending.delete(id);
  if (ok) p.resolve(result); else p.reject(new Error(error));
};
worker.onerror = (event) => setStatus(`worker error: ${event.message}`, "bad");

function setStatus(text, kind) {
  const el = $("status");
  el.textContent = text;
  el.className = "status" + (kind ? " " + kind : "");
}

function busy(on) {
  for (const id of ["assemble", "run", "preset"]) $(id).disabled = on;
}

function currentPreset() {
  return presets.find((p) => p.key === $("preset").value);
}

function showMessages(error, warnings) {
  const box = $("messages");
  box.replaceChildren();
  if (error) {
    const li = document.createElement("li");
    li.className = "bad";
    li.textContent = error;
    box.append(li);
  }
  for (const w of warnings || []) {
    const li = document.createElement("li");
    li.className = "warn";
    li.textContent = "warning: " + w;
    box.append(li);
  }
}

function showChecks(checks) {
  const box = $("checks");
  box.replaceChildren();
  for (const c of checks || []) {
    const li = document.createElement("li");
    li.className = c.ok ? "good" : "bad";
    li.textContent = `${c.ok ? "pass" : "FAIL"}  ${c.name}${c.detail ? ": " + c.detail : ""}`;
    box.append(li);
  }
  $("checks-wrap").hidden = !(checks && checks.length);
}

async function loadPreset() {
  const p = currentPreset();
  const custom = !p;
  $("custom-fields").hidden = !custom;
  if (custom) {
    $("source").value = "; Your program. No devices are attached: every line idles high unless the chip drives it.\n"
      + "; Lines 0-7 are the bus (A side 0-3, B side 4-7), 8-11 the AUX outputs.\n"
      + "        set     4, 0\n        mode    4, eng\n        tset    100\ntop:    set.t   4, 1\n"
      + "        set.t   4, 0\n        jmp     top\n";
    $("cycles").value = 2000;
    $("about").textContent = "A blank program with no device models. Host words are pushed as soon as the FIFO has room.";
    return;
  }
  $("cycles").value = p.cycles;
  $("about").textContent = `${p.title}: model/firmware/${p.file}, with the device models and decoders from `
    + `demo/splicedemo.py. Edit the program freely; the devices and decoders stay attached.`
    + (p.cycles > 500000 ? " This one is long: expect a minute or more in the browser." : "");
  setStatus(`loading ${p.file}...`);
  try {
    const res = await fetch(new URL(`../../model/firmware/${p.file}`, location.href));
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    $("source").value = await res.text();
    setStatus("ready", "good");
  } catch (err) {
    setStatus(`could not load ${p.file}: ${err.message}`, "bad");
  }
}

function request() {
  const p = currentPreset();
  const host = $("host").value.split(/[\s,]+/).filter((w) => w);
  return {
    preset: p ? p.key : "",
    source: $("source").value,
    cycles: Number($("cycles").value),
    host,
    contexts: Number($("contexts").value) || 0,
  };
}

async function assemble() {
  busy(true);
  setStatus("assembling...");
  try {
    const r = await ask("assemble", request());
    showMessages(r.error, r.warnings);
    $("listing").textContent = r.listing || "";
    setStatus(r.ok ? `assembled: ${r.summary}` : "assembly failed", r.ok ? "good" : "bad");
  } catch (err) {
    setStatus(err.message, "bad");
  } finally {
    busy(false);
  }
}

async function run() {
  busy(true);
  const start = performance.now();
  const tick = setInterval(() => setStatus(`running ${$("cycles").value} cycles... ${((performance.now() - start) / 1000).toFixed(0)} s`), 500);
  setStatus("running...");
  try {
    const r = await ask("run", request());
    showMessages(r.error, r.warnings);
    if (r.ok) {
      lastSvg = r.svg;
      $("wave").innerHTML = r.svg;  // made by svgwave.py from numbers and escaped text only
      $("download").hidden = false;
      showChecks(r.checks);
      $("log").textContent = (r.log || []).join("\n");
      setStatus(`done in ${((performance.now() - start) / 1000).toFixed(1)} s`, "good");
    } else {
      setStatus("run failed", "bad");
    }
  } catch (err) {
    setStatus(err.message, "bad");
  } finally {
    clearInterval(tick);
    busy(false);
  }
}

function download() {
  const blob = new Blob([lastSvg], { type: "image/svg+xml" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${$("preset").value || "splice"}.svg`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

async function main() {
  busy(true);
  setStatus("loading Pyodide and the model (first visit downloads about 10 MB)...");
  try {
    const info = await ask("init");
    presets = info.presets;
    const sel = $("preset");
    const groups = { protocols: [], inline: [] };
    for (const p of presets) groups[p.inline ? "inline" : "protocols"].push(p);
    for (const [label, list] of [["Protocols", groups.protocols], ["Inline alteration", groups.inline]]) {
      const og = document.createElement("optgroup");
      og.label = label;
      for (const p of list) og.append(new Option(`${p.title} (${p.file})`, p.key));
      sel.append(og);
    }
    const og = document.createElement("optgroup");
    og.label = "Your own";
    og.append(new Option("Blank program, no devices", ""));
    sel.append(og);
    // ?preset=can picks a preset, and &run=1 runs it once loaded: links can point at a demo
    const params = new URLSearchParams(location.search);
    const wanted = params.get("preset");
    sel.value = presets.some((p) => p.key === wanted) ? wanted : "uart_flip";
    $("versions").textContent = `Pyodide ${info.pyodide}, Python ${info.python}`;
    busy(false);
    await loadPreset();
    if (params.get("run") === "1") await run();
  } catch (err) {
    setStatus(`could not start: ${err.message}. Serve the repository root over HTTP (see demo/README.md).`, "bad");
  }
}

$("preset").addEventListener("change", loadPreset);
$("assemble").addEventListener("click", assemble);
$("run").addEventListener("click", run);
$("download").addEventListener("click", download);
$("source").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); }
  if (e.key === "Tab") {  // a tab key that indents, as assembly wants
    e.preventDefault();
    const t = e.target, s = t.selectionStart;
    t.value = t.value.slice(0, s) + "        " + t.value.slice(t.selectionEnd);
    t.selectionStart = t.selectionEnd = s + 8;
  }
});
main();
