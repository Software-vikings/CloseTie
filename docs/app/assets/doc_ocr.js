// Reads a PDF or a picture inside the browser: the PDF's own text first, OCR for scans and photos.
// Nothing leaves the page.
import { assemblePageText, normalizeTessWords } from "./ocr_layout.js";
import { preprocessCanvasForOcr } from "./ocr_preprocess.js";
import { getPdfJs, textContentToPlain } from "./pdf_text.js";
import { parseStatement } from "./statement_table.js";

const at = (path) => new URL(path, import.meta.url).href;
const TARGET_LONG = 1900, IDLE_MS = 3 * 60 * 1000, MAX_PAGES = 30, SCAN_CHARS = 25;
let reader = null, idle = null;

export const isReadable = (name) => /\.(pdf|png|jpe?g|webp)$/i.test(name);

function bumpIdle() {
  clearTimeout(idle);
  idle = setTimeout(() => { const r = reader; reader = null; if (r) r.then((w) => w.terminate()).catch(() => {}); }, IDLE_MS);
}

function ocrWorker(progress) {
  bumpIdle();
  if (!reader) {
    progress("Getting the text reader ready\u2026");
    reader = import("../tesseract/tesseract.esm.min.js").then(async ({ default: Tesseract }) => {
      const worker = await Tesseract.createWorker("eng", 1, {
        workerPath: at("../tesseract/worker.min.js"), workerBlobURL: false,
        corePath: at("../tesseract/tesseract-core-simd-lstm.wasm.js"),
        langPath: at("../ocr").replace(/\/$/, ""), cacheMethod: "none", gzip: true,
      });
      await worker.setParameters({ tessedit_pageseg_mode: "3", preserve_interword_spaces: "1", user_defined_dpi: "300" });
      return worker;
    }).catch((e) => { reader = null; throw e; });
  }
  return reader;
}

function canvasOf(width, height) {
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.ceil(width));
  c.height = Math.max(1, Math.ceil(height));
  return c;
}

const jpeg = (canvas) => new Promise((ok, fail) => canvas.toBlob((b) => (b ? ok(b) : fail(new Error("the picture could not be prepared"))), "image/jpeg", 0.9));

// Mean confidence of real words; low on a page read sideways or upside down.
function score(words) {
  const real = words.filter((w) => w.text.replace(/[^\p{L}\p{N}]/gu, "").length >= 2);
  if (real.length < 3) return 0;
  const long = real.filter((w) => w.text.length >= 3);
  const sideways = long.length >= 3 && long.filter((w) => w.bbox.y1 - w.bbox.y0 > (w.bbox.x1 - w.bbox.x0) * 1.2).length > long.length / 2;
  const mean = real.reduce((a, w) => a + w.confidence, 0) / real.length;
  return sideways ? Math.min(mean, 40) : mean;
}

function turned(src, turn) {
  const swap = turn !== 180;
  const c = canvasOf(swap ? src.height : src.width, swap ? src.width : src.height);
  const g = c.getContext("2d", { alpha: false });
  g.translate(c.width / 2, c.height / 2);
  g.rotate((turn * Math.PI) / 180);
  g.drawImage(src, -src.width / 2, -src.height / 2);
  return c;
}

async function readCanvas(canvas, progress) {
  const worker = await ocrWorker(progress);
  preprocessCanvasForOcr(canvas);
  const read = async (c) => {
    const { data } = await worker.recognize(await jpeg(c), {}, { text: true, blocks: true });
    const words = [];
    for (const b of data.blocks || []) for (const p of b.paragraphs || []) for (const l of p.lines || []) words.push(...(l.words || []));
    return { text: data.text || "", words: normalizeTessWords(words), width: c.width, height: c.height };
  };
  let best = await read(canvas);
  let top = score(best.words);
  if (best.words.length >= 3 && top < 62) {
    for (const turn of [180, 90, 270]) {
      const next = await read(turned(canvas, turn));
      const s = score(next.words);
      if (s > top + 8) { best = next; top = s; }
      if (top >= 80) break;
    }
  }
  bumpIdle();
  const page = assemblePageText(best.words, best.width, best.height, best.text);
  return { text: page.text, dropped: page.droppedWordCount || 0, unsure: page.mostlyFiltered };
}

function notesFor(dropped, unsure, used) {
  const notes = [];
  if (used) notes.push("Read from a picture of the page: compare the figures with the original.");
  if (unsure) notes.push("The picture was hard to read.");
  if (dropped) notes.push(`${dropped} unclear word${dropped > 1 ? "s" : ""} near the edges left out.`);
  return notes;
}

async function readPdf(file, progress) {
  const pdfjs = await getPdfJs();
  const task = pdfjs.getDocument({ data: new Uint8Array(await file.arrayBuffer()) });
  let pdf;
  try {
    pdf = await task.promise;
  } catch (e) {
    throw new Error(e && e.name === "PasswordException" ? "That PDF is password protected: remove the password first." : "That PDF could not be read.");
  }
  if (pdf.numPages > MAX_PAGES) throw new Error(`That PDF has ${pdf.numPages} pages; the limit here is ${MAX_PAGES}.`);
  const pages = [];
  let dropped = 0, unsure = false, used = false;
  try {
    for (let n = 1; n <= pdf.numPages; n++) {
      progress(`Reading page ${n} of ${pdf.numPages}\u2026`);
      const page = await pdf.getPage(n);
      let text = textContentToPlain(await page.getTextContent());
      if (text.replace(/\s/g, "").length < SCAN_CHARS) {
        const size = page.getViewport({ scale: 1 });
        const viewport = page.getViewport({ scale: Math.min(3, Math.max(0.55, TARGET_LONG / Math.max(size.width, size.height))) });
        const canvas = canvasOf(viewport.width, viewport.height);
        const ctx = canvas.getContext("2d", { alpha: false });
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        await page.render({ canvasContext: ctx, viewport, canvas }).promise;
        const read = await readCanvas(canvas, progress);
        canvas.width = canvas.height = 0;
        text = read.text; dropped += read.dropped; unsure = unsure || read.unsure; used = true;
      }
      pages.push(text);
      page.cleanup();
    }
  } finally {
    await task.destroy();
  }
  return { text: pages.join("\n\n"), ocr: used, notes: notesFor(dropped, unsure, used) };
}

async function readPicture(file, progress) {
  let bitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });   // phone photos carry a rotate flag
  } catch (e) {
    throw new Error("That picture could not be opened: save it as JPG or PNG.");
  }
  const scale = Math.min(2, Math.max(0.3, TARGET_LONG / Math.max(bitmap.width, bitmap.height)));
  const canvas = canvasOf(bitmap.width * scale, bitmap.height * scale);
  const ctx = canvas.getContext("2d", { alpha: false });
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  progress("Reading the picture\u2026");
  const read = await readCanvas(canvas, progress);
  canvas.width = canvas.height = 0;
  return { text: read.text, ocr: true, notes: notesFor(read.dropped, read.unsure, true) };
}

export async function readDocument(file, progress = () => {}) {
  const result = /\.pdf$/i.test(file.name) ? await readPdf(file, progress) : await readPicture(file, progress);
  if (!result.text.trim()) throw new Error("No text could be read from that file.");
  return result;
}

const cell = (v) => (/[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);

/**
 * A PDF bank statement as a bank feed CSV. Fails closed: an unreadable date, a date that could be read two ways,
 * a row that does not tie to the running balance or an amount whose side is a guess stops the whole file.
 */
export async function statementToCsv(file, dateFormat) {
  const chosen = dateFormat === "dmy" || dateFormat === "mdy" ? dateFormat : "";
  const res = await parseStatement(await file.arrayBuffer(), undefined, chosen);
  if (!res.rows.length) throw new Error(res.warnings[0] || "No transaction rows were found in that statement.");
  if (!res.dateSure) throw new Error("The dates could be read day first or month first. Choose one under \u201cDates in your files\u201d and run again.");
  if (res.badDates.length) throw new Error(`${res.badDates[0]} is not a date in the chosen order. Check \u201cDates in your files\u201d.`);
  const lines = ["date,description,amount"];
  for (const r of res.rows) {
    const where = `${r.dateText} ${r.description}`.trim().slice(0, 60);
    if (!r.date || (r.debit === null) === (r.credit === null)) throw new Error(`This row has no single amount: ${where}.`);
    if (r.check === "mismatch") throw new Error(`This row does not match the running balance: ${where}. Nothing was imported.`);
    if (r.check === "unchecked" && r.assumed) throw new Error(`It is not clear whether this row is money in or out: ${where}.`);
    const amount = r.credit !== null ? r.credit : -r.debit;
    lines.push([r.date.toISOString().slice(0, 10), cell(r.description), amount.toFixed(2)].join(","));
  }
  const last = res.rows[res.rows.length - 1];
  if (res.closing !== null && last.balance !== null && Math.round(res.closing * 100) !== Math.round(last.balance * 100)) {
    throw new Error("The last row does not reach the closing balance: rows are missing. Nothing was imported.");
  }
  return lines.join("\n") + "\n";
}
