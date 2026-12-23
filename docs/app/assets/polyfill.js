// PDF.js 6 uses Map/WeakMap.prototype.getOrInsertComputed; add it where the browser has none.
for (const proto of [Map.prototype, WeakMap.prototype]) {
  if ("getOrInsertComputed" in proto) continue;
  Object.defineProperty(proto, "getOrInsertComputed", { configurable: true, writable: true,
    value(key, make) { if (this.has(key)) return this.get(key); const value = make(key); this.set(key, value); return value; } });
}
