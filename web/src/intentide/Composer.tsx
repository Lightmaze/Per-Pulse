import { useState } from 'react';
import { Arrow } from './Icons';

export function Composer({ onSend, sending }: { onSend: (text: string) => Promise<boolean>; sending: boolean }) {
  const [draft, setDraft] = useState('');
  async function send() {
    if (!draft.trim() || sending) return;
    const submitted = draft;
    if (await onSend(submitted)) setDraft(current => current === submitted ? '' : current);
  }
  return <form className="composer" onSubmit={event => { event.preventDefault(); void send(); }}>
    <textarea aria-label="Message Intentide" placeholder="Join in. Share a thought or a direction…" value={draft} maxLength={100_000} onChange={event => setDraft(event.target.value)} onKeyDown={event => {
      if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(); }
    }} rows={2} />
    <div className="composer-footer"><span>Enter to send · Shift + Enter for a new line</span><button type="submit" disabled={sending || !draft.trim()}>{sending ? 'Sending…' : 'Send'}<Arrow /></button></div>
  </form>;
}
