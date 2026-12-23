// Reading order of OCR words.
const MIN_CONFIDENCE = 58;
const MARGIN_FRAC = 0.05;
const CONTENT_WIDTH_FRAC = 0.88;
const SYMBOLISH = /^[®©§†‡¶•·°≈≠≤≥←→↑↓⇒⇔♠♣♥♦□■▪▫▲△▼▽★☆✓✗✕✖+|\\/_=*~`'^<>{}[\]()]+$/;
function isMostlySymbols(s) {
    const t = s.trim();
    if (!t) return true;
    if (SYMBOLISH.test(t)) return true;
    const letters = (t.match(/[\p{L}\p{N}\p{M}]/gu) || []).length;
    return letters / t.length < 0.35;
}
const CURRENCY = /^(?:[£€$₹¥]|Rs\.?|INR|USD|GBP|EUR)$/i;
export function isFigure(t) {
    if (CURRENCY.test(t)) return true;
    if (!/\d/.test(t)) return false;
    const figureChars = (t.match(/[\d.,:/\-+()%£€$₹¥]/g) || []).length;
    return figureChars / t.length >= 0.6;
}
function looksRotated(w) {
    const bw = Math.max(1, w.bbox.x1 - w.bbox.x0);
    const bh = Math.max(1, w.bbox.y1 - w.bbox.y0);
    return bh > bw * 1.85 && bh > 18;
}
function inOuterMargin(w, pageW, pageH) {
    const mx = pageW * MARGIN_FRAC;
    const my = pageH * MARGIN_FRAC;
    const cx = (w.bbox.x0 + w.bbox.x1) / 2;
    const cy = (w.bbox.y0 + w.bbox.y1) / 2;
    return cx < mx || cx > pageW - mx || cy < my || cy > pageH - my;
}
function inCentralBand(w, pageW) {
    const band = pageW * CONTENT_WIDTH_FRAC;
    const left = (pageW - band) / 2;
    const right = left + band;
    const cx = (w.bbox.x0 + w.bbox.x1) / 2;
    return cx >= left && cx <= right;
}
export function normalizeTessWords(words) {
    if (!words?.length) return [];
    const out = [];
    for (const w of words){
        const text = (w.text || '').trim();
        if (!text) continue;
        const bbox = w.bbox;
        if (!bbox) continue;
        out.push({
            text,
            confidence: typeof w.confidence === 'number' ? w.confidence : 0,
            bbox: {
                x0: bbox.x0,
                y0: bbox.y0,
                x1: bbox.x1,
                y1: bbox.y1
            }
        });
    }
    return out;
}
function filterWords(words, pageW, pageH) {
    return words.filter((w)=>{
        if (isFigure(w.text)) return w.confidence >= 30;
        const nonLatin = /[^\u0000-\u024F\s]/.test(w.text);
        if (w.confidence < (nonLatin ? 40 : MIN_CONFIDENCE)) return false;
        if (w.confidence < 80 && looksRotated(w)) return false;
        if (w.confidence < 80 && inOuterMargin(w, pageW, pageH)) return false;
        if (w.confidence < 80 && !inCentralBand(w, pageW)) return false;
        if (w.text.length <= 1 && w.confidence < 75) return false;
        if (isMostlySymbols(w.text) && w.text.length <= 2) return false;
        return true;
    });
}
export function estimateTilt(words) {
    if (words.length < 6) return 0;
    const slopes = [];
    const sorted = [
        ...words
    ].sort((a, b)=>a.bbox.x0 - b.bbox.x0);
    for (const a of sorted){
        const ha = a.bbox.y1 - a.bbox.y0;
        let best = null;
        for (const b of sorted){
            if (b.bbox.x0 <= a.bbox.x1) continue;
            if (best && b.bbox.x0 >= best.bbox.x0) break;
            const hb = b.bbox.y1 - b.bbox.y0;
            const overlap = Math.min(a.bbox.y1, b.bbox.y1) - Math.max(a.bbox.y0, b.bbox.y0);
            if (overlap < Math.min(ha, hb) * 0.5 || b.bbox.x0 - a.bbox.x1 > Math.max(ha, hb) * 3) continue;
            best = b;
        }
        if (!best) continue;
        const dx = (best.bbox.x0 + best.bbox.x1) / 2 - (a.bbox.x0 + a.bbox.x1) / 2;
        if (dx > 0) slopes.push(((best.bbox.y0 + best.bbox.y1) / 2 - (a.bbox.y0 + a.bbox.y1) / 2) / dx);
    }
    if (slopes.length < 5) return 0;
    slopes.sort((x, y)=>x - y);
    const m = slopes[slopes.length >> 1];
    return Math.abs(m) < 0.004 ? 0 : Math.max(-0.1, Math.min(0.1, m));
}
export function wordsToReadingOrderText(words) {
    if (!words.length) return '';
    const slope = estimateTilt(words);
    const withH = words.map((w)=>{
        const h = Math.max(1, w.bbox.y1 - w.bbox.y0);
        const cx = (w.bbox.x0 + w.bbox.x1) / 2;
        const cy = (w.bbox.y0 + w.bbox.y1) / 2 - slope * cx;
        return {
            ...w,
            h,
            cy,
            x: w.bbox.x0
        };
    });
    withH.sort((a, b)=>{
        const dy = a.cy - b.cy;
        if (Math.abs(dy) > Math.max(a.h, b.h) * 0.5) return dy;
        return a.x - b.x;
    });
    const lines = [];
    let line = '';
    let prev = null;
    for (const w of withH){
        if (prev && Math.abs(w.cy - prev.cy) > Math.max(prev.h, w.h) * 0.55) {
            if (line) lines.push(line);
            line = '';
            prev = null;
        }
        if (!prev) line = w.text;
        else {
            const gap = w.bbox.x0 - prev.bbox.x1;
            const h = Math.max(prev.h, w.h);
            if (CURRENCY.test(prev.text) && /^[\d(.,-]/.test(w.text) && gap < h * 2) line += w.text;
            else if (gap > h * 2.5) line += '    ' + w.text;
            else line += ' ' + w.text;
        }
        prev = w;
    }
    if (line) lines.push(line);
    return lines.join('\n').replace(/ +\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}
export function assemblePageText(words, pageW, pageH, rawText) {
    const rawWordCount = words.length;
    const kept = filterWords(words, pageW, pageH);
    const text = wordsToReadingOrderText(kept);
    if (text) {
        return {
            text,
            rawWordCount,
            keptWordCount: kept.length,
            mostlyFiltered: false,
            droppedWordCount: rawWordCount - kept.length
        };
    }
    const raw = (rawText || '').trim();
    const rawLen = raw.replace(/\s+/g, '').length;
    const mostlyFiltered = rawWordCount >= 12 || rawLen >= 40;
    return {
        text: raw,
        rawWordCount,
        keptWordCount: 0,
        mostlyFiltered,
        droppedWordCount: 0
    };
}
export function formatOcrPageBlock(pageNum, result) {
    return `--- Page ${pageNum} ---\n${result.text}`;
}
export function ocrQualityNote(unsurePages, dropped) {
    const parts = [];
    if (unsurePages.length) parts.push(`page${unsurePages.length > 1 ? 's' : ''} ${unsurePages.join(', ')} read with low certainty, check ${unsurePages.length > 1 ? 'them' : 'it'} against the original`);
    if (dropped > 0) parts.push(`${dropped} unsure word${dropped > 1 ? 's' : ''} near edges or in margins left out`);
    return parts.length ? ` · ${parts.join(' · ')}` : '';
}
