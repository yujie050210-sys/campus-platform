/**
 * RFC 9562 §5.7 UUIDv7 generator (zero dependencies, monotonic within same millisecond).
 */
let lastMs = -1;
let seq12 = 0;

function randomBytes(length: number): Uint8Array {
  const buf = new Uint8Array(length);
  if (typeof globalThis.crypto !== "undefined" && typeof globalThis.crypto.getRandomValues === "function") {
    globalThis.crypto.getRandomValues(buf);
    return buf;
  }
  for (let i = 0; i < length; i += 1) {
    buf[i] = Math.floor(Math.random() * 256);
  }
  return buf;
}

function hexByte(value: number): string {
  return (value & 0xff).toString(16).padStart(2, "0");
}

/** Generate a lowercase 36-char RFC 9562 UUIDv7 string. */
export function uuidv7(nowMsInput?: number): string {
  const nowMs = Math.max(0, Math.trunc(nowMsInput ?? Date.now()));
  const rnd = randomBytes(10);

  if (nowMs > lastMs) {
    lastMs = nowMs;
    // Use 11 random bits so at least 2048 same-ms monotonic increments remain before rollover.
    seq12 = ((rnd[0] << 8) | rnd[1]) & 0x07ff;
  } else {
    seq12 += 1;
    if (seq12 > 0x0fff) {
      lastMs += 1;
      seq12 = 0;
    }
  }

  const bytes = new Uint8Array(16);
  const ts = BigInt(lastMs);
  bytes[0] = Number((ts >> 40n) & 0xffn);
  bytes[1] = Number((ts >> 32n) & 0xffn);
  bytes[2] = Number((ts >> 24n) & 0xffn);
  bytes[3] = Number((ts >> 16n) & 0xffn);
  bytes[4] = Number((ts >> 8n) & 0xffn);
  bytes[5] = Number(ts & 0xffn);

  // Version 7 (0111) + top 4 bits of seq12
  bytes[6] = 0x70 | ((seq12 >> 8) & 0x0f);
  // Bottom 8 bits of seq12
  bytes[7] = seq12 & 0xff;

  // Variant 10xx + 62-bit rand_b
  bytes[8] = 0x80 | (rnd[2] & 0x3f);
  bytes[9] = rnd[3];
  bytes[10] = rnd[4];
  bytes[11] = rnd[5];
  bytes[12] = rnd[6];
  bytes[13] = rnd[7];
  bytes[14] = rnd[8];
  bytes[15] = rnd[9];

  const hex = Array.from(bytes, hexByte).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

/** Reset internal clock state (for unit tests exercising clock skew). */
export function _resetUuidv7ClockForTest(): void {
  lastMs = -1;
  seq12 = 0;
}
