// Text layer of a PDF, in reading order.
import "./polyfill.js";

const at = (path) => new URL(path, import.meta.url).href;
let loading = null;

export function getPdfJs() {
  if (!loading) {
    loading = import("../pdfjs/pdf.min.mjs").then((mod) => {
      mod.GlobalWorkerOptions.workerPort = new Worker(at("./pdfjs_worker.js"), { type: "module" });
      const helpers = { wasmUrl: at("../pdfjs/wasm/"), cMapUrl: at("../pdfjs/cmaps/"), cMapPacked: true,
        standardFontDataUrl: at("../pdfjs/standard_fonts/"), iccUrl: at("../pdfjs/iccs/"), isEvalSupported: false };
      return { getDocument: (src) => mod.getDocument({ ...helpers, ...src }) };
    });
  }
  return loading;
}

export function textContentToPlain(content) {
  const rows = content.items.filter((it) => typeof it.str === "string" && Array.isArray(it.transform) && it.str.length > 0)
    .map((it) => ({ str: it.str, x: it.transform[4], y: it.transform[5], w: it.width,
      h: it.height || Math.hypot(it.transform[2] || 0, it.transform[3] || 0) || 10 }));
  rows.sort((a, b) => b.y - a.y);
  const lines = [];
  for (const it of rows) {
    const line = lines[lines.length - 1];
    if (line && line[0].y - it.y <= Math.max(Math.max(...line.map((r) => r.h)), it.h) * 0.45) line.push(it);
    else lines.push([it]);
  }
  let out = "";
  for (const line of lines) {
    line.sort((a, b) => a.x - b.x);
    let last = null;
    for (const it of line) {
      // the same text drawn twice on top of itself to look bold: keep one copy
      if (last && it.str === last.str && Math.abs(it.x - last.x) < Math.max(1, it.h * 0.2) && Math.abs(it.y - last.y) < Math.max(1, it.h * 0.2)) continue;
      const gap = last && last.w != null ? it.x - (last.x + last.w) : Infinity;
      if (last && !/\s$/.test(out) && !/^\s/.test(it.str) && gap > Math.min(last.h, it.h) * 0.15) out += gap > it.h * 2.5 ? "    " : " ";
      out += it.str;
      last = it;
    }
    out += "\n";
  }
  return out.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}
