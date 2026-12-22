/**
 * The Rough.js seed for a shape (spec 0013, AC-5): the FNV-1a 32 bit hash of a stable key's UTF-8 bytes,
 * masked to 31 bits, with 0 mapped to 1 (Rough.js treats a seed of 0 as "random").
 */

const FNV_OFFSET = 0x811c9dc5;
const FNV_PRIME = 0x01000193;
const encoder = new TextEncoder();

export function fnv1a32(key: string): number {
  let hash = FNV_OFFSET;
  for (const byte of encoder.encode(key)) {
    hash ^= byte;
    hash = Math.imul(hash, FNV_PRIME) >>> 0;
  }
  return hash >>> 0;
}

export function seedFor(key: string): number {
  const seed = fnv1a32(key) & 0x7fffffff;
  return seed === 0 ? 1 : seed;
}
