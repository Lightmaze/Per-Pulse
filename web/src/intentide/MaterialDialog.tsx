import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { describeError, request } from './api';
import { CloseIcon, FileIcon } from './Icons';
import { basename } from './format';
import type { Material } from './types';

export function MaterialDialog({ path, onClose }: { path: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [material, setMaterial] = useState<Material | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    // Close while the dialog is still connected so native focus restoration
    // can return to its opener in the underlying file browser or workspace.
    return () => element?.close();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    request<Material>(`/api/material?path=${encodeURIComponent(path)}`, { signal: controller.signal })
      .then(setMaterial).catch(error => { if (!controller.signal.aborted) setError(describeError(error)); });
    return () => controller.abort();
  }, [path]);
  async function more() {
    if (!material?.truncated || material.next_offset === null) return;
    setBusy(true); setError(null);
    try {
      const next = await request<Material>(`/api/material?path=${encodeURIComponent(path)}&offset=${material.next_offset}`);
      setMaterial(previous => previous ? { ...next, text: previous.text + next.text } : next);
    } catch (error) { setError(describeError(error)); }
    finally { setBusy(false); }
  }
  return <dialog ref={dialog} className="material-dialog" onCancel={event => { event.preventDefault(); onClose(); }} aria-labelledby="material-title">
    <header><FileIcon /><div><h2 id="material-title">{basename(path)}</h2><p>{path}</p></div><button onClick={onClose} aria-label="Close material"><CloseIcon /></button></header>
    <div className="material-body">{error && <p className="inline-error" role="alert">{error}</p>}{material ? <pre>{material.text}</pre> : !error && <p className="secondary" role="status">Opening material…</p>}
      {material?.truncated && <button className="outline-button" onClick={() => void more()} disabled={busy}>{busy ? 'Loading…' : 'Read more'}</button>}
    </div>
  </dialog>;
}
