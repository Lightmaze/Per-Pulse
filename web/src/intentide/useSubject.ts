import { useCallback, useEffect, useRef, useState } from 'react';
import { describeError, request } from './api';
import type { Command, HumanDirection, Snapshot, Subject } from './types';

export function useSubject() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const mounted = useRef(false);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await request<Snapshot>('/api/state', { signal });
      if (mounted.current) {
        setSnapshot(previous => !previous || next.subject.revision >= previous.subject.revision ? next : previous);
        setConnectionError(null);
      }
    } catch (error) {
      if (!signal?.aborted && mounted.current) setConnectionError(describeError(error));
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      await refresh(controller.signal);
      if (!controller.signal.aborted) timer = setTimeout(poll, 1000);
    };
    void poll();
    return () => { mounted.current = false; controller.abort(); clearTimeout(timer); };
  }, [refresh]);

  const mutate = useCallback(async (name: string, path: string, body: unknown) => {
    setBusy(name);
    setActionError(null);
    try {
      await request(path, { method: 'POST', body: JSON.stringify(body) });
      await refresh();
      return true;
    } catch (error) {
      setActionError(describeError(error));
      return false;
    } finally { setBusy(null); }
  }, [refresh]);

  const saveDirection = useCallback(async (text: string, expectedVersion: number): Promise<HumanDirection> => {
    const subject = await request<Subject>('/api/direction', {
      method: 'POST', body: JSON.stringify({ text, expected_version: expectedVersion }),
    });
    if (mounted.current) setSnapshot(previous => previous && subject.revision >= previous.subject.revision
      ? { ...previous, subject } : previous);
    return subject.human_direction || { text: '', version: 0 };
  }, []);

  return {
    snapshot, connectionError, actionError, busy, refresh, saveDirection,
    control: (command: Command) => mutate(command, '/api/control', { command }),
    message: (text: string) => mutate('message', '/api/message', { text }),
  };
}
