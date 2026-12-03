export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options.headers },
  });
  if (!response.ok) {
    let message = `The request failed (${response.status}).`;
    try {
      const body = await response.json() as { detail?: unknown };
      if (typeof body.detail === 'string') message = body.detail;
    } catch { /* The HTTP status still gives useful feedback. */ }
    throw new Error(message);
  }
  return await response.json() as T;
}

export function describeError(error: unknown): string {
  return error instanceof Error ? error.message : 'The connection was interrupted.';
}
