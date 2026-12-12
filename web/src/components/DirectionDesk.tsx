// Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import { useEffect, useRef, useState } from 'react';
import { api, ApiError } from '../api';
import { useLanguage } from '../i18n';
import { pageHref } from '../storage';
import type { Bootstrap, Direction, DirectionEdit, DirectionResults } from '../types';
import { Dialog } from './Dialog';
import { Icon } from './Icon';
import type { Navigate } from './SessionLink';

export type Edit = { base?: Direction; text: string; source: Direction['source']; pageIds: string[] };
type Props = { workspace: Bootstrap; page: string; navigate: Navigate; close: () => void;
  edit: (draft: Edit) => void; stale: boolean };
const active = (workspace: Bootstrap, page: string) => workspace.directions?.find(d => d.pageIds.includes(page));
export function draftFor(workspace: Bootstrap, page: string, text?: string, messageId?: string): Edit {
  const base = active(workspace, page);
  return { base, text: text ?? base?.text ?? '', pageIds: base?.pageIds ?? [page],
    source: messageId ? { pageId: page, messageId } : null };
}

export function DirectionEditor({ workspace, draft, close, saved, refresh }: {
  workspace: Bootstrap; draft: Edit; close: () => void; saved: () => void; refresh: () => Promise<unknown>;
}) {
  const { t, pageTitle, errorText } = useLanguage();
  const [text, change] = useState(draft.text);
  const [selected, select] = useState(draft.pageIds);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<{ body: DirectionEdit; signature: string } | null>(null);
  const [base, setBase] = useState(draft.base);
  const [conflict, setConflict] = useState(false);
  const { source } = draft;
  const latest = base && workspace.directions?.find(d => d.id === base.id);
  const review = conflict && latest && latest.version !== base?.version ? latest : undefined;
  const choosePages = (head: Direction, ids: string[]) => {
    setBase(head);
    select(ids);
    setConflict(false);
    setError('');
  };
  const taken = (id: string) => {
    const owner = active(workspace, id);
    return !!owner && owner.id !== base?.id;
  };
  const valid = text.trim() && text.trim().length <= 360 &&
    new TextEncoder().encode(JSON.stringify(text.trim())).length <= 1100;
  const data = { id: base?.id ?? null, version: base?.version ?? 0, text: text.trim(), source, pageIds: selected };
  const signature = JSON.stringify(data);
  // Only an identical retry can recover a lost receipt even after ownership
  // changed. Let the transaction distinguish that case from a new edit.
  const retry = request.current?.signature === signature;
  const blocked = busy || !valid || !!review || (!base && !selected.length)
    || (!retry && selected.some(taken));
  const save = async () => {
    if (blocked) return;
    setBusy(true);
    setError('');
    if (signature !== request.current?.signature) {
      request.current = { signature, body: { ...data, requestId: crypto.randomUUID() } };
    }
    try {
      await api.revise(request.current.body, workspace);
      await refresh();
      saved();
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        request.current = null;
        setConflict(true);
        await refresh().catch(() => {});
      }
      setError(errorText(problem));
    } finally { setBusy(false); }
  };
  return <Dialog className="direction-editor" title={t(base ? 'dir.edit' : 'dir.new')} initialFocus="textarea" onClose={() => { if (!busy) close(); }}>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <label htmlFor="direction-text">{t('dir.note')}</label>
      <textarea id="direction-text" value={text} rows={4} disabled={busy} onChange={e => change(e.target.value)} />
      <small>{text.trim() && !valid ? t('dir.tooLong') : source ? t('dir.sourceNote') : t('dir.private')}</small>
      {review && <section className="direction-conflict" role="alert">
        <strong>{t('dir.latest')} · v{review.version}</strong>
        <p>{review.text}</p>
        <small>{review.pageIds.map(id => workspace.pages.find(p => p.id === id))
          .map(p => p && pageTitle(p)).join(' · ') || t('dir.archived')}</small>
        <p>{t('dir.review')}</p>
        <button type="button" className="secondary-button" onClick={() => choosePages(review, review.pageIds)}>{t('dir.latestPages')}</button>
        <button type="button" className="secondary-button" onClick={() => choosePages(review, selected)}>{t('dir.myPages')}</button>
      </section>}
      <fieldset disabled={busy || !!review}>
        <legend>{t('dir.pick')}</legend>
        <div>{workspace.pages.map(p => {
          const claimed = taken(p.id);
          return <label key={p.id}><input type="checkbox" checked={selected.includes(p.id)}
            disabled={!selected.includes(p.id) && (claimed || selected.length >= 64)}
            onChange={e => select(e.target.checked ? [...selected, p.id] : selected.filter(id => id !== p.id))} />
            <span>{pageTitle(p)}</span>{claimed && <small>{t('dir.busy')}</small>}</label>;
        })}</div>
      </fieldset>
      <p>{t(!selected.length && base ? 'dir.none' : 'dir.hint')}</p>
      {selected.length > 0 && <small>{t('dir.running')}</small>}
      {error && !review && <p role="alert" className="error-notice">{error}</p>}
      <button className="primary-button" type="submit" disabled={blocked}>
        {t(busy ? 'dir.saving' : selected.length ? 'dir.save' : 'dir.retire')}
      </button>
    </form>
  </Dialog>;
}

function Revisions({ head, workspace, edit, navigate, stale }: Props & {head: Direction}) {
  const { t, locale, errorText, pageTitle } = useLanguage();
  const [compare, comparing] = useState<Direction>();
  const [rows, setRows] = useState([head]);
  const [problem, failed] = useState('');
  const [loading, wait] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const more = async (before: number) => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    failed(''); wait(true);
    try {
      const next = await api.revisions(head.id, workspace, before, abort.signal);
      if (!abort.signal.aborted) setRows(r => [...r, ...next]);
    } catch (e) {
      if (!abort.signal.aborted) failed(errorText(e));
    } finally { if (!abort.signal.aborted) wait(false); }
  };
  useEffect(() => {
    if (head.version > 1) void more(head.version);
    return () => controller.current?.abort();
  }, [head.id, head.version]);
  const earliest = rows[rows.length - 1].version;
  const title = (id: string) => {
    const p = workspace.pages.find(p => p.id === id);
    return p ? pageTitle(p) : id;
  };
  const download = () => {
    const lines = rows.map(d => [
      '## v' + d.version + ' · ' + d.createdAt,
      d.text, d.pageIds.map(title).join(' · ') || t('dir.archived'),
      d.source ? location.origin + pageHref(d.source.pageId, d.source.messageId) : '',
    ].filter(Boolean).join('\n\n'));
    const url = URL.createObjectURL(new Blob(['# Per Pulse\n\n', lines.join('\n\n')], { type: 'text/markdown;charset=utf-8' }));
    const a = document.createElement('a');
    a.download = 'PerPulse-' + head.id.slice(0, 8) + '-v' + head.version + '.md';
    a.href = url; a.click(); window.setTimeout(() => URL.revokeObjectURL(url), 2000);
  };
  return <section className="revisions">
    {compare && <Comparison head={compare} workspace={workspace} close={() => comparing(undefined)}
      navigate={(id, origin, target) => { comparing(undefined); navigate(id, origin, target); }} />}
    <h3>{t('dir.history')}</h3>
    <ol>{rows.map(d => <li key={d.version}>
      <div><b>v{d.version}</b> <time dateTime={d.createdAt}>{new Date(d.createdAt).toLocaleString(locale, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</time></div>
      {d.version !== head.version && <p>{d.text}</p>}
      <small>{d.pageIds.map(title).join(' · ') || t('dir.archived')}</small>
      <div>{d.pageIds.length > 0 && <button disabled={stale} onClick={() => comparing(d)}>{t('dir.compare')}</button>}
      {d.source && <button onClick={() => navigate(d.source!.pageId, undefined, d.source!.messageId)}>{t('dir.source')} ↗</button>}
      {d.version !== head.version && <button disabled={stale} onClick={() => edit({
        base: head, text: d.text, pageIds: head.pageIds, source: d.source,
      })}>{t('dir.restore')}</button>}</div>
    </li>)}</ol>
    {problem && <p role="alert">{problem}</p>}
    {earliest > 1 ? <button disabled={loading} onClick={() => void more(earliest)}>{t(problem ? 'dir.retry' : 'dir.more')}</button>
      : <button className="brief-download" onClick={download}>↓ {t('dir.export')}</button>}
  </section>;
}

export function DirectionDesk(props: Props) {
  const { workspace, page, edit, navigate, stale } = props;
  const { t, pageTitle } = useLanguage();
  const [chosen, choose] = useState<string>();
  const attached = active(workspace, page);
  const head = workspace.directions?.find(d => d.id === chosen) ?? attached;
  const others = workspace.directions?.filter(d => d.id !== head?.id);
  return <div className="desk-content">
    <div className="desk-heading"><h2>{t('dir.title')}</h2>
      {head && <span>v{head.version}</span>}
      <button className="icon-button" disabled={stale} aria-label={t(head ? 'dir.edit' : 'dir.new')}
        onClick={() => edit(head ? { base: head, text: head.text, source: null, pageIds: head.pageIds } : draftFor(workspace, page))}>
        <Icon name={head ? 'edit' : 'plus'} size={17} />
      </button>
    </div>
    {stale && <p role="status">{t('dir.stale')}</p>}
    {chosen && head && head !== attached && <button onClick={() => choose(undefined)}>← {t('app.back')}</button>}
    {head ? <>
      <p className="direction-statement">{head.text}</p>
      {!attached && <button disabled={stale} onClick={() => edit({ base: head, text: head.text,
        pageIds: [...head.pageIds, page], source: null })}>{t('dir.join')}</button>}
      <section className="linked-pages">
        <h3>{t(head.pageIds.length ? 'dir.linked' : 'dir.archived')}</h3>
        {workspace.pages.filter(p => head.pageIds.includes(p.id)).map(p =>
          <button key={p.id} onClick={() => navigate(p.id)} aria-current={p.id === page ? 'page' : undefined}>
            <Icon name={p.kind === 'home' ? 'home' : 'page'} size={16}/><span>{pageTitle(p)}</span>
            {p.status === 'working' || p.status === 'needs_attention' || p.status === 'error' ?
              <small>{t(p.status === 'working' ? 'dir.working' : p.status === 'error' ? 'dir.error' : 'dir.needs')}</small> : null}
          </button>)}
      </section>
      <Revisions {...props} head={head} key={head.id + head.version} />
    </> : <div className="desk-empty"><p>{t('dir.empty')}</p>
      <button disabled={stale} onClick={() => edit(draftFor(workspace, page))}><Icon name="plus" size={15} /> {t('dir.new')}</button></div>}
    {others?.length ? <section className="other-directions">
      <h3>{t('dir.other')}</h3>
      {others.map(d => <button key={d.id} onClick={() => choose(d.id)}>
        {d.pageIds.length ? '' : t('dir.archived') + ' · '}{d.text}</button>)}
    </section> : null}
  </div>;
}

export function Comparison({ head, workspace, close, navigate }: {
  head: Direction; workspace: Bootstrap; close: () => void; navigate: Navigate;
}) {
  const { t, pageTitle, errorText, locale } = useLanguage();
  const [revision, retry] = useState(0);
  const [results, show] = useState<DirectionResults[]>();
  const [error, fail] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    fail('');
    api.compare(head, workspace, signal).then(value => {
      if (!signal.aborted) show(value);
    }).catch(problem => { if (!signal.aborted) fail(errorText(problem)); });
    return () => controller.abort();
  }, [revision, head.id, head.version, workspace.workspaceId, workspace.serviceInstanceId]);
  return <Dialog className="direction-compare" title={t('dir.compare') + ' · v' + head.version} onClose={close}>
    <p className="compared-decision">{head.text}</p>
    <p>{t('dir.time')}</p>
    {error ? <p role="alert">{error} <button onClick={() => retry(n => n + 1)}>{t('dir.retry')}</button></p>
      : !results ? <p role="status">{t('app.checkingUpdates')}</p>
      : results.map(row => {
        const page = workspace.pages.find(p => p.id === row.pageId);
        return <section key={row.pageId}><h3>{page ? pageTitle(page) : row.pageId}</h3>
          <div className="compare-pair">{(['before', 'after'] as const).map(side => {
            const response = row[side];
            return <div key={side}><h4>{t(side === 'before' ? 'dir.before' : 'dir.after')}</h4>
              {response ? <>
                <time>{new Date(response.createdAt).toLocaleString(locale)}</time>
                <p>{response.text}{response.longer && '…'}</p>
                <button onClick={() => navigate(row.pageId, undefined, response.messageId)}>{t('dir.read')} ↗</button>
              </> : <small>{t('dir.missing')}</small>}
            </div>;
          })}</div></section>;
      })}
  </Dialog>;
}
