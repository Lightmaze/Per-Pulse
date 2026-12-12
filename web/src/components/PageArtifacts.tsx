import { useEffect, useRef, useState } from 'react';
import { api, ApiError, invalidatedFile } from '../api';
import { useLanguage, type Translate } from '../i18n';
import type { Artifact, ArtifactRead, PageView, WorkspaceFileIdentity } from '../types';
import { TextDocument } from './TextDocument';

function unavailableReason(reason: string | null, t: Translate): string {
  if (reason === 'file_too_large') return t('artifacts.tooLarge');
  if (reason === 'text_files_only') return t('artifacts.nonText');
  if (reason === 'credential_content_blocked') return t('artifacts.sensitive');
  if (reason === 'file_changed_retry') return t('artifacts.retry');
  if (reason === 'artifact_undone') return t('artifacts.undone');
  return t('artifacts.missing');
}

export function PageArtifacts({ view, inspect, identity, onUseInHome, onUseInWork, onCreateWork, onChanged }: { view: Pick<PageView, 'page' | 'artifacts' | 'artifactsTruncated'> & {
    artifactsNextCursor?: string | null; provider?: PageView['provider'];
  }; inspect?: Artifact; identity?: WorkspaceFileIdentity; onUseInHome?: (artifact: Artifact) => Promise<void>; onUseInWork?: (artifact: Artifact) => void; onCreateWork?: (artifact: Artifact) => void; onChanged?: () => Promise<unknown> }) {
  const { t, errorText } = useLanguage();
  const [opened, setOpened] = useState<string | null>(null);
  const openedArtifact = useRef<string | null>(null);
  const [result, setResult] = useState<ArtifactRead | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [downloadState, setDownloadState] = useState<'ready' | 'loading' | 'started'>('ready');
  const [carrying, setCarrying] = useState(false);
  const carryingRequest = useRef(false);
  const [undoing, setUndoing] = useState<string | null>(null);
  const [undoError, setUndoError] = useState<{ id: string; problem: unknown } | null>(null);
  const undoRequest = useRef(false);
  // A committed native Undo is final for this action ID. Keep its receipt
  // visible even if a later page observation is delayed or older.
  const [confirmedUndone, setConfirmedUndone] = useState<Set<string>>(() => new Set());
  const downloadRequest = useRef<AbortController | null>(null);
  const requestId = useRef(0);
  // The recent page stays cheap; older file results are loaded on demand from
  // the same page-scoped Kernel history, not from a new artifacts database.
  const [older, setOlder] = useState<Artifact[]>([]);
  const [olderCursor, setOlderCursor] = useState<string | null | undefined>(undefined);
  const [olderLoading, setOlderLoading] = useState(false);
  const [olderError, setOlderError] = useState<unknown>(null);
  const olderInFlight = useRef(false);
  const olderEpoch = useRef(0);
  const headId = view.artifacts?.[0]?.id ?? null;
  useEffect(() => {
    olderEpoch.current++;
    setOlder([]);
    setOlderCursor(undefined);
    setOlderLoading(false);
    setOlderError(null);
    olderInFlight.current = false;
  }, [headId]);
  useEffect(() => () => {
    requestId.current++;
    olderEpoch.current++;
    downloadRequest.current?.abort();
  }, []);
  const seen = new Set<string>();
  const visibleArtifacts = [...(view.artifacts ?? []), ...older].filter(artifact => {
    if (seen.has(artifact.id)) return false;
    seen.add(artifact.id);
    return true;
  }).map(artifact => confirmedUndone.has(artifact.id) && !artifact.undone
    ? { ...artifact, undone: true } : artifact);
  const nextCursor = olderCursor === undefined ? (view.artifactsNextCursor ?? null) : olderCursor;
  const loadEarlier = async () => {
    if (!nextCursor || olderInFlight.current) return;
    const epoch = olderEpoch.current;
    olderInFlight.current = true;
    setOlderLoading(true);
    setOlderError(null);
    try {
      const next = await api.artifacts(view.page.id, nextCursor);
      if (epoch !== olderEpoch.current) return;
      setOlder(current => {
        const ids = new Set([...view.artifacts, ...current].map(item => item.id));
        return [...current, ...next.artifacts.filter(item => !ids.has(item.id))];
      });
      setOlderCursor(next.nextCursor);
    } catch (problem) {
      if (epoch === olderEpoch.current) setOlderError(problem);
    } finally {
      if (epoch === olderEpoch.current) {
        olderInFlight.current = false;
        setOlderLoading(false);
      }
    }
  };

  const closePreview = () => {
    requestId.current++;
    downloadRequest.current?.abort(); downloadRequest.current = null;
    openedArtifact.current = null;
    setOpened(null); setResult(null); setLoading(false); setError(null);
    setDownloadState('ready');
  };

  const read = async (artifact: Artifact, refresh = false) => {
    if (openedArtifact.current === artifact.id && !refresh) { closePreview(); return; }
    const current = ++requestId.current;
    downloadRequest.current?.abort(); downloadRequest.current = null;
    setDownloadState('ready');
    openedArtifact.current = artifact.id;
    setOpened(artifact.id); setResult(null); setLoading(true); setError('');
    try {
      const next = await api.artifact(view.page.id, artifact.id, identity);
      if (next.pageId !== artifact.pageId || next.artifact.id !== artifact.id
          || next.artifact.sha256 !== artifact.sha256 || next.artifact.path !== artifact.path) {
        throw new Error(t('library.referenceUnconfirmed'));
      }
      if (current === requestId.current) setResult(next);
    } catch (problem) {
      if (current === requestId.current) setError(problem);
    } finally { if (current === requestId.current) setLoading(false); }
  };

  const download = async (artifact: Artifact) => {
    if (downloadRequest.current) return;
    const controller = new AbortController();
    downloadRequest.current = controller; setDownloadState('loading'); setError(null);
    try {
      const file = await api.downloadArtifact(view.page.id, artifact, controller.signal, identity);
      // Leaving this page, closing the preview or opening another result
      // cancels a pending download before any browser-side file action.
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(file.blob);
      const anchor = document.createElement('a');
      anchor.href = url; anchor.download = file.filename;
      document.body.append(anchor); anchor.click(); anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      setDownloadState('started');
    } catch (problem) {
      if (!controller.signal.aborted) {
        // A definitive version failure invalidates the displayed file and all
        // of its handoff actions. A transport or integrity failure can retry.
        if (invalidatedFile(problem)) setResult(null);
        setError(problem); setDownloadState('ready');
      }
    } finally { if (downloadRequest.current === controller) downloadRequest.current = null; }
  };

  const useInHome = async (artifact: Artifact) => {
    if (!onUseInHome || carryingRequest.current) return;
    const current = requestId.current;
    carryingRequest.current = true; setCarrying(true); setError(null);
    try {
      await onUseInHome(artifact);
    } catch (problem) {
      if (current === requestId.current) {
        if (invalidatedFile(problem)) {
          setResult(null); setDownloadState('ready');
        }
        setError(problem);
      }
    } finally {
      carryingRequest.current = false; setCarrying(false);
    }
  };

  const undo = async (artifact: Artifact) => {
    if (undoRequest.current) return;
    undoRequest.current = true; setUndoing(artifact.id); setUndoError(null);
    try {
      const receipt = await api.undoArtifact(view.page.id, artifact.id);
      if (receipt.artifact.undone) {
        setConfirmedUndone(current => new Set(current).add(receipt.artifact.id));
      }
      // The person may have opened another result while Undo was pending.
      // Close and cancel only the preview of the effect that was undone.
      if (openedArtifact.current === artifact.id) closePreview();
    } catch (problem) {
      setUndoError({ id: artifact.id, problem });
      return;
    } finally {
      undoRequest.current = false; setUndoing(null);
    }
    // Reconcile the rest of the page independently of the completed effect.
    // The workspace observer also refreshes and surfaces observation errors.
    void onChanged?.().catch(() => {});
  };
  const undoErrorText = (problem: unknown) =>
    problem instanceof ApiError && problem.code === 'artifact_version_changed' ? t('artifacts.undoChanged') : errorText(problem);
  const canUndo = Boolean(view.provider?.workspaceActions);

  // The Results reader is keyed to an explicitly opened version. Reuse
  // the same preview, transfer verification and recovery as the source page.
  useEffect(() => {
    if (inspect) void read(inspect, true);
  }, [inspect?.pageId, inspect?.id, inspect?.sha256]);
  const preview = (artifact: Artifact) => <div className="artifact-preview">
        {loading ? <p role="status">{t('artifacts.reading')}</p> : null}
        {error ? <p role="alert">{errorText(error)}</p> : null}
        {result?.state === 'current' ? <>
          <TextDocument key={artifact.id} path={artifact.path} content={result.content ?? ''} truncated={result.truncated} />
          {result.truncated ? <p>{t('artifacts.limited')}</p> : null}
          {result.redacted ? <p>{t('artifacts.redacted')}</p> : null}
          <p className="artifact-provenance">{inspect ? t('room.checked', { digest: artifact.sha256.slice(0,8) })
            : t('artifacts.provenance', { time: new Date(artifact.createdAt).toLocaleString() })}</p>
          {result.downloadable ? <div className="artifact-actions">
            <button type="button" className="secondary-button" disabled={downloadState === 'loading' || carrying} onClick={() => void download(artifact)}>{t(downloadState === 'loading' ? 'artifacts.downloading' : 'artifacts.download')}</button>
            {onUseInHome && view.page.kind === 'work' ? <button type="button" className="secondary-button" disabled={carrying || downloadState === 'loading'} onClick={() => void useInHome(artifact)}>{t(carrying ? 'library.artifactToHomeBusy' : 'library.artifactToHome')}</button> : null}
            {onUseInWork ? <button type="button" className="secondary-button" disabled={carrying || downloadState === 'loading'} onClick={() => onUseInWork(artifact)}>{t('library.artifactToWork')}</button> : null}
            {onCreateWork ? <button type="button" className="secondary-button" disabled={carrying || downloadState === 'loading'} onClick={() => onCreateWork(artifact)}>{t('library.artifactToNewWork')}</button> : null}
            {downloadState === 'started' ? <span role="status">{t('artifacts.downloadStarted')}</span> : null}
          </div> : null}
          {!result.downloadable && !result.redacted ? <p className="artifact-intro">{t('artifacts.originalUnavailable')}</p> : null}
          {onUseInHome && view.page.kind === 'work' && result.downloadable ? <p className="artifact-intro">{t('library.artifactToHomeHint')}</p> : null}
          {onUseInWork && result.downloadable ? <p className="artifact-intro">{t('library.artifactToWorkHint')}</p> : null}
        </> : result?.state === 'changed' ? <p role="status">{t('artifacts.changed')}</p> : result ? <p role="status">{unavailableReason(result.reason, t)}</p> : null}
        {!loading ? <button type="button" className="text-button" onClick={() => void read(artifact, true)}>{t('artifacts.refresh')}</button> : null}
      </div>;
  if (inspect) return preview(inspect);
  if (!view.artifacts?.length && !view.artifactsTruncated) return null;
  return <section className="page-artifacts" aria-label={t('artifacts.title')}>
    <h2>{t('artifacts.title')}</h2>
    <p className="artifact-intro">{t('artifacts.intro')}</p>
    <ul>{visibleArtifacts.map(artifact => <li key={artifact.id}>
      <div className="artifact-row">
        <button className="artifact-open" aria-expanded={opened === artifact.id} onClick={() => read(artifact)}>
          <span id={`artifact-path-${artifact.id}`}>{artifact.path}</span><small>{artifact.undone ? t('artifacts.undone') : t('artifacts.version', { digest: artifact.sha256.slice(0, 8) })}</small>
        </button>
        {!artifact.undone && canUndo ? <button type="button" className="text-button artifact-undo"
          aria-describedby={`artifact-path-${artifact.id}`} disabled={undoing !== null}
          onClick={() => void undo(artifact)}>{t(undoing === artifact.id ? 'artifacts.undoing' : 'artifacts.undo')}</button> : null}
      </div>
      {undoError?.id === artifact.id ? <p className="artifact-undo-error" role="alert">{undoErrorText(undoError.problem)}</p> : null}
      {opened === artifact.id && preview(artifact)}
    </li>)}</ul>
    {nextCursor ? <button type="button" className="text-button" disabled={olderLoading}
      onClick={() => void loadEarlier()}>{t(olderLoading ? 'artifacts.loadingEarlier' : 'artifacts.showEarlier')}</button> : null}
    {olderError ? <p role="alert">{errorText(olderError)}</p> : null}
    {view.artifactsTruncated && !view.artifactsNextCursor
      ? <p className="artifact-intro">{t('artifacts.more')}</p> : null}
  </section>;
}
