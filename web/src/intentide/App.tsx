import { useState } from 'react';
import { Composer } from './Composer';
import { ExecutionDialog } from './ExecutionDialog';
import { Journal } from './Journal';
import { MaterialDialog } from './MaterialDialog';
import { MaterialsBrowser } from './MaterialsBrowser';
import { Sidebar } from './Sidebar';
import { timeLabel } from './format';
import { useSubject } from './useSubject';

export default function App() {
  const { snapshot, busy, connectionError, actionError, control, message, refresh, saveDirection } = useSubject();
  const [material, setMaterial] = useState<string | null>(null);
  const [executionId, setExecutionId] = useState<string | null>(null);
  const [browsingFiles, setBrowsingFiles] = useState(false);
  const subject = snapshot?.subject;
  const active = subject?.mode === 'awake' || subject?.mode === 'sleeping';
  const mode = subject?.mode || 'connecting';
  const status = !snapshot ? 'Connecting' : connectionError ? 'Disconnected' : !snapshot.runtime_running ? 'Offline' : mode[0].toUpperCase() + mode.slice(1);
  let activityStatus = 'Choosing the next step';
  if (mode === 'paused') activityStatus = 'Activity is paused. Messages are still welcome.';
  if (mode === 'stopped') activityStatus = 'Activity is stopped. Resume when you want to continue.';
  if (mode === 'sleeping') activityStatus = subject?.wake_at ? `Sleeping until ${timeLabel(subject.wake_at)}` : 'Sleeping';
  if (snapshot?.retry_at) activityStatus = `Waiting to reconnect at ${timeLabel(snapshot.retry_at)}`;
  return <div className="intentide-app">
    <header className="app-header"><a className="wordmark" href="/" aria-label="Intentide home">Intentide</a><div className="life-controls">
      <span className={`life-status ${mode}`} role="status"><span aria-hidden="true" />{status}</span>
      <button className="outline-button" onClick={() => void control(active ? 'pause' : 'resume')} disabled={!snapshot || busy !== null}>{busy === 'pause' ? 'Pausing…' : busy === 'resume' ? 'Resuming…' : active ? 'Pause' : 'Resume'}</button>
      <button className="stop-button" onClick={() => void control('stop')} disabled={!snapshot || mode === 'stopped' || busy !== null}>{busy === 'stop' ? 'Stopping…' : 'Stop'}</button>
    </div></header>
    {(connectionError || actionError || subject?.last_error) && <div className="notice" role="alert">{actionError || connectionError || subject?.last_error}</div>}
    {subject && snapshot ? <main className="workspace">
      <div className="main-column"><section className="current-activity" aria-labelledby="current-title"><h2>Now</h2><h1 id="current-title">{subject.activity?.title || 'No activity yet'}</h1><p className="activity-description">{subject.activity?.instruction || 'Resume to begin choosing an activity.'}</p><p className="activity-status">{activityStatus}</p></section>
        <Journal events={snapshot.events} onOpen={setMaterial} onOpenExecution={setExecutionId} />
        <Composer onSend={message} sending={busy === 'message'} />
      </div>
      <Sidebar subject={subject} actions={snapshot.actions} onOpen={setMaterial} onBrowse={() => setBrowsingFiles(true)} onSaveDirection={saveDirection} onRefresh={refresh} />
    </main> : <main className="connection-state"><h1>{connectionError ? 'Waiting for the workspace' : 'Opening Intentide'}</h1><p>{connectionError ? 'The connection will retry automatically.' : 'Retrieving the current activity and its history…'}</p></main>}
    {browsingFiles && <MaterialsBrowser onOpen={setMaterial} onClose={() => setBrowsingFiles(false)} />}
    {executionId && <ExecutionDialog key={executionId} actionId={executionId} onOpenFile={setMaterial} onClose={() => setExecutionId(null)} />}
    {material && <MaterialDialog key={material} path={material} onClose={() => setMaterial(null)} />}
  </div>;
}
