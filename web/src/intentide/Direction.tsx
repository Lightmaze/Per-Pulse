import { useEffect, useReducer, useRef, useState } from 'react';
import { describeError, HttpError } from './api';
import { DIRECTION_LIMIT, directionEdit, directionLength, EMPTY_DIRECTION } from './directionState';
import type { HumanDirection } from './types';

interface DirectionProps {
  direction?: HumanDirection;
  onSave: (text: string, expectedVersion: number) => Promise<HumanDirection>;
  onRefresh: () => Promise<void>;
}

export function Direction({ direction = EMPTY_DIRECTION, onSave, onRefresh }: DirectionProps) {
  const [draft, dispatch] = useReducer(directionEdit, null);
  const [busy, setBusy] = useState<'save' | 'clear' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState('');
  const input = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const requestInProgress = useRef(false);
  const editing = draft !== null;
  const conflict = !!draft && (draft.conflicted || draft.expectedVersion !== direction.version);
  const latestAvailable = !!draft && direction.version !== draft.expectedVersion;
  const length = directionLength(draft?.text || '');
  const tooLong = length > DIRECTION_LIMIT;

  useEffect(() => { if (editing) input.current?.focus(); }, [editing]);

  function edit() {
    dispatch({ type: 'open', direction });
    setError(null); setStatus('');
  }
  function cancel() {
    if (requestInProgress.current) return;
    dispatch({ type: 'close' });
    setError(null); setStatus('');
    requestAnimationFrame(() => editButton.current?.focus());
  }
  async function save(text: string, expectedVersion: number, clearing = false) {
    if (requestInProgress.current || directionLength(text) > DIRECTION_LIMIT) return;
    requestInProgress.current = true;
    setBusy(clearing ? 'clear' : 'save'); setError(null); setStatus('');
    // A conflicting clear keeps the intended empty draft for explicit review.
    if (clearing) dispatch({ type: 'open', direction: { text: '', version: expectedVersion } });
    try {
      await onSave(text, expectedVersion);
      dispatch({ type: 'close' });
      setStatus(text.trim() ? 'Direction saved.' : 'Direction cleared.');
      requestAnimationFrame(() => editButton.current?.focus());
    } catch (failure) {
      if (failure instanceof HttpError && failure.status === 409) {
        dispatch({ type: 'conflict' });
        void onRefresh();
      } else {
        setError(describeError(failure));
      }
    } finally {
      requestInProgress.current = false; setBusy(null);
    }
  }
  return <section className="side-section direction-section" aria-labelledby="direction-title">
    <div className="direction-heading"><h2 id="direction-title">Direction</h2>{!editing && <button ref={editButton} className="direction-text-button" onClick={edit} disabled={busy !== null}>Edit</button>}</div>
    <p className="direction-hint" id="direction-hint">Kept across activities until you change or clear it.</p>
    {draft ? <form className="direction-editor" onSubmit={event => { event.preventDefault(); if (!conflict) void save(draft.text, draft.expectedVersion); }}>
      <label className="sr-only" htmlFor="direction-draft">Continuing direction</label>
      <textarea ref={input} id="direction-draft" value={draft.text} onChange={event => dispatch({ type: 'change', text: event.target.value })}
        rows={7} disabled={busy !== null} maxLength={DIRECTION_LIMIT * 2} aria-describedby={`direction-hint direction-count${tooLong ? ' direction-length-error' : ''}`}
        aria-invalid={tooLong || undefined} onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === 'Escape') { event.preventDefault(); cancel(); }
          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
            event.preventDefault(); if (!conflict) void save(draft.text, draft.expectedVersion);
          }
        }} />
      <p className={`direction-count${tooLong ? ' over-limit' : ''}`} id="direction-count">{length.toLocaleString()} / 16,000 characters</p>
      {tooLong && <p className="inline-error" id="direction-length-error">Shorten the direction to 16,000 characters before saving.</p>}
      {conflict && <div className="direction-conflict" role="alert">
        <p>The direction changed elsewhere. Your draft is kept.</p>
        {latestAvailable ? <>
          <p className="direction-current-label">Current direction</p>
          <blockquote>{direction.text || 'No direction set.'}</blockquote>
          <div className="direction-conflict-actions">
            <button type="button" className="direction-text-button" onClick={() => { dispatch({ type: 'review', current: direction, keepDraft: false }); setError(null); }}>Use current</button>
            <button type="button" className="direction-text-button" onClick={() => { dispatch({ type: 'review', current: direction, keepDraft: true }); setError(null); }}>Keep my draft</button>
          </div>
        </> : <p className="secondary">Retrieving the current direction…</p>}
      </div>}
      {error && <p className="inline-error" role="alert">{error}</p>}
      <div className="direction-editor-actions"><button className="outline-button" type="submit" disabled={busy !== null || conflict || tooLong}>{busy === 'save' ? 'Saving…' : busy === 'clear' ? 'Clearing…' : 'Save'}</button><button type="button" className="direction-text-button" onClick={cancel} disabled={busy !== null}>Cancel</button></div>
    </form> : <>
      {direction.text ? <div className="direction-copy" tabIndex={0} aria-label="Continuing direction">{direction.text}</div> : <p className="empty-text">No direction set.</p>}
      {direction.text && <button className="direction-text-button direction-clear" onClick={() => void save('', direction.version, true)} disabled={busy !== null}>Clear</button>}
      {error && <p className="inline-error" role="alert">{error}</p>}
    </>}
    <p className="direction-status" role="status">{status}</p>
  </section>;
}
