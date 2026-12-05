import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import { request, describeError } from './api';
import { Arrow, ExecutionIcon, FileIcon } from './Icons';
import { basename, dateLabel, pythonOutcome, timeLabel } from './format';
import type { Action, LifeEvent } from './types';
import { directionEventText } from './directionState';

interface Entry { who: string; text: string; kind: 'voice' | 'moment'; path?: string; executionId?: string; plain?: boolean }
const HISTORY_PAGE_SIZE = 100;

function mergeEvents(...groups: LifeEvent[][]): LifeEvent[] {
  const map = new Map(groups.flat().map(event => [event.seq, event]));
  return [...map.values()].sort((a, b) => a.seq - b.seq);
}

function entryFor(event: LifeEvent): Entry | null {
  const data = event.data;
  if (event.kind === 'human.message') return { who: 'You', text: String(data.text || ''), kind: 'voice' };
  if (event.kind === 'human.direction') return { who: 'You', text: directionEventText(data.text), kind: 'moment', plain: true };
  if (event.kind === 'cycle.completed' && data.text) return { who: 'Intentide', text: String(data.text), kind: 'voice' };
  if (event.kind === 'activity.selected') return { who: 'Activity', text: `Started ${(data.activity as { title?: string } | undefined)?.title || 'a new activity'}.`, kind: 'moment' };
  if (event.kind === 'subject.sleeping') return { who: 'Sleep', text: typeof data.reason === 'string' ? data.reason : 'Settled into sleep.', kind: 'moment' };
  if (event.kind === 'subject.woke') return { who: 'Awake', text: data.cause === 'human.message' ? 'Returned to a new message.' : 'Continued after sleep.', kind: 'moment' };
  if (event.kind.startsWith('control.')) return { who: 'You', text: ({ 'control.pause': 'Paused activity.', 'control.resume': 'Resumed activity.', 'control.stop': 'Stopped activity.' } as Record<string, string>)[event.kind] || event.kind, kind: 'moment' };
  if (event.kind === 'action.updated' && data.status === 'succeeded' && data.name === 'write_file') {
    const path = (data.arguments as { path?: string } | undefined)?.path;
    return typeof path === 'string' ? { who: 'Material', text: 'Saved a file.', path, kind: 'moment' } : null;
  }
  if (event.kind === 'action.updated' && data.name === 'run_python' && (data.status === 'succeeded' || data.status === 'failed' || data.status === 'outcome_unknown')) {
    const path = (data.arguments as { path?: string } | undefined)?.path;
    const outcome = pythonOutcome({ status: data.status, result: data.result as Action['result'] });
    return { who: 'Python', text: typeof path === 'string' ? `${basename(path)}: ${outcome}` : outcome,
      path: typeof path === 'string' ? path : undefined,
      executionId: typeof data.id === 'string' ? data.id : undefined, kind: 'moment', plain: true };
  }
  if (event.kind === 'provider.error') return { who: 'Connection', text: String(data.message || 'The model could not continue.'), kind: 'moment' };
  if (event.kind === 'runtime.error') return { who: 'Paused', text: 'The runtime encountered an error. Your recorded history is retained.', kind: 'moment' };
  return null;
}

export function Journal({ events, onOpen, onOpenExecution }: { events: LifeEvent[]; onOpen: (path: string) => void; onOpenExecution: (id: string) => void }) {
  const [retained, setRetained] = useState<LifeEvent[]>([]);
  const [earlier, setEarlier] = useState<LifeEvent[]>([]);
  const [historyBusy, setHistoryBusy] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyDone, setHistoryDone] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const recent = useRef<LifeEvent[]>([]);
  const historyExpanded = useRef(false);
  const historyRequest = useRef(false);
  const historyScroll = useRef<{ height: number; top: number } | null>(null);
  const merged = useMemo(() => mergeEvents(earlier, retained, events), [earlier, retained, events]);
  useEffect(() => {
    const next = mergeEvents(recent.current, events);
    if (historyExpanded.current && next.length > 3000) {
      // Keep the bridge between explicitly opened history and the moving live
      // window. Otherwise a long-running poll would leave a gap in the journal.
      const leavingRecent = next.slice(0, -3000);
      setEarlier(previous => mergeEvents(previous, leavingRecent));
    }
    recent.current = next.slice(-3000);
    setRetained(recent.current);
  }, [events]);
  const entries = merged.map(event => ({ event, entry: entryFor(event) })).filter(item => item.entry !== null);
  useEffect(() => {
    if (atBottom.current && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [merged.at(-1)?.seq]);
  useLayoutEffect(() => {
    const position = historyScroll.current;
    if (position && scroller.current) {
      scroller.current.scrollTop = position.top + scroller.current.scrollHeight - position.height;
      historyScroll.current = null;
    }
  }, [earlier]);
  async function loadEarlier() {
    const before = merged[0]?.seq;
    if (!before || before <= 1 || historyRequest.current || historyDone) return;
    historyRequest.current = true;
    historyExpanded.current = true;
    atBottom.current = false;
    setHistoryBusy(true); setHistoryError(null);
    try {
      const result = await request<{ events: LifeEvent[] }>(`/api/events?before=${before}&limit=${HISTORY_PAGE_SIZE}`);
      if (scroller.current) historyScroll.current = {
        height: scroller.current.scrollHeight, top: scroller.current.scrollTop,
      };
      setEarlier(previous => mergeEvents(previous, result.events));
      setHistoryDone(result.events.length < HISTORY_PAGE_SIZE || result.events[0]?.seq === 1);
    } catch (error) { setHistoryError(describeError(error)); }
    finally { historyRequest.current = false; setHistoryBusy(false); }
  }
  return <section className="journal-section" aria-labelledby="journal-title">
    <div className="section-heading"><h2 id="journal-title">Life, as it happens</h2><span>{dateLabel(events.at(-1)?.created_at || Date.now() / 1000)}</span></div>
    <div className="journal-scroll" ref={scroller} onScroll={event => { const e = event.currentTarget; atBottom.current = e.scrollHeight - e.scrollTop - e.clientHeight < 80; }} tabIndex={0} aria-label="Life journal">
      {merged[0]?.seq > 1 && !historyDone && <button className="earlier-button" onClick={() => void loadEarlier()} disabled={historyBusy}>{historyBusy ? 'Loading history…' : 'Read earlier history'}</button>}
      {historyError && <p role="alert" className="inline-error">{historyError}</p>}
      {entries.length ? <ol className="journal-list">{entries.map(({ event, entry }) => entry && <li className={`journal-entry ${entry.kind}`} key={event.seq}>
        <span className="journal-dot" aria-hidden="true" />
        <div className="entry-heading"><strong>{entry.who}</strong><time dateTime={new Date(event.created_at * 1000).toISOString()} title={new Date(event.created_at * 1000).toLocaleString()}>{timeLabel(event.created_at)}</time></div>
        <div className="entry-text">{entry.plain ? <p>{entry.text}</p> : <ReactMarkdown>{entry.text}</ReactMarkdown>}</div>
        {entry.executionId ? <button className="journal-file" onClick={() => onOpenExecution(entry.executionId!)}><ExecutionIcon /><span>View execution result</span><Arrow /></button>
          : entry.path && <button className="journal-file" onClick={() => onOpen(entry.path!)}><FileIcon /><span>{basename(entry.path)}</span><Arrow /></button>}
      </li>)}</ol> : <div className="journal-empty"><p>A place for what happens next.</p><span>Messages, discoveries, and changes of direction will appear here.</span></div>}
    </div>
  </section>;
}
