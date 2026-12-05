import type { HumanDirection } from './types';

export const DIRECTION_LIMIT = 16_000;
export const EMPTY_DIRECTION: HumanDirection = { text: '', version: 0 };

export interface DirectionDraft {
  text: string;
  expectedVersion: number;
  conflicted: boolean;
}

export type DirectionEditAction =
  | { type: 'open'; direction: HumanDirection }
  | { type: 'change'; text: string }
  | { type: 'conflict' }
  | { type: 'review'; current: HumanDirection; keepDraft: boolean }
  | { type: 'close' };

export function directionEdit(state: DirectionDraft | null, action: DirectionEditAction): DirectionDraft | null {
  if (action.type === 'open') return { text: action.direction.text, expectedVersion: action.direction.version, conflicted: false };
  if (action.type === 'close') return null;
  if (!state) return state;
  if (action.type === 'change') return { ...state, text: action.text };
  if (action.type === 'conflict') return { ...state, conflicted: true };
  if (action.type === 'review' && action.current.version !== state.expectedVersion) {
    return { text: action.keepDraft ? state.text : action.current.text, expectedVersion: action.current.version, conflicted: false };
  }
  return state;
}

export function directionLength(text: string): number {
  // Match the backend's character count, including characters outside the BMP.
  return Array.from(text).length;
}

export function directionEventText(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) return 'Cleared the continuing direction.';
  const text = value.trim().replace(/\s+/g, ' ');
  const characters = Array.from(text);
  return `Updated the continuing direction: ${characters.slice(0, 200).join('')}${characters.length > 200 ? '…' : ''}`;
}
