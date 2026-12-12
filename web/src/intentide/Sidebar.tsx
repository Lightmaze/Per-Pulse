import { Arrow, FileIcon } from './Icons';
import { Direction } from './Direction';
import { actionDetail, actionTitle, basename } from './format';
import type { Action, HumanDirection, Subject } from './types';

export function Sidebar({ subject, actions, onOpen, onBrowse, onSaveDirection, onRefresh }: {
  subject: Subject;
  actions: Action[];
  onOpen: (path: string) => void;
  onBrowse: () => void;
  onSaveDirection: (text: string, expectedVersion: number) => Promise<HumanDirection>;
  onRefresh: () => Promise<void>;
}) {
  const pending = actions.filter(a => a.status === 'prepared' || a.status === 'running');
  const artifacts = actions.filter(a => a.status === 'succeeded' && a.name === 'write_file' && typeof a.arguments.path === 'string').reverse();
  const uniqueArtifacts = artifacts.filter((a, i) => artifacts.findIndex(other => other.arguments.path === a.arguments.path) === i);
  const uncertain = actions.filter(a => a.status === 'outcome_unknown');
  return <aside className="sidebar" aria-label="Intentions and ongoing work">
    <Direction direction={subject.human_direction} onSave={onSaveDirection} onRefresh={onRefresh} />
    <section className="side-section">
      <h2>Intentions</h2>
      {subject.intentions.length ? <ul className="intentions">{subject.intentions.map((intention, index) => <li key={index}>{intention}</li>)}</ul>
        : <p className="empty-text">Intentions will take shape as activities unfold.</p>}
    </section>
    <section className="side-section">
      <h2>In flight</h2>
      {pending.length ? <ul className="pending-list">{pending.map(action => <li key={action.id}>
        <span className="pending-dot" aria-hidden="true" />
        <div><p>{actionTitle(action)}</p><p className="secondary" title={actionDetail(action)}>{actionDetail(action)}</p></div>
      </li>)}</ul> : <p className="empty-text">Nothing waiting on a result.</p>}
      {uncertain.length > 0 && <details className="uncertain"><summary>{uncertain.length} {uncertain.length === 1 ? 'action needs' : 'actions need'} a closer look</summary>
        <ul>{uncertain.map(action => <li key={action.id}>{actionTitle(action)}: {actionDetail(action)}. Its outcome could not be confirmed.</li>)}</ul>
      </details>}
    </section>
    <section className="side-section materials-section">
      <h2>Made along the way</h2>
      <button className="browse-files-button" onClick={onBrowse}>Browse files<Arrow /></button>
      {uniqueArtifacts.length ? <ul className="artifact-list">{uniqueArtifacts.map(action => <li key={action.id}>
        <button className="artifact-button" onClick={() => onOpen(action.arguments.path as string)} title={action.arguments.path as string}>
          <FileIcon /><span><span className="artifact-name">{basename(action.arguments.path as string)}</span><span className="secondary">Open material</span></span><Arrow />
        </button>
      </li>)}</ul> : <p className="empty-text">Files created here will stay within reach.</p>}
    </section>
  </aside>;
}
