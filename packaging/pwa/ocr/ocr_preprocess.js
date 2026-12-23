// Lighting clean-up before OCR.
export function preprocessCanvasForOcr(canvas) {
    const ctx = canvas.getContext('2d', {
        willReadFrequently: true
    });
    if (!ctx) return;
    const { width: w, height: h } = canvas;
    if (w < 2 || h < 2) return;
    const img = ctx.getImageData(0, 0, w, h);
    flattenLighting(img.data, w, h);
    ctx.putImageData(img, 0, 0);
}
export function flattenLighting(d, w, h) {
    const gray = new Uint8ClampedArray(w * h);
    for(let i = 0, p = 0; i < d.length; i += 4, p++)gray[p] = d[i] * 0.299 + d[i + 1] * 0.587 + d[i + 2] * 0.114 | 0;
    const S = 4;
    const sw = Math.ceil(w / S), sh = Math.ceil(h / S);
    const small = new Float32Array(sw * sh);
    const count = new Uint16Array(sw * sh);
    for(let y = 0; y < h; y++){
        const row = (y / S | 0) * sw;
        for(let x = 0; x < w; x++){
            const k = row + (x / S | 0);
            small[k] += gray[y * w + x];
            count[k]++;
        }
    }
    for(let k = 0; k < small.length; k++)small[k] /= count[k] || 1;
    const r = Math.max(2, Math.round(Math.max(sw, sh) / 60));
    boxBlur(small, sw, sh, r);
    const out = new Uint8ClampedArray(w * h);
    const hist = new Uint32Array(256);
    for(let y = 0; y < h; y++){
        const fy = Math.min(sh - 1, Math.max(0, (y + 0.5) / S - 0.5)), y0 = fy | 0, y1 = Math.min(sh - 1, y0 + 1), ty = fy - y0;
        for(let x = 0; x < w; x++){
            const fx = Math.min(sw - 1, Math.max(0, (x + 0.5) / S - 0.5)), x0 = fx | 0, x1 = Math.min(sw - 1, x0 + 1), tx = fx - x0;
            const top = small[y0 * sw + x0] * (1 - tx) + small[y0 * sw + x1] * tx;
            const bot = small[y1 * sw + x0] * (1 - tx) + small[y1 * sw + x1] * tx;
            const bg = Math.max(1, top * (1 - ty) + bot * ty);
            const v = Math.min(255, gray[y * w + x] / bg * 235) | 0;
            out[y * w + x] = v;
            hist[v]++;
        }
    }
    let cum = 0, lo = 0;
    for(let v = 0; v < 256; v++){
        cum += hist[v];
        if (cum >= out.length * 0.005) {
            lo = v;
            break;
        }
    }
    const range = Math.max(1, 235 - lo);
    for(let i = 0, p = 0; i < d.length; i += 4, p++){
        const v = Math.max(0, Math.min(255, (out[p] - lo) / range * 255)) | 0;
        d[i] = v;
        d[i + 1] = v;
        d[i + 2] = v;
        d[i + 3] = 255;
    }
}
function boxBlur(a, w, h, r) {
    const tmp = new Float32Array(Math.max(w, h));
    for(let y = 0; y < h; y++){
        let sum = 0;
        for(let x = -r; x <= r; x++)sum += a[y * w + Math.min(w - 1, Math.max(0, x))];
        for(let x = 0; x < w; x++){
            tmp[x] = sum / (2 * r + 1);
            sum += a[y * w + Math.min(w - 1, x + r + 1)] - a[y * w + Math.max(0, x - r)];
        }
        a.set(tmp.subarray(0, w), y * w);
    }
    for(let x = 0; x < w; x++){
        let sum = 0;
        for(let y = -r; y <= r; y++)sum += a[Math.min(h - 1, Math.max(0, y)) * w + x];
        for(let y = 0; y < h; y++){
            tmp[y] = sum / (2 * r + 1);
            sum += a[Math.min(h - 1, y + r + 1) * w + x] - a[Math.max(0, y - r) * w + x];
        }
        for(let y = 0; y < h; y++)a[y * w + x] = tmp[y];
    }
}
export function canvasToJpegBlob(canvas, quality = 0.85) {
    return new Promise((res, rej)=>{
        canvas.toBlob((b)=>b ? res(b) : rej(new Error('JPEG encode failed')), 'image/jpeg', quality);
    });
}
