export type SubjectMode = 'awake' | 'sleeping' | 'paused' | 'stopped';
export interface HumanDirection {
  text: string;
  version: number;
}
export interface Activity {
  id: string;
  title: string;
  instruction: string;
  remaining_steps: number;
  policy_version: number;
}
export interface Subject {
  revision: number;
  generation: number;
  mode: SubjectMode;
  activity: Activity | null;
  intentions: string[];
  human_direction?: HumanDirection;
  wake_at: number | null;
  sleep_reason: string | null;
  cycles: number;
  last_error: string | null;
}
export interface LifeEvent {
  seq: number;
  kind: string;
  data: Record<string, unknown>;
  created_at: number;
}
export interface Action {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  status: 'prepared' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'outcome_unknown';
  created_at: number;
  updated_at: number;
  result: Record<string, unknown> | null;
}
export interface Snapshot {
  subject: Subject;
  events: LifeEvent[];
  actions: Action[];
  runtime_running: boolean;
  model_running: boolean;
  retry_at: number | null;
}
export interface Material {
  path: string;
  text: string;
  offset: number;
  next_offset: number | null;
  truncated: boolean;
}
export interface MaterialEntry {
  name: string;
  path: string;
  kind: 'file' | 'directory' | 'symlink' | 'other';
  bytes?: number | null;
}
export interface MaterialsPage {
  path: string;
  entries: MaterialEntry[];
  next_after: string | null;
}
export type Command = 'pause' | 'resume' | 'stop';
