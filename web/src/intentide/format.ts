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
    list_files: 'Looking through materials', alarm: 'An alarm is set',
  };
  return names[action.name] || action.name.replaceAll('_', ' ');
}
export function actionDetail(action: Action) {
  if (typeof action.arguments.path === 'string') return action.arguments.path;
  if (typeof action.arguments.label === 'string') return action.arguments.label;
  if (typeof action.arguments.url === 'string') {
    try { return new URL(action.arguments.url).hostname; } catch { return action.arguments.url; }
  }
  return action.status === 'prepared' ? 'Ready to begin' : 'Waiting for a result';
}
