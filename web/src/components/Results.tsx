// Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../api';
import { useLanguage } from '../i18n';
import type { Artifact, Bootstrap, DirectionReply, PageSummary, WorkResult } from '../types';
import { Dialog } from './Dialog';
import { Icon } from './Icon';
import { PageArtifacts } from './PageArtifacts';
import type { Navigate } from './SessionLink';
import '../results.css';

type Filter = 'all' | 'replies' | 'files';
type Entry = { key: string; page: PageSummary; date: string } & (
  { reply: DirectionReply; file?: never } | { file: Artifact; reply?: never }
);
export type Selection = { pageId: string; reply: DirectionReply };
// Only the choices made in this tab survive a detour to the source. A new
// workspace or service gets a new shelf. Never cache file contents here.
export type ShelfState = {
  picks: Selection[]; query: string; batch: number; filter?: Filter; returnTo?: string;
};
export type ShelfProps = {
  shelf: ShelfState; workspace: Bootstrap; navigate: Navigate; stale: boolean;
  gather: (picks: Selection[]) => string;
  attach: (file: Artifact, reader: AbortSignal) => Promise<void>;
};

const groupSize = 8;
function entriesOf(rows: WorkResult[], pages: PageSummary[]) {
  const byPage = new Map(pages.map(p => [p.id, p]));
  const entries: Entry[] = [];
  for (const row of rows) {
    const page = byPage.get(row.pageId);
    if (!page) continue;
    const reply = row.reply;
    if (reply) entries.push({page, reply, key: 'reply/' + page.id + '/' + reply.messageId, date: reply.createdAt});
    for (const file of row.artifacts) {
      if (file.pageId !== page.id) continue;
      entries.push({page, file, key: 'file/' + page.id + '/' + file.id, date: file.createdAt});
    }
  }
  return entries.sort((a,b) => b.date.localeCompare(a.date));
}

// An explicit reader owns only this version. Its lifetime also bounds a
// pending "add to draft" even if the person returns to the same row later.
function Reader({ entry, open, attach, workspace, stale, selected, toggle, full }: {
  workspace: Bootstrap;
  entry: Entry; open: () => void; attach: ShelfProps['attach']; stale: boolean;
  selected: boolean; toggle: () => void; full: boolean;
}) {
  const { t, locale, pageTitle } = useLanguage();
  const { page, date, file, reply } = entry;
  const visit = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    const controller = new AbortController();
    visit.current = controller;
    return () => controller.abort();
  }, []);
  return <article className="reading-page">
    <header>
      <small>{t(file ? 'room.file' : 'room.reply')}<span> · </span>
        <time dateTime={date}>{new Date(date).toLocaleString(locale, {month:'short', day:'numeric', hour:'numeric', minute:'2-digit'})}</time>
      </small>
      <h2>{file?.path ?? pageTitle(page)}</h2>
      <button className="reading-source" onClick={open}>
        <Icon name={file ? 'page' : 'link'} size={16}/>
        {file ? pageTitle(page) : t('dir.read')} ↗
      </button>
    </header>
    {reply ? <>
      <p className="reading-text">{reply.text}{reply.longer && '…'}</p>
      {page.kind === 'work' && <button className="secondary-button reading-pick" aria-pressed={selected}
        disabled={stale || (!selected && full)} onClick={toggle}>
        <Icon name={selected ? 'check' : 'plus'} size={17}/>{t(selected ? 'room.unpick' : 'room.addExcerpt')}
      </button>}
    </> : <PageArtifacts view={{ page, artifacts:[file], artifactsTruncated:false }} inspect={file} identity={workspace}
      onUseInHome={!stale && page.kind === 'work' ? item => attach(item, visit.current!.signal) : undefined} />}
  </article>;
}

export function Results({ shelf, workspace, navigate, gather, attach, stale }: ShelfProps) {
  const { t, locale, pageTitle, errorText } = useLanguage();
  const title = useRef<HTMLHeadingElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState<Filter>(shelf.filter ?? 'all');
  const [query, search] = useState(shelf.query);
  const [selected, setSelected] = useState(shelf.picks);
  const [focused, focus] = useState(shelf.returnTo);
  const [phone, setPhone] = useState(() => matchMedia('(max-width: 840px)').matches);
  const [reading, setReading] = useState(false);
  const [problem, fail] = useState('');
  const [loadError, setLoadError] = useState('');
  const [rows, setRows] = useState<WorkResult[]>([]);
  const [busy, loading] = useState(true);
  const request = useRef<AbortController | null>(null);
  const byTime = () => [...workspace.pages].sort((a,b) =>
    b.updatedAt.localeCompare(a.updatedAt) || a.id.localeCompare(b.id));
  const [pages, setPages] = useState(byTime);
  const entries = entriesOf(rows, pages);
  const latestFile = new Map<string, string>();
  for (const item of entries) {
    if (item.file && !latestFile.has(item.file.path)) latestFile.set(item.file.path, item.file.id);
  }
  const term = query.trim().toLocaleLowerCase(locale);
  const matches = entries.filter(item => !term || [pageTitle(item.page), item.file?.path, item.reply?.text]
    .some(s => s?.toLocaleLowerCase(locale).includes(term)));
  const visible = matches.filter(item => filter === 'all' || (filter === 'files' ? item.file : item.reply));
  const active = visible.find(item => item.key === focused)
    ?? (!phone ? visible.find(item => item.reply) : undefined);
  const count = matches.filter(item => item.file).length;
  const counts = { all: matches.length, replies: matches.length - count, files: count };

  const load = async (snapshot: PageSummary[], previous: WorkResult[], batches = 1, older?: WorkResult) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    loading(true);
    setLoadError('');
    try {
      if (older?.artifactsNextCursor) {
        const next = await api.artifacts(older.pageId, older.artifactsNextCursor, workspace, signal);
        if (signal.aborted || next.pageId !== older.pageId) return;
        const seen = new Set(older.artifacts.map(a => a.id));
        setRows(previous.map(row => row !== older ? row : { ...row,
          artifacts: [...row.artifacts, ...next.artifacts.filter(a => !seen.has(a.id))],
          artifactsTruncated: next.truncated, artifactsNextCursor: next.nextCursor }));
        return;
      }
      let loaded = previous;
      for (let i = 0; i < batches && loaded.length < snapshot.length; i++) {
        const ids = snapshot.slice(loaded.length, loaded.length + groupSize).map(p => p.id);
        const incoming = await api.workResults(ids, workspace, signal);
        if (signal.aborted) return;
        if (ids.length !== incoming.length || incoming.some((row, i) => row.pageId !== ids[i])) {
          throw new Error(t('dir.stale'));
        }
        loaded = [...loaded, ...incoming];
        setRows(loaded);
        shelf.batch = Math.ceil(loaded.length / groupSize);
      }
    } catch (e) {
      if (!signal.aborted) setLoadError(errorText(e));
    } finally {
      if (!signal.aborted) loading(false);
    }
  };

  useEffect(() => {
    title.current?.focus({preventScroll:true});
    const size = matchMedia('(max-width: 840px)');
    const resize = () => { setPhone(size.matches); setReading(false); };
    size.addEventListener('change', resize);
    void load(pages, [], shelf.batch || 1);
    return () => {
      request.current?.abort();
      size.removeEventListener('change', resize);
    };
  }, []);
  useEffect(() => {
    if (busy || !shelf.returnTo) return;
    const button = list.current?.querySelector<HTMLButtonElement>('[data-result="' + CSS.escape(shelf.returnTo) + '"]');
    button?.focus({ preventScroll:true });
    button?.scrollIntoView({block:'nearest'});
    shelf.returnTo = undefined;
  }, [busy, shelf]);
  const choose = (next: Selection[]) => {
    setSelected(next);
    shelf.picks = next;
    fail('');
  };
  const picked = (item: Entry) => selected.some(s =>
    s.pageId === item.page.id && s.reply.messageId === item.reply?.messageId);
  const toggle = (item: Entry) => {
    if (!item.reply || stale || item.page.kind === 'home') return;
    const rest = selected.filter(s => s.pageId !== item.page.id);
    if (picked(item)) choose(rest);
    else if (rest.length < 4) choose([...rest, {pageId:item.page.id, reply:item.reply}]);
  };
  const open = (item: Entry) => {
    shelf.returnTo = item.key;
    navigate(item.page.id, undefined, item.reply?.messageId);
  };
  const preview = active && <Reader key={active.key} entry={active} workspace={workspace} stale={stale} attach={attach}
    full={selected.length >= 4} selected={picked(active)} open={() => open(active)}
    toggle={() => { toggle(active); setReading(false); }}/>;
  return <main className="results">
    <header className="results-header">
      <h1 ref={title} tabIndex={-1}>{t('room.resultsTitle')}</h1>
      <p>{t('room.resultsIntro')}</p>
    </header>
    {stale && <p role="alert">{t('dir.stale')}</p>}
    <div className="reading-layout">
      <div className="result-index">
        <div className="room-tools">
          <label><Icon name="search" size={17}/><input type="search" value={query}
            placeholder={t('room.searchResults')} aria-label={t('room.searchResults')}
            onChange={e => { shelf.query = e.target.value; search(e.target.value); }}/></label>
          <button className="refresh-results" title={t('room.refresh')} aria-label={t('room.refresh')} disabled={busy}
            onClick={() => {
              const snapshot = byTime();
              setPages(snapshot); setRows([]); focus(undefined);
              void load(snapshot, [], shelf.batch || 1);
            }}><Icon name="refresh" size={18}/></button>
        </div>
        <div className="room-filters">{(['all','replies','files'] as const).map(mode =>
          <button key={mode} aria-pressed={filter === mode} onClick={() => {
            setFilter(mode); shelf.filter = mode;
            if (list.current) list.current.scrollTop = 0;
          }}>{t(`room.${mode}`)} <span>{counts[mode]}</span></button>)}
        </div>
        {rows.length < pages.length && !busy && <button className="more-results" onClick={() => void load(pages, rows)}>
          {t('room.loadPages')} · {rows.length}/{pages.length}
        </button>}
        <div className="result-list" ref={list}>
          {visible.map(item => {
            const {page, file, date, reply, key} = item;
            const chosen = picked(item);
            const current = active?.key === key;
            return <div className={'result-sheet' + (current ? ' is-current' : '')} key={key}>
              <button className="result-open" data-result={key} aria-current={current || undefined}
                onClick={() => { focus(key); setReading(phone); }}>
                <span className={'item-symbol' + (file ? ' is-file' : '')}><Icon name={file ? 'page' : 'chat'} size={18}/></span>
                <span className="item-summary">
                  <strong>{file?.path ?? pageTitle(page)}</strong>
                  <span>{file ? pageTitle(page) : reply?.text}</span>
                  <small><time dateTime={date}>{new Date(date).toLocaleString(locale,
                    {month:'short', day:'numeric', hour:'numeric', minute:'2-digit'})}</time>
                    {file && ' · ' + (file.undone ? t('artifacts.undone')
                      : latestFile.get(file.path) !== file.id ? t('room.earlier') : file.sha256.slice(0,8))}</small>
                </span>
              </button>
              {reply && page.kind === 'work' && <label className="pick-box" title={t('room.pick')}>
                <input type="checkbox" checked={chosen} aria-label={t('room.pick')} aria-description={pageTitle(page)}
                  disabled={stale || (!chosen && selected.length >= 4)} onChange={() => toggle(item)} />
              </label>}
            </div>;
          })}
          {!visible.length && !busy && !loadError && <p className="result-empty" role="status">
            {t(term ? 'room.noHits' : filter === 'files' ? 'room.noFiles' : 'room.noResults')}
          </p>}
          {loadError && <p role="alert">{loadError}</p>}
          {busy && <p role="status">{t('app.checkingUpdates')}</p>}
          {filter !== 'replies' && rows.map(row => {
            const owner = pages.find(p => p.id === row.pageId);
            return row.artifactsNextCursor && owner ? <button key={row.pageId} className="more-results" disabled={busy}
              onClick={() => void load(pages, rows, 1, row)}>{t('artifacts.showEarlier')} · {pageTitle(owner)}</button>
              : row.artifactsTruncated ? <p key={row.pageId}>{t('artifacts.more')}</p> : null;
          })}
        </div>
      </div>
      {phone ? reading && preview && <Dialog title={t('room.preview')} onClose={() => setReading(false)}
        className="result-dialog">{preview}</Dialog>
        : <section key={active?.key} className="reading-pane" aria-label={t('room.preview')}>
          {preview || <div className="reading-blank"><Icon name="books" size={30}/><p>
            {t(visible.length ? 'room.chooseFile' : 'room.latest')}</p></div>}
        </section>}
    </div>
    {selected.length > 0 && <div className="gather">
      <div><strong aria-live="polite">{t('room.selected')} · {selected.length}/4</strong>
        <small>{t('room.draftHint')}</small>
        {selected.map(s => {
          const page = pages.find(p => p.id === s.pageId);
          const name = page ? pageTitle(page) : s.pageId;
          return <button key={s.pageId} title={s.reply.text} aria-label={t('room.remove', {name})}
            onClick={() => choose(selected.filter(item => item !== s))}>{name} ×</button>;
        })}
      </div>
      <button className="primary-button" disabled={stale} onClick={() => {
        const message = gather(selected);
        if (message) fail(message);
        else shelf.picks = [];
      }}>{t('room.gather')}</button>
      {problem && <p role="alert">{problem}</p>}
    </div>}
  </main>;
}
