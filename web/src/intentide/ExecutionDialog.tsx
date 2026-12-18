import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { describeError, request } from './api';
import { CloseIcon, ExecutionIcon } from './Icons';
import { basename, pythonOutcome } from './format';
import type { Action } from './types';

export function ExecutionDialog({ actionId, onOpenFile, onClose }: { actionId: string; onOpenFile: (path: string) => void; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [action, setAction] = useState<Action | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    request<Action>(`/api/actions/${encodeURIComponent(actionId)}`, { signal: controller.signal })
      .then(next => {
        if (controller.signal.aborted) return;
        if (next.name !== 'run_python') throw new Error('This action is not a Python execution.');
        setAction(next);
      })
      .catch(error => { if (!controller.signal.aborted) setError(describeError(error)); });
    return () => controller.abort();
  }, [actionId, attempt]);

  const path = typeof action?.arguments.path === 'string' ? action.arguments.path : null;
  const result = action?.result;
  const stdout = typeof result?.stdout === 'string' ? result.stdout : '';
  const stderr = typeof result?.stderr === 'string' ? result.stderr : '';
  const termination = typeof result?.termination_reason === 'string' ? result.termination_reason : null;
  const duration = typeof result?.duration_seconds === 'number' && Number.isFinite(result.duration_seconds) ? result.duration_seconds : null;
  const details = [...new Set([result?.error, result?.reason, result?.message]
    .map(value => value == null ? null : typeof value === 'string' ? value : JSON.stringify(value, null, 2))
    .filter((value): value is string => typeof value === 'string' && value.length > 0))];

  return <dialog ref={dialog} className="material-dialog execution-dialog" onCancel={event => { event.preventDefault(); onClose(); }} aria-labelledby="execution-title">
    <header><ExecutionIcon /><div><h2 id="execution-title">{path ? basename(path) : 'Python execution'}</h2><p>{path || 'Execution result'}</p></div><button onClick={onClose} aria-label="Close execution result"><CloseIcon /></button></header>
    <div className="material-body execution-body">
      {error && <div><p className="inline-error" role="alert">{error}</p><button className="outline-button" onClick={() => setAttempt(previous => previous + 1)}>Try again</button></div>}
      {!action && !error && <p className="secondary" role="status">Opening execution result…</p>}
      {action && <>
        <div className="execution-summary"><p className="execution-outcome">{pythonOutcome(action)}</p>
          {termination && <p className="secondary">Termination reason: {termination}</p>}
          {duration !== null && <p className="secondary">Duration: {duration.toFixed(2)} seconds</p>}
          {path && <button className="outline-button" onClick={() => onOpenFile(path)}>Open current file</button>}
        </div>
        {result?.truncated === true && <p className="execution-notice">Captured output was truncated.</p>}
        {details.length > 0 && <section className="execution-output"><h3>Details</h3><pre>{details.join('\n\n')}</pre></section>}
        <section className="execution-output"><h3>Standard output</h3>{stdout ? <pre>{stdout}</pre> : <p className="secondary">No standard output is available.</p>}</section>
        <section className="execution-output"><h3>Standard error</h3>{stderr ? <pre>{stderr}</pre> : <p className="secondary">No standard error is available.</p>}</section>
      </>}
    </div>
  </dialog>;
}
