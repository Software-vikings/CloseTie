// The patch must run before PDF.js sets up its message handler.
import "./polyfill.js";
import "../pdfjs/pdf.worker.min.mjs";
