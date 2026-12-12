import { useEffect, useRef, useState } from 'react';
import { api, ApiError, invalidatedFile } from '../api';
import { useLanguage } from '../i18n';
import type { Artifact, ArtifactRead, Message } from '../types';
import { SessionLink, type Navigate } from './SessionLink';
import { TextDocument } from './TextDocument';

type ReportedArtifactSource = NonNullable<Message['reportedArtifact']>;

/** Read an actual Work file only through its original scoped Kernel receipt. */
export function ReportedArtifact({ source, homeMessageId, navigate, origin = 'result', onUseInHome }: {
  source: ReportedArtifactSource; homeMessageId: string; navigate: Navigate; origin?: 'result' | 'input';
  onUseInHome?: (artifact: Artifact) => Promise<void>;
}) {
  const { t, errorText } = useLanguage();
  const [opened, setOpened] = useState(false);
  const [loading, setLoading] = useState(false);
  const [read, setRead] = useState<ArtifactRead | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [downloadState, setDownloadState] = useState<'ready' | 'loading' | 'started'>('ready');
  const downloadRequest = useRef<AbortController | null>(null);
  const request = useRef(0);
  const carryingRequest = useRef(false);
  const [carrying, setCarrying] = useState(false);
  useEffect(() => () => { request.current++; downloadRequest.current?.abort(); }, []);

  const open = async (refresh = false) => {
    downloadRequest.current?.abort(); downloadRequest.current = null;
    setDownloadState('ready');
    if (opened && !refresh) { request.current++; setOpened(false); setRead(null); setLoading(false); setError(null); return; }
    const id = ++request.current;
    setOpened(true); setLoading(true); setRead(null); setError(null);
    try {
      const value = await api.artifact(source.pageId, source.artifactId);
      if (value.pageId !== source.pageId || value.artifact.id !== source.artifactId
          || value.artifact.sha256 !== source.sha256 || value.artifact.path !== source.path) {
        throw new Error('The recorded file result no longer matches its original Work.');
      }
      if (request.current === id) setRead(value);
    } catch (problem) {
      if (request.current === id) setError(problem);
    } finally {
      if (request.current === id) setLoading(false);
    }
  };

  const download = async () => {
    // The preview belongs to the exact producing Work. Download rechecks that
    // same original action and digest in the native file endpoint.
    if (downloadRequest.current || read?.state !== 'current' || !read.downloadable) return;
    const controller = new AbortController();
    downloadRequest.current = controller;
    setDownloadState('loading'); setError(null);
    try {
      const file = await api.downloadArtifact(source.pageId, read.artifact, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(file.blob);
      const anchor = document.createElement('a');
      anchor.href = url; anchor.download = file.filename;
      document.body.append(anchor); anchor.click(); anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      setDownloadState('started');
    } catch (problem) {
      if (!controller.signal.aborted) {
        // A definitive native version failure withdraws the old preview.
        // An interrupted or unverifiable transfer can retry the same receipt.
        if (invalidatedFile(problem)) setRead(null);
        setError(problem); setDownloadState('ready');
      }
    } finally {
      if (downloadRequest.current === controller) downloadRequest.current = null;
    }
  };

  const useInHome = async () => {
    if (!onUseInHome || carryingRequest.current || read?.state !== 'current' || !read.downloadable) return;
    const id = request.current;
    carryingRequest.current = true; setCarrying(true); setError(null);
    try {
      await onUseInHome(read.artifact);
    } catch (problem) {
      if (request.current === id) {
        if (invalidatedFile(problem) || (problem instanceof ApiError && problem.code === 'material_artifact_unavailable')) setRead(null);
        setError(problem);
      }
    } finally {
      carryingRequest.current = false; setCarrying(false);
    }
  };

  const title = origin === 'input' ? 'artifacts.inputUsed' : 'artifacts.reported';
  return <section className="artifact-preview reported-artifact" aria-label={t(title)}>
    <p><strong>{t(title)}</strong> · <code>{source.path}</code> · {t('artifacts.version', { digest: source.sha256.slice(0, 8) })}</p>
    <div className="artifact-actions">
      <button type="button" className="secondary-button" aria-expanded={opened} onClick={() => void open()}>
        {t(opened ? 'artifacts.closeReported' : 'artifacts.openReported')}
      </button>
      <SessionLink pageId={source.pageId} label={t(origin === 'input' ? 'artifacts.inputWork' : 'artifacts.sourceWork')} origin={{ pageId: 'home', messageId: homeMessageId }} navigate={navigate} />
    </div>
    {opened ? <>
      {loading ? <p role="status">{t('artifacts.reading')}</p> : null}
      {error ? <p role="alert">{errorText(error)}</p> : null}
      {read?.state === 'current' ? <>
        <TextDocument path={source.path} content={read.content ?? ''} truncated={read.truncated} />
        {read.truncated ? <p>{t('artifacts.limited')}</p> : null}
        {read.downloadable ? <div className="artifact-actions">
          <button type="button" className="secondary-button" disabled={downloadState === 'loading'}
            onClick={() => void download()}>{t(downloadState === 'loading' ? 'artifacts.downloading' : 'artifacts.download')}</button>
          {onUseInHome ? <button type="button" className="secondary-button" disabled={carrying}
            onClick={() => void useInHome()}>{t(carrying ? 'library.artifactToHomeBusy' : 'library.artifactToHome')}</button> : null}
          {downloadState === 'started' ? <span role="status">{t('artifacts.downloadStarted')}</span> : null}
        </div> : null}
      </> : read?.state === 'changed' ? <p role="status">{t('artifacts.changed')}</p>
        : read ? <p role="status">{read.reason === 'artifact_undone' ? t('artifacts.undone') : t('artifacts.missing')}</p> : null}
      {!loading && error && !read ? <button type="button" className="text-button" onClick={() => void open(true)}>{t('artifacts.refresh')}</button> : null}
    </> : null}
  </section>;
}
