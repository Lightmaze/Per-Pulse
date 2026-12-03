import type { Action } from './types';

export function timeLabel(timestamp: number) {
  return new Date(timestamp * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}
export function dateLabel(timestamp: number) {
  const date = new Date(timestamp * 1000);
  return date.toDateString() === new Date().toDateString()
    ? 'Today' : date.toLocaleDateString([], { month: 'short', day: 'numeric' });
}
export function basename(path: string) { return path.split('/').filter(Boolean).at(-1) || path; }
export function actionTitle(action: Action) {
  const names: Record<string, string> = {
    read_file: 'Reading a file', write_file: 'Writing a file', fetch_url: 'Reading a source',
    list_files: 'Looking through materials', alarm: 'An alarm is set', run_python: 'Running Python',
  };
  return names[action.name] || action.name.replaceAll('_', ' ');
}
export function pythonOutcome(action: Pick<Action, 'status' | 'result'>): string {
  if (action.status === 'outcome_unknown') return 'Python outcome is unknown.';
  if (action.status === 'prepared') return 'Python is waiting to start.';
  if (action.status === 'running') return 'Python is running.';
  const exitCode = action.result?.exit_code;
  if (typeof exitCode === 'number' && Number.isInteger(exitCode)) return `Python finished with exit code ${exitCode}.`;
  if (action.status === 'failed') return 'Python execution failed.';
  if (action.status === 'cancelled') return 'Python execution was cancelled.';
  return 'Python exit code is unknown.';
}
export function actionDetail(action: Action) {
  if (typeof action.arguments.path === 'string') return action.arguments.path;
  if (typeof action.arguments.label === 'string') return action.arguments.label;
  if (typeof action.arguments.url === 'string') {
    try { return new URL(action.arguments.url).hostname; } catch { return action.arguments.url; }
  }
  return action.status === 'prepared' ? 'Ready to begin' : 'Waiting for a result';
}
