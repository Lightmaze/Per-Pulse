// Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { useLanguage } from '../i18n';
import type { Bootstrap, Direction, DirectionReply, PageSummary, WorkResult } from '../types';
import { Comparison, draftFor, type Edit } from './DirectionDesk';
import { PageArtifacts } from './PageArtifacts';
import { Icon } from './Icon';
import type { Navigate } from './SessionLink';

export type Surface = 'chat' | 'overview' | 'results';
export type Selection = { pageId: string; reply: DirectionReply };
export const readSurface = (): Surface => {
  const view = new URLSearchParams(location.search).get('view');
  return view === 'overview' || view === 'results' ? view : 'chat';
};
const needs = (p: PageSummary) => p.status === 'error' || p.status === 'needs_attention';
const running = (p: PageSummary) => p.status === 'working' || p.status === 'queued';
const priority = (p: PageSummary) => needs(p) ? 0 : running(p) ? 1 : 2;

export function Navigation({ surface, go, activity, ready, attention }: {
  surface: Surface; go: (to: Surface) => void; activity: () => void; ready: boolean; attention: boolean;
}) {
  const { t } = useLanguage();
  return <nav className="global-nav" aria-label={t('room.sections')}>
    <span className="rail-mark"><Icon name="pulse" size={31}/></span>
    {(['chat', 'overview', 'results'] as const).map(to =>
      <button key={to} aria-current={to === surface ? 'page' : undefined} disabled={!ready && to !== 'chat'}
        onClick={() => go(to)}>
        <Icon name={to === 'chat' ? 'chat' : to === 'overview' ? 'grid' : 'stack'} size={21}/>
        {t(`room.${to}`)}{to === 'overview' && attention && <span className="rail-attention" />}
      </button>)}
    <button className="pulse-activity-trigger" onClick={activity} disabled={!ready}>
      <Icon name="pulse" size={21}/>{t('pulse.title')}
    </button>
  </nav>;
}

// Volatile view state survives opening an original in this tab. It is
// discarded on workspace/service changes and never enters the transcript.
export type ShelfState = { picks: Selection[]; query: string; batch: number; returnTo?: string };
type RoomProps = {
  shelf: ShelfState;
  workspace: Bootstrap; surface: 'overview' | 'results'; navigate: Navigate;
  edit: (draft: Edit) => void; create: () => void; stale: boolean;
  gather: (picks: Selection[]) => string;
};

function Results({ workspace, shelf, pages, navigate, gather, stale }: RoomProps & { pages: PageSummary[] }) {
  const { t, locale, errorText, pageTitle } = useLanguage();
  const [batch, changeBatch] = useState(shelf.batch);
  const [selected, setSelected] = useState(shelf.picks);
  const select = (next: Selection[]) => {
    shelf.picks = next;
    setSelected(next);
  };
  const showBatch = (next: number) => {
    shelf.batch = next;
    changeBatch(next);
  };
  const [problem, fail] = useState('');
  const [refresh, retry] = useState(0);
  const [data, setData] = useState<{ key: string; rows?: WorkResult[]; error?: string }>();
  const index = Math.min(batch, Math.max(0, Math.ceil(pages.length / 8) - 1));
  const subset = pages.slice(8 * index, 8 * index + 8);
  const ids = JSON.stringify(subset.map(p => p.id));
  const key = ids + '/' + refresh;
  useEffect(() => {
    if (ids === '[]') return;
    const controller = new AbortController();
    const { signal } = controller;
    api.workResults(JSON.parse(ids), workspace, signal).then(rows => {
      if (!signal.aborted) setData({key, rows});
    }).catch(e => { if (!signal.aborted) setData({key, error: errorText(e)}); });
    return () => controller.abort();
  }, [key, workspace.workspaceId, workspace.serviceInstanceId]);
  const current = data?.key === key ? data : undefined;
  const total = pages.length;
  const grid = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!current?.rows || !shelf.returnTo) return;
    const link = grid.current?.querySelector<HTMLButtonElement>(`[data-work="${CSS.escape(shelf.returnTo)}"]`);
    link?.focus({preventScroll:true});
    link?.scrollIntoView({block:'nearest'});
    shelf.returnTo = undefined;
  }, [current, shelf]);
  const open = (pageId: string, messageId?: string) => {
    shelf.returnTo = pageId;
    navigate(pageId, undefined, messageId);
  };
  // The user picks a specific excerpt. Refreshing or moving to another batch
  // must never silently swap in newer text under a checked box.
  return <>
    <div className="shelf-tools">
      <span>{t('room.latest')}</span>
      <button onClick={() => retry(n => n + 1)}>{t('room.refresh')}</button>
      {total > 8 && <><button disabled={!index} onClick={() => showBatch(index - 1)}>← {t('room.prev')}</button>
        <span>{index + 1} / {Math.ceil(total / 8)}</span>
        <button disabled={(index + 1) * 8 >= total} onClick={() => showBatch(index + 1)}>{t('room.next')} →</button></>}
    </div>
    {total === 0 ? <p>{t('room.noMatch')}</p>
      : current?.error ? <p role="alert">{current.error}</p>
      : !current?.rows ? <p role="status">{t('app.checkingUpdates')}</p>
      : <div className="result-grid" ref={grid}>{current.rows.map(row => {
        const page = subset.find(p => p.id === row.pageId);
        if (!page) return null;
        const reply = row.reply;
        const chosen = selected.some(p => p.pageId === page.id && p.reply.messageId === reply?.messageId);
        return <section className="result-sheet" key={page.id}>
          <h2><button data-work={page.id} onClick={() => open(page.id)}>{pageTitle(page)}<Icon name="chevron" size={18}/></button></h2>
          {reply ? <>
            <time>{new Date(reply.createdAt).toLocaleString(locale)}</time>
            <p className="result-excerpt">{reply.text}{reply.longer && '…'}</p>
            <div className="sheet-actions">
              <button onClick={() => open(page.id, reply.messageId)}>{t('dir.read')} ↗</button>
              {page.kind === 'work' && <label>
                <input type="checkbox" disabled={stale || (!chosen && selected.length >= 4)}
                  checked={chosen} onChange={() => {
                    const rest = selected.filter(s => s.pageId !== page.id);
                    select(chosen ? rest : [...rest, {pageId: page.id, reply}]);
                    fail('');
                  }}/>{t('room.pick')}
              </label>}
            </div>
          </> : <p className="result-excerpt">{t('room.noReply')}</p>}
          <PageArtifacts view={{...row, page}}/>
        </section>;
      })}</div>}
    {selected.length > 0 && <div className="gather">
      <div><strong>{t('room.selected')} · {selected.length}/4</strong>
        <small>{t('room.draftHint')}</small>
        {selected.map(s => <button key={s.pageId} onClick={() => { select(selected.filter(item => item !== s)); fail(''); }}>
          {workspace.pages.find(p => p.id === s.pageId)?.title} ×</button>)}
      </div>
      <button className="primary-button" disabled={stale} onClick={() => {
        const problem = gather(selected);
        if (problem) fail(problem);
        else shelf.picks = [];
      }}>{t('room.gather')}</button>
      {problem && <p role="alert">{problem}</p>}
    </div>}
  </>;
}

export function Workroom(props: RoomProps) {
  const { workspace, surface, edit, navigate, stale, create } = props;
  const { t, locale, pageTitle } = useLanguage();
  const [query, search] = useState(surface === 'results' ? props.shelf.query : '');
  const [compare, comparing] = useState<Direction>();
  const [filter, setFilter] = useState<'all' | 'needs' | 'working'>('all');
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { title.current?.focus({preventScroll:true}); }, [surface]);
  const matching = workspace.pages.filter(p => pageTitle(p).toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const pages = matching.filter(p => filter === 'all' || (filter === 'needs' ? needs(p) : running(p)))
    .sort((a, b) => (surface === 'overview' ? priority(a) - priority(b) : 0)
      || b.updatedAt.localeCompare(a.updatedAt) || a.id.localeCompare(b.id));
  const active = workspace.directions?.filter(head => head.pageIds.length) ?? [];
  return <main className="workroom">
    <div className="room-page">
      <header className="room-heading">
        <div className="room-date">{new Date().toLocaleDateString(locale, {weekday:'long', month:'long', day:'numeric'})}</div>
        <h1 ref={title} tabIndex={-1}>{t(surface === 'overview' ? 'room.overviewTitle' : 'room.resultsTitle')}</h1>
        <p>{t(surface === 'overview' ? 'room.overviewIntro' : 'room.resultsIntro')}</p>
      </header>
      {stale && <p role="alert">{t('dir.stale')}</p>}
      <div className="room-tools">
        <label><Icon name="search" size={17}/><input type="search" value={query}
          onChange={e => {
            if (surface === 'results') props.shelf.query = e.target.value;
            search(e.target.value);
          }} placeholder={t('room.find')} aria-label={t('room.find')}/></label>
        {surface === 'overview' && <button onClick={create} className="primary-button"><Icon name="plus" size={17}/>{t('room.new')}</button>}
      </div>
      {surface === 'results' ? <Results {...props} pages={pages}/> : <div className="room-grid">
        <section className="room-index">
          <div className="room-filters">{(['all', 'needs', 'working'] as const).map(mode =>
            <button key={mode} aria-pressed={filter === mode} onClick={() => setFilter(mode)}>
              {t(mode === 'all' ? 'room.all' : mode === 'needs' ? 'dir.needs' : 'dir.working')}
              <span>{mode === 'all' ? matching.length : matching.filter(mode === 'needs' ? needs : running).length}</span>
            </button>)}</div>
          {pages.length === 0 && <p>{t('room.noMatch')}</p>}
          {pages.map(p => {
            const head = active.find(d => d.pageIds.includes(p.id));
            return <button className="room-row" key={p.id} onClick={() => navigate(p.id)}>
              <Icon name={p.id === 'home' ? 'home' : 'page'}/>
              <span><strong>{pageTitle(p)}</strong><small>{head ? 'v' + head.version + ' · ' + head.text
                : p.description || new Date(p.updatedAt).toLocaleString(locale)}</small></span>
              <span className={'room-state state-' + p.status}>{t(stale ? 'room.offline' : p.status === 'error' ? 'dir.error'
                : needs(p) ? 'dir.needs' : p.status === 'queued' ? 'room.queued' : running(p) ? 'dir.working' : 'room.open')}</span>
              <Icon name="chevron" size={16}/>
            </button>;
          })}
        </section>
        <aside className="room-decisions">
          <h2>{t('room.shared')}</h2>
          {!active.length && <><p>{t('dir.empty')}</p>
            <button disabled={stale} onClick={() => edit(draftFor(workspace, 'home'))}>+ {t('dir.new')}</button></>}
          {active.map(d => <section key={d.id}>
            <small>v{d.version} · {d.pageIds.map(id => workspace.pages.find(p => p.id === id)).map(p => p && pageTitle(p)).join(' · ')}</small>
            <p>{d.text}</p>
            <button onClick={() => comparing(d)}>{t('dir.compare')}</button>
            <button disabled={stale} onClick={() => edit({base:d, pageIds:d.pageIds, text:d.text, source:null})}>{t('dir.edit')}</button>
          </section>)}
          {compare && <Comparison head={compare} workspace={workspace} navigate={navigate} close={() => comparing(undefined)}/>}
        </aside>
      </div>}
    </div>
  </main>;
}
