export function Arrow({ down = false }: { down?: boolean }) {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true" style={down ? { transform: 'rotate(90deg)' } : undefined}><path d="M4 12h15m-6-6 6 6-6 6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
export function FileIcon() {
  return <svg width="23" height="25" viewBox="0 0 24 26" fill="none" aria-hidden="true"><path d="M5 2h9l6 6v15a1 1 0 0 1-1 1H5a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/><path d="M13 2v7h7" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/></svg>;
}
export function CloseIcon() {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg>;
}
export function FolderIcon() {
  return <svg width="23" height="25" viewBox="0 0 24 26" fill="none" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /></svg>;
}
export function ExecutionIcon() {
  return <svg width="23" height="25" viewBox="0 0 24 26" fill="none" aria-hidden="true"><rect x="2" y="4" width="20" height="18" rx="3" stroke="currentColor" strokeWidth="1.5" /><path d="m6 9 4 4-4 4m7 0h5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
