import { getPdfJs } from "./pdf_text.js";
// Positional bank-statement reader.
const MONTHS = {
    jan: 0,
    feb: 1,
    mar: 2,
    apr: 3,
    may: 4,
    jun: 5,
    jul: 6,
    aug: 7,
    sep: 8,
    sept: 8,
    oct: 9,
    nov: 10,
    dec: 11
};
const DATE_RE = /^(\d{1,2})[/\-. ](\d{1,2}|[A-Za-z]{3,4})[/\-. ](\d{2,4})$/;
const ISO_RE = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/;
export function parseDate(t, order = 'dmy') {
    const s = t.trim();
    const iso = s.match(ISO_RE);
    if (iso) return makeDate(+iso[1], +iso[2] - 1, +iso[3]);
    const m = s.match(DATE_RE);
    if (!m) return null;
    const named = !/^\d+$/.test(m[2]);
    let d = +m[1];
    let mo = named ? MONTHS[m[2].toLowerCase()] : +m[2] - 1;
    if (!named && order === 'mdy') {
        mo = +m[1] - 1;
        d = +m[2];
    }
    let y = +m[3];
    if (y < 100) y += 2000;
    if (mo === undefined) return null;
    return makeDate(y, mo, d);
}
function makeDate(y, mo, d) {
    if (mo < 0 || mo > 11 || d < 1 || d > 31) return null;
    const dt = new Date(Date.UTC(y, mo, d));
    return dt.getUTCDate() === d ? dt : null;
}
export function detectDateOrder(tokens) {
    let dmy = 0, mdy = 0;
    const nums = [];
    for (const t of tokens){
        const m = t.trim().match(DATE_RE);
        if (!m || !/^\d+$/.test(m[2])) continue;
        nums.push(t);
        if (+m[1] > 12 && +m[2] <= 12) dmy++;
        else if (+m[2] > 12 && +m[1] <= 12) mdy++;
    }
    if (dmy && !mdy) return {
        order: 'dmy',
        sure: true
    };
    if (mdy && !dmy) return {
        order: 'mdy',
        sure: true
    };
    if (dmy && mdy) return {
        order: dmy >= mdy ? 'dmy' : 'mdy',
        sure: false
    };
    if (nums.length < 2) return {
        order: 'dmy',
        sure: nums.length === 0
    };
    const inSequence = (order)=>{
        const ts = nums.map((t)=>parseDate(t, order)?.getTime()).filter((x)=>x !== undefined);
        let up = 0, down = 0;
        for(let i = 1; i < ts.length; i++){
            if (ts[i] >= ts[i - 1]) up++;
            if (ts[i] <= ts[i - 1]) down++;
        }
        return Math.max(up, down);
    };
    const a = inSequence('dmy'), b = inSequence('mdy');
    return a === b ? {
        order: 'dmy',
        sure: false
    } : {
        order: a > b ? 'dmy' : 'mdy',
        sure: false
    };
}
export function parseAmount(t) {
    let s = t.trim().replace(/[   ]/g, ' ');
    if (!/\d/.test(s)) return null;
    let mark = null;
    const mm = s.match(/\s?(cr|dr)\.?$/i);
    if (mm) {
        mark = mm[1].toLowerCase();
        s = s.slice(0, mm.index).trim();
    }
    let neg = false;
    if (/^\(.*\)$/.test(s)) {
        neg = true;
        s = s.slice(1, -1).trim();
    }
    if (s.startsWith('-')) {
        neg = true;
        s = s.slice(1).trim();
    }
    if (s.endsWith('-')) {
        neg = true;
        s = s.slice(0, -1).trim();
    }
    s = s.replace(/^(₹|rs\.?|inr|£|€|\$|usd|gbp|eur)\s?/i, '').replace(/\s?(₹|inr|£|€|\$|usd|gbp|eur)$/i, '').trim();
    if (s.startsWith('-')) {
        neg = true;
        s = s.slice(1).trim();
    }
    let intPart, frac = '';
    if (/^\d+$/.test(s)) {
        if (s.length > 3) return null;
        intPart = s;
    } else if (/^\d+[.,]\d{1,2}$/.test(s)) {
        [intPart, frac] = s.split(/[.,]/);
    } else if (/^\d{1,3}(,\d{3})+(\.\d{1,2})?$/.test(s) || /^\d{1,2}(,\d{2})*,\d{3}(\.\d{1,2})?$/.test(s)) {
        [intPart, frac = ''] = s.split('.');
        intPart = intPart.replace(/,/g, '');
    } else if (/^\d{1,3}([. ']\d{3})+(,\d{1,2})?$/.test(s)) {
        [intPart, frac = ''] = s.split(',');
        intPart = intPart.replace(/[. ']/g, '');
    } else if (/^\d{1,3}( \d{3})+(\.\d{1,2})?$/.test(s)) {
        [intPart, frac = ''] = s.split('.');
        intPart = intPart.replace(/ /g, '');
    } else return null;
    const cents = (Number(intPart) * 100 + Number((frac + '00').slice(0, 2))) * (neg ? -1 : 1);
    if (!Number.isSafeInteger(cents)) return null;
    return {
        v: cents / 100,
        cents,
        mark
    };
}
const isDate = (t)=>parseDate(t, 'dmy') !== null || parseDate(t, 'mdy') !== null;
function headerCol(text) {
    const t = text.toLowerCase().replace(/\s+/g, ' ').trim();
    if (/^(s\.?\s?no\.?|sr\.?\s?no\.?|sl\.?\s?no\.?)$/.test(t)) return 'sno';
    if (/value\s?(date|dt)/.test(t)) return 'vdate';
    if (/(txn|tran|transaction|post|posting)?\s?(date|dt)\b/.test(t) && !/balance/.test(t)) return 'date';
    if (/(narration|description|particulars|details|remarks)/.test(t)) return 'desc';
    if (/(chq|cheque|ref)/.test(t)) return 'ref';
    if (/(withdrawal|debit|\bdr\b(?!\/))/.test(t) && !/\/\s?cr/.test(t)) return 'debit';
    if (/(deposit|credit|\bcr\b)/.test(t) && !/dr\s?\//.test(t)) return 'credit';
    if (/^(dr\s?\/\s?cr|cr\s?\/\s?dr|type)$/.test(t)) return 'drcr';
    if (/balance/.test(t)) return 'balance';
    if (/^amount/.test(t)) return 'amount';
    return null;
}
async function readItems(data, password) {
    const pdfjs = await getPdfJs();
    const pdf = await pdfjs.getDocument({
        data,
        password,
        isEvalSupported: false
    }).promise;
    const items = [];
    for(let p = 1; p <= pdf.numPages; p++){
        const page = await pdf.getPage(p);
        const tc = await page.getTextContent();
        for (const it of tc.items){
            if (!it.str || !it.str.trim()) continue;
            items.push({
                s: it.str.trim(),
                x: it.transform[4],
                r: it.transform[4] + it.width,
                y: it.transform[5],
                page: p
            });
        }
    }
    return {
        items,
        pages: pdf.numPages
    };
}
function splitAmounts(it) {
    const raw = it.s.split(/\s+/);
    if (raw.length < 2) return [
        it
    ];
    const toks = [];
    for (const t of raw){
        if (/^(cr|dr)\.?$/i.test(t) && toks.length) toks[toks.length - 1] += ' ' + t;
        else toks.push(t);
    }
    if (toks.length < 2 || !toks.every((t)=>/\d[.,]\d{2}(\s(cr|dr)\.?)?\)?$/i.test(t) && parseAmount(t))) return [
        it
    ];
    const per = (it.r - it.x) / it.s.length;
    const out = [];
    let at = 0;
    for (const t of toks){
        const start = it.s.indexOf(t, at);
        out.push({
            ...it,
            s: t,
            x: it.x + start * per,
            r: it.x + (start + t.length) * per
        });
        at = start + t.length;
    }
    return out;
}
function toLines(items) {
    const lines = [];
    const sorted = items.slice().sort((a, b)=>a.page - b.page || b.y - a.y || a.x - b.x);
    for (const it of sorted){
        const ln = lines.length ? lines[lines.length - 1] : null;
        if (ln && ln.page === it.page && Math.abs(ln.y - it.y) <= 2.5) ln.items.push(it);
        else lines.push({
            y: it.y,
            page: it.page,
            items: [
                it
            ]
        });
    }
    for (const l of lines){
        l.items.sort((a, b)=>a.x - b.x);
        const merged = [];
        for (const it of l.items){
            const prev = merged[merged.length - 1];
            const gap = prev ? it.x - prev.r : 99;
            const twoAmounts = prev && /\d[.,]\d{2}$/.test(prev.s) && /^[-(₹$£€\d]/.test(it.s);
            if (prev && gap > -0.5 && gap < 1.2 && !twoAmounts) {
                prev.s += it.s;
                prev.r = it.r;
            } else merged.push({
                ...it
            });
        }
        l.items = merged.flatMap(splitAmounts);
    }
    return lines;
}
function findHeaders(lines) {
    const out = [];
    for(let i = 0; i < lines.length; i++){
        const group = [
            lines[i]
        ];
        const next = lines[i + 1];
        if (next && next.page === lines[i].page && lines[i].y - next.y < 14 && !next.items.some((t)=>isDate(t.s))) group.push(next);
        const cols = [];
        for (const ln of group)for (const it of ln.items){
            const c = headerCol(it.s);
            if (c) cols.push({
                col: c,
                x: it.x,
                r: it.r
            });
        }
        const has = (c)=>cols.some((x)=>x.col === c);
        if (has('date') && (has('balance') || has('amount') || has('debit') && has('credit'))) {
            out.push({
                cols: cols.sort((a, b)=>a.x - b.x),
                y: lines[i].y,
                page: lines[i].page,
                lines: group.length
            });
            i += group.length - 1;
        }
    }
    return out;
}
function nearestAmountCol(h, it) {
    const amountCols = h.cols.filter((c)=>[
            'debit',
            'credit',
            'amount',
            'balance'
        ].includes(c.col));
    let best = null, bd = Infinity;
    for (const c of amountCols){
        const d = Math.min(Math.abs(c.r - it.r), Math.abs((c.x + c.r) / 2 - (it.x + it.r) / 2));
        if (d < bd) {
            bd = d;
            best = c.col;
        }
    }
    return bd < 60 ? best : null;
}
export async function parseStatement(bytes, password, chosenOrder) {
    const { items, pages } = await readItems(new Uint8Array(bytes), password);
    const warnings = [];
    if (items.length < 20) return {
        rows: [],
        opening: null,
        closing: null,
        pages,
        warnings: [
            'This PDF has no text layer (it is probably a scan). Export the statement from your bank as CSV or as a text PDF.'
        ],
        scanned: true
    };
    const lines = toLines(items);
    const headers = findHeaders(lines);
    if (!headers.length) return {
        rows: [],
        opening: null,
        closing: null,
        pages,
        warnings: [
            'No transaction table header (Date … Balance) was found in this PDF.'
        ],
        scanned: false
    };
    let opening = null, closing = null;
    for (const l of lines){
        const t = l.items.map((x)=>x.s).join(' ');
        const m = t.match(/(opening|closing)\s+balance\s*:?\s*((?:₹|rs\.?|inr|£|€|\$)?\s*-?[\d][\d,. ']*\d(?:\s*(?:cr|dr))?)/i);
        const a = m ? parseAmount(m[2]) : null;
        if (m && a) {
            const v = a.mark === 'dr' ? -Math.abs(a.v) : a.v;
            if (/opening/i.test(m[1]) && opening === null) opening = v;
            else if (/closing/i.test(m[1])) closing = v;
        }
    }
    const dateTokens = items.filter((it)=>isDate(it.s)).map((it)=>it.s);
    const found = detectDateOrder(dateTokens);
    const order = chosenOrder || found.order;
    const sure = chosenOrder ? true : found.sure;
    const badDates = dateTokens.filter((t)=>!parseDate(t, order));
    const sampleAmbiguous = items.find((it)=>{
        const m = it.s.trim().match(DATE_RE);
        return m && /^\d+$/.test(m[2]) && +m[1] <= 12 && +m[2] <= 12 && +m[1] !== +m[2];
    });
    if (!sure && sampleAmbiguous) {
        const d = parseDate(sampleAmbiguous.s, order);
        warnings.push(`Dates such as ${sampleAmbiguous.s.trim()} could be day first or month first. They were read as ${order === 'dmy' ? 'day first' : 'month first'} (${d.getUTCDate()} ${d.toLocaleString('en-GB', {
            month: 'long',
            timeZone: 'UTC'
        })}), the order that keeps the dates in sequence. Check the date column.`);
    }
    const rows = [];
    let cur = null;
    let lastPageDone = 0;
    for (const l of lines){
        const h = [
            ...headers
        ].reverse().find((x)=>x.page < l.page || x.page === l.page && x.y >= l.y);
        if (!h) continue;
        if (l.page === h.page && l.y >= h.y - (h.lines > 1 ? 14 : 2)) continue;
        if (l.page !== lastPageDone) {
            lastPageDone = l.page;
            cur = null;
        }
        const text = l.items.map((x)=>x.s).join(' ');
        if (/^(page \d|this is a computer generated|closing balance|opening balance|total|statement summary|\*{3})/i.test(text)) {
            cur = null;
            continue;
        }
        const dateCol = h.cols.find((c)=>c.col === 'date');
        const descCol = h.cols.find((c)=>c.col === 'desc');
        const firstDate = l.items.find((it)=>parseDate(it.s, order) && Math.abs(it.x - dateCol.x) < 40);
        const amounts = l.items.map((it)=>({
                it,
                a: parseAmount(it.s),
                col: nearestAmountCol(h, it)
            })).filter((x)=>x.a && x.col && (!descCol || x.it.x > descCol.x + 60));
        if (firstDate) {
            cur = {
                date: parseDate(firstDate.s, order),
                dateText: firstDate.s,
                description: '',
                ref: '',
                debit: null,
                credit: null,
                balance: null,
                check: 'unchecked',
                page: l.page
            };
            rows.push(cur);
            let drcr = null;
            for (const it of l.items){
                if (it === firstDate || amounts.some((a)=>a.it === it)) continue;
                const owner = h.cols.reduce((best, c)=>Math.abs(c.x - it.x) < Math.abs(best.x - it.x) ? c : best, h.cols[0]);
                if (/^(dr|cr)\.?$/i.test(it.s)) {
                    drcr = it.s.toLowerCase().startsWith('c') ? 'cr' : 'dr';
                    continue;
                }
                if (owner.col === 'vdate' || owner.col === 'sno' || owner.col === 'date' && parseDate(it.s, order)) continue;
                if (owner.col === 'ref' && /^[\w/-]+$/.test(it.s)) {
                    cur.ref = (cur.ref + ' ' + it.s).trim();
                    continue;
                }
                cur.description = (cur.description + ' ' + it.s).trim();
            }
            for (const { a, col } of amounts){
                if (col === 'balance') cur.balance = a.mark === 'dr' ? -a.v : a.v;
                else if (col === 'debit') cur.debit = Math.abs(a.v);
                else if (col === 'credit') cur.credit = Math.abs(a.v);
                else if (col === 'amount') {
                    const m = a.mark ?? drcr ?? (a.v < 0 ? 'dr' : null);
                    const v = Math.abs(a.v);
                    if (!m) cur.assumed = true;
                    if (m === 'cr') cur.credit = v;
                    else cur.debit = v;
                }
            }
        } else if (cur && !amounts.length) {
            const extra = l.items.filter((it)=>!descCol || it.x >= descCol.x - 8).map((x)=>x.s).join(' ');
            const refCol = h.cols.find((c)=>c.col === 'ref');
            if (refCol && l.items.every((it)=>Math.abs(it.x - refCol.x) < 20)) cur.ref = (cur.ref + extra).trim();
            else cur.description = (cur.description + ' ' + extra).trim();
        } else cur = null;
    }
    const c = (x)=>x === null ? null : Math.round(x * 100);
    let prev = c(opening);
    for (const r of rows){
        const bal = c(r.balance);
        if (bal !== null && prev !== null) {
            const delta = bal - prev;
            const debit = c(r.debit);
            if (debit !== null && r.credit === null && delta + debit !== 0 && delta - debit === 0) {
                r.credit = r.debit;
                r.debit = null;
            }
            const amt = r.debit ?? r.credit;
            const expect = prev - (c(r.debit) ?? 0) + (c(r.credit) ?? 0);
            r.check = amt === null ? 'unchecked' : expect === bal ? 'ok' : 'mismatch';
        }
        if (bal !== null) prev = bal;
    }
    const bad = rows.filter((r)=>r.check === 'mismatch').length;
    if (bad) warnings.push(`${bad} row${bad > 1 ? 's do' : ' does'} not match the running balance. They are marked in the file; check them against the PDF.`);
    if (opening === null && rows.length) warnings.push('No opening balance was found, so the first row could not be checked.');
    return {
        rows,
        opening,
        closing,
        pages,
        warnings,
        scanned: false,
        dateSure: sure || !sampleAmbiguous,
        badDates
    };
}
