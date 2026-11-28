// SPDX-FileCopyrightText: © 2026 Prajesh-47
// SPDX-License-Identifier: Apache-2.0
// Runs the golden model in Pyodide, off the page's thread. The model's Python files are fetched relative
// to this file, so the page works from any static server rooted at the repository (or GitHub Pages).
//
// Pyodide is the only thing loaded from outside the repository: an exact version, from its official CDN.
const PYODIDE_VERSION = "0.26.4";
const PYODIDE_URL = `https://cdn.jsdelivr.net/pyodide/v${PYODIDE_VERSION}/full/`;

// [path in the repository, relative to this file] -> [path in Pyodide's file system]
const FILES = [
  ["../../model/splice/__init__.py", "/splice-demo/model/splice/__init__.py"],
  ["../../model/splice/isa.py", "/splice-demo/model/splice/isa.py"],
  ["../../model/splice/asm.py", "/splice-demo/model/splice/asm.py"],
  ["../../model/splice/model.py", "/splice-demo/model/splice/model.py"],
  ["../svgwave.py", "/splice-demo/demo/svgwave.py"],
  ["../splicedemo.py", "/splice-demo/demo/splicedemo.py"],
];

let pyodide = null;

async function init() {
  importScripts(PYODIDE_URL + "pyodide.js");
  pyodide = await loadPyodide({ indexURL: PYODIDE_URL });
  const fs = pyodide.FS;
  for (const dir of ["/splice-demo", "/splice-demo/model", "/splice-demo/model/splice", "/splice-demo/demo"]) {
    try { fs.mkdir(dir); } catch (e) { /* exists */ }
  }
  for (const [src, dst] of FILES) {
    const res = await fetch(new URL(src, self.location.href));
    if (!res.ok) throw new Error(`could not fetch ${src}: HTTP ${res.status}`);
    fs.writeFile(dst, await res.text());
  }
  pyodide.runPython(`
import sys, json
sys.path.insert(0, "/splice-demo/demo")
sys.path.insert(0, "/splice-demo/model")
import splicedemo
`);
  return {
    presets: JSON.parse(pyodide.runPython("json.dumps(splicedemo.presets())")),
    python: pyodide.runPython("sys.version.split()[0]"),
    pyodide: PYODIDE_VERSION,
  };
}

function call(fn, request) {
  pyodide.globals.set("request_json", JSON.stringify(request));
  return JSON.parse(pyodide.runPython(`json.dumps(splicedemo.${fn}(json.loads(request_json)))`));
}

self.onmessage = async (event) => {
  const { id, cmd, request } = event.data;
  try {
    let result;
    if (cmd === "init") result = await init();
    else if (cmd === "assemble") result = call("playground_assemble", request);
    else if (cmd === "run") result = call("playground_run", request);
    else throw new Error(`unknown command ${cmd}`);
    self.postMessage({ id, ok: true, result });
  } catch (err) {
    self.postMessage({ id, ok: false, error: String(err && err.message ? err.message : err) });
  }
};
