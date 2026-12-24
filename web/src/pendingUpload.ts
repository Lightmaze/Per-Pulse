/** Browser-local recovery identity. Native material receipts remain authoritative.
 * Store no file bytes; a user must explicitly reselect the same file.
 */
export type PendingUpload = { id: string; name: string; bytes: number; sha256: string };
const key = (world: string, page: string) =>
  `per-pulse.ui.v2.${encodeURIComponent(world)}.pending-upload.${encodeURIComponent(page)}`;
const fallback = new Map<string, PendingUpload | null>();
function valid(value: unknown): value is PendingUpload {
  if (!value || typeof value !== 'object') return false;
  const row = value as Record<string, unknown>;
  return typeof row.id === 'string' && /^[a-f0-9]{32}$/.test(row.id)
    && typeof row.name === 'string' && typeof row.bytes === 'number' && Number.isSafeInteger(row.bytes) && row.bytes > 0
    && typeof row.sha256 === 'string' && /^[a-f0-9]{64}$/.test(row.sha256);
}
export function readPendingUpload(world: string, page: string): PendingUpload | null {
  const k = key(world, page);
  if (fallback.has(k)) return fallback.get(k) ?? null;
  try {
    const row: unknown = JSON.parse(localStorage.getItem(k) ?? 'null');
    return valid(row) ? row : null;
  } catch { return null; }
}
function write(world: string, page: string, row: PendingUpload | null): void {
  const k = key(world, page);
  try {
    if (row) localStorage.setItem(k, JSON.stringify(row)); else localStorage.removeItem(k);
    fallback.delete(k);
  } catch { fallback.set(k, row); }
}
/** Returns null on different selection: no network request or replacement ID. */
export async function reserveUpload(world: string, page: string, file: File): Promise<PendingUpload | null> {
  const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer())),
    value => value.toString(16).padStart(2, '0')).join('');
  const prior = readPendingUpload(world, page);
  if (prior) return prior.name === file.name && prior.bytes === file.size && prior.sha256 === sha256 ? prior : null;
  const row = { id: crypto.randomUUID().replaceAll('-', ''), name: file.name, bytes: file.size, sha256 };
  write(world, page, row);
  return row;
}
/** After confirmed native receipt AND saved draft, or explicit user abandonment.
 * A stale callback cannot clear a different pending identity.
 */
export function clearPendingUpload(world: string, page: string, id: string): void {
  if (readPendingUpload(world, page)?.id === id) write(world, page, null);
}

// Hold the lock through the HTTP receipt AND draft save, not just reservation.
// A second explicit click while a batch is active must not queue a new upload.
const active = new Set<string>();
export async function withUploadLock(world: string, page: string, work: () => Promise<void>): Promise<boolean> {
  const scope = key(world, page);
  if (active.has(scope)) return false;
  active.add(scope);
  try {
    const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
    if (locks) {
      let entered = false;
      try {
        return await locks.request(scope, { ifAvailable: true }, async lock => {
          if (!lock) return false;
          entered = true;
          await work();
          return true;
        });
      } catch (error) {
        // An error from an already-started upload is never permission to retry it.
        if (entered) throw error;
        if (!(error instanceof DOMException) || !['SecurityError', 'NotSupportedError'].includes(error.name)) throw error;
      }
    }
    // Older/restricted browsers retain same-tab exclusion and ordinary uploads.
    // They do not get cross-tab exclusion; the native receipt still checks ID.
    await work();
    return true;
  } finally { active.delete(scope); }
}

/** The live-tab fallback is useful, but must not be described as reload-safe. */
export function pendingUploadIsDurable(world: string, page: string, id: string): boolean {
  try {
    const row: unknown = JSON.parse(localStorage.getItem(key(world, page)) ?? 'null');
    return valid(row) && row.id === id;
  } catch { return false; }
}
