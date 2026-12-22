import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { describeError, request } from './api';
import { Arrow, CloseIcon, FileIcon, FolderIcon } from './Icons';
import type { MaterialEntry, MaterialsPage } from './types';

function entryDescription(entry: MaterialEntry): string {
  if (entry.kind === 'directory') return 'Folder';
  if (entry.kind === 'symlink') return 'Symbolic link · Not available to open';
  if (entry.kind !== 'file') return 'Other file type · Not available to open';
  if (entry.bytes == null) return 'File';
  if (entry.bytes < 1024) return `${entry.bytes} B`;
  if (entry.bytes < 1024 * 1024) return `${(entry.bytes / 1024).toFixed(1)} KB`;
  return `${(entry.bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function MaterialsBrowser({ onOpen, onClose }: { onOpen: (path: string) => void; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const location = useRef<HTMLParagraphElement>(null);
  const focusLocation = useRef(false);
  const pending = useRef<AbortController | null>(null);
  const [query, setQuery] = useState({ path: '.', after: null as string | null, attempt: 0 });
  const [page, setPage] = useState<MaterialsPage | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const path = page?.path ?? query.path;
  const parent = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '.';

  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    // Native close restores the Browse files button before this node is removed.
    return () => element?.close();
  }, []);

  useLayoutEffect(() => {
    if (focusLocation.current) {
      location.current?.focus();
      focusLocation.current = false;
    }
  }, [query.path]);

  useEffect(() => {
    const controller = new AbortController();
    pending.current = controller;
    const parameters = new URLSearchParams({ path: query.path, limit: '100' });
    if (query.after !== null) parameters.set('after', query.after);
    request<MaterialsPage>(`/api/materials?${parameters}`, { signal: controller.signal })
      .then(next => {
        if (controller.signal.aborted) return;
        setPage(previous => {
          if (query.after === null || previous?.path !== next.path) return next;
          const entries = new Map(previous.entries.map(entry => [entry.name, entry]));
          for (const entry of next.entries) entries.set(entry.name, entry);
          return { ...next, entries: [...entries.values()] };
        });
      })
      .catch(error => { if (!controller.signal.aborted) setError(describeError(error)); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [query]);

  function navigate(directory: string) {
    pending.current?.abort();
    focusLocation.current = directory !== path;
    setPage(null); setError(null); setBusy(true);
    setQuery({ path: directory, after: null, attempt: 0 });
    if (scroller.current) scroller.current.scrollTop = 0;
  }

  function more() {
    if (busy || page?.next_after == null) return;
    setError(null); setBusy(true);
    setQuery({ path: page.path, after: page.next_after, attempt: 0 });
  }

  function retry() {
    if (busy) return;
    setError(null); setBusy(true);
    setQuery(previous => ({ ...previous, attempt: previous.attempt + 1 }));
  }

  return <dialog ref={dialog} className="material-dialog files-dialog" onCancel={event => { event.preventDefault(); onClose(); }} aria-labelledby="files-title">
    <header><FolderIcon /><div><h2 id="files-title">Browse files</h2><p>All files in this workspace.</p></div><button onClick={onClose} aria-label="Close file browser"><CloseIcon /></button></header>
    <div className="files-browser">
      <div className="files-toolbar">
        <button className="files-up" disabled={path === '.'} onClick={() => navigate(parent)} aria-label="Go to parent folder"><Arrow /><span>Up</span></button>
        <p ref={location} className="files-location" tabIndex={-1} aria-label={`Current folder: ${path === '.' ? 'Workspace files' : path}`}>{path === '.' ? 'Workspace files' : path}</p>
        <button className="files-refresh" disabled={busy} onClick={() => navigate(path)}>Refresh</button>
      </div>
      <div className="files-listing" ref={scroller}>
        {page && page.entries.length > 0 && <ul className="files-list">{page.entries.map(entry => {
          const canOpen = entry.kind === 'file' || entry.kind === 'directory';
          return <li key={entry.name}><button className="files-entry" disabled={!canOpen} onClick={() => entry.kind === 'directory' ? navigate(entry.path) : onOpen(entry.path)}>
            {entry.kind === 'directory' ? <FolderIcon /> : <FileIcon />}
            <span><span className="files-name">{entry.name}</span><span className="secondary">{entryDescription(entry)}</span></span>
            {canOpen && <Arrow />}
          </button></li>;
        })}</ul>}
        {busy && <p className="files-status secondary" role="status">{page ? 'Loading more files…' : 'Loading files…'}</p>}
        {error && <div className="files-error"><p className="inline-error" role="alert">{error}</p><button className="outline-button" onClick={retry}>Try again</button></div>}
        {!busy && !error && page?.entries.length === 0 && <p className="files-status empty-text">This folder is empty.</p>}
        {page && <div className="files-pagination"><span className="secondary">{page.entries.length} {page.entries.length === 1 ? 'item' : 'items'} shown</span>
          {page.next_after !== null && !error && <button className="outline-button" onClick={more} disabled={busy}>{busy ? 'Loading…' : 'Show more'}</button>}
        </div>}
      </div>
    </div>
  </dialog>;
}
