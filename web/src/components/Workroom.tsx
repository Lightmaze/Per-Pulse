// Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import { useEffect, useRef, useState } from 'react';
import { useLanguage } from '../i18n';
import type { Direction, PageSummary } from '../types';
import { Comparison, draftFor, type Edit } from './DirectionDesk';
import { Results, type ShelfProps } from './Results';
export type { Selection, ShelfState } from './Results';
import { Icon } from './Icon';

export type Surface = 'chat' | 'overview' | 'results';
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

type RoomProps = ShelfProps & {
  surface: 'overview' | 'results';
  edit: (draft: Edit) => void; create: () => void;
};

export function Workroom(props: RoomProps) {
  const { workspace, surface, edit, navigate, stale, create } = props;
  const { t, locale, pageTitle } = useLanguage();
  const [query, search] = useState('');
  const [compare, comparing] = useState<Direction>();
  const [filter, setFilter] = useState<'all' | 'needs' | 'working'>('all');
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { title.current?.focus({preventScroll:true}); }, [surface]);
  if (surface === 'results') return <Results {...props}/>;
  const matching = workspace.pages.filter(p => pageTitle(p).toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const pages = matching.filter(p => filter === 'all' || (filter === 'needs' ? needs(p) : running(p)))
    .sort((a, b) => priority(a) - priority(b)
      || b.updatedAt.localeCompare(a.updatedAt) || a.id.localeCompare(b.id));
  const active = workspace.directions?.filter(head => head.pageIds.length) ?? [];
  return <main className="workroom">
    <div className="room-page">
      <header className="room-heading">
        <div className="room-date">{new Date().toLocaleDateString(locale, {weekday:'long', month:'long', day:'numeric'})}</div>
        <h1 ref={title} tabIndex={-1}>{t('room.overviewTitle')}</h1>
        <p>{t('room.overviewIntro')}</p>
      </header>
      {stale && <p role="alert">{t('dir.stale')}</p>}
      <div className="room-tools">
        <label><Icon name="search" size={17}/><input type="search" value={query}
          onChange={e => search(e.target.value)} placeholder={t('room.find')} aria-label={t('room.find')}/></label>
        <button onClick={create} className="primary-button"><Icon name="plus" size={17}/>{t('room.new')}</button>
      </div>
      <div className="room-grid">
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
      </div>
    </div>
  </main>;
}
