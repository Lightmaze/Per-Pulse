import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError } from './api';
import { isSupportedUpload, uploadLimit } from './uploadLimits';
import { messageBody } from './messageBody';
import { retryMessageInput } from './retryMessage';
import { reserveHandoff, confirmHandoff } from './handoffReceipt';
import { reserveUpload, clearPendingUpload, readPendingUpload, withUploadLock, pendingUploadIsDurable } from './pendingUpload';
import { parseTickCommand } from './tickCommand';
import { useLanguage } from './i18n';
import { useWorkspace } from './useWorkspace';
import { getPageActivity } from './status';
import { EMPTY_DRAFT, readCurrentDraft, readDraft, readPosition, saveDraft, savePosition } from './storage';
import type { Artifact, Draft, NavigationOrigin, PageSummary } from './types';
import { Icon } from './components/Icon';
import { Dialog } from './components/Dialog';
import { Navigation, Workroom, readSurface, type Selection, type ShelfState, type Surface } from './components/Workroom';
import { DirectionDesk, DirectionEditor, draftFor, type Edit } from './components/DirectionDesk';
import { markVisitedLocalEvent } from './storage';
import { Sidebar } from './components/Sidebar';
import { SessionLink, type Navigate } from './components/SessionLink';
import { Conversation } from './components/Conversation';
import { Composer } from './components/Composer';
import { ExecutionStatus } from './components/ExecutionStatus';
import { PageArtifacts } from './components/PageArtifacts';
import { CommandOutputs } from './components/CommandOutputs';
import { WebSources } from './components/WebSources';
import { CollaboratorChoices } from './components/CollaboratorChoices';
import { PulseActivity } from './components/PulseActivity';
import { HomeContinuations } from './components/HomeContinuations';
import { LearningDialog } from './components/LearningDialog';
import { SaveExampleDialog } from './components/SaveExampleDialog';
import { HistoryDialog } from './components/HistoryDialog';
import { MessageSearchDialog } from './components/MessageSearchDialog';
import { MaterialsDialog } from './components/MaterialsDialog';
import { MaterialDialog } from './components/MaterialDialog';
import { PageUsage } from './components/PageUsage';
import { CreatePageDialog, PagePickerDialog, RenameDialog, ReturnDialog, TransferWorkDialog, SettingsDialog, type Modal } from './components/WorkspaceDialogs';

export default function App() {
  const { t, pageTitle, errorText } = useLanguage();
  const workspace = useWorkspace();
  const { bootstrap, route, view, loading, error, setError, applyView, refreshPage, syncError, isRefreshing, refreshWorkspace } = workspace;
  const shelf = useMemo<ShelfState>(() => ({ picks: [], query: '', batch: 0 }),
    [bootstrap?.workspaceId, bootstrap?.serviceInstanceId]);
  const [surface, setSurface] = useState(readSurface);
  useEffect(() => {
    const back = () => {
      pendingResult.current = null;
      setSurface(readSurface());
    };
    window.addEventListener('popstate', back);
    return () => window.removeEventListener('popstate', back);
  }, []);
  const [hideDesk, setHideDesk] = useState(false);
  const [deskOpen, setDeskOpen] = useState(false);
  const [editing, setEditing] = useState<Edit | null>(null);
  const pendingResult = useRef<{ eventId: string; id: string; messageId: string; world: string; service: string } | null>(null);
  useEffect(() => { setEditing(null); setDeskOpen(false); }, [bootstrap?.workspaceId, route.id]);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [pulseOpen, setPulseOpen] = useState(false);
  const [sidebarHidden, setSidebarHidden] = useState(false);
  const [modal, setModal] = useState<Modal | null>(null);
  const createRequests = useRef(new WeakMap<Modal, Map<string, string>>());
  const currentModal = useRef(modal);
  currentModal.current = modal;
  const [modalError, setModalError] = useState('');
  const [createNeedsReconnect, setCreateNeedsReconnect] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sendingPages, setSendingPages] = useState<Record<string, boolean>>({});
  const pendingSends = useRef(new Set<string>());
  const [sendErrors, setSendErrors] = useState<Record<string, string>>({});
  const [toast, setToast] = useState('');
  const [sourceNotice, setSourceNotice] = useState('');
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [draftSaveFailures, setDraftSaveFailures] = useState<Record<string, boolean>>({});
  const [pastingPages, setPastingPages] = useState<Record<string, boolean>>({});
  const pendingPastes = useRef(new Set<string>());
  const draftsRef = useRef(drafts);
  draftsRef.current = drafts;
  const main = useRef<HTMLElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const restored = useRef('');
  const interacted = useRef('');
  const scrollTimer = useRef<number | undefined>(undefined);
  const composerSelection = useRef({ start: 0, end: 0 });
  const composerFocus = useRef<{
    sourceModal: Modal; pageId: string; serial: number; workspaceId: string;
    serviceId: string; selection?: number;
  } | null>(null);
  const workspaceId = bootstrap?.workspaceId;
  const latestBootstrap = useRef(bootstrap);
  latestBootstrap.current = bootstrap;
  const currentPage = useRef(route.id);
  currentPage.current = route.id;
  const currentRouteSerial = useRef(route.serial);
  currentRouteSerial.current = route.serial;
  const draftKey = `${workspaceId ?? ''}/${route.id}`;
  const draft = workspaceId ? drafts[draftKey] ?? readDraft(workspaceId, route.id) : EMPTY_DRAFT;
  const sending = sendingPages[draftKey] === true;
  const sendError = sendErrors[draftKey] ?? '';
  const recordInteraction = () => {
    if (workspaceId) interacted.current = `${workspaceId}-${route.id}-${route.serial}`;
  };

  const navigate: Navigate = useCallback((id: string, origin?: NavigationOrigin, targetMessageId?: string) => {
    window.clearTimeout(scrollTimer.current);
    if (workspaceId) savePosition(workspaceId, route.id, main.current?.scrollTop ?? 0);
    setSidebarOpen(false);
    setModal(null);
    pendingResult.current = null;
    setDeskOpen(false);
    // The source may already be the hidden chat. Same-page anchors normally
    // replace their history entry, so keep the shelf as a Back destination.
    if (id === route.id && readSurface() !== 'chat') {
      history.pushState(history.state, '', location.href);
    }
    setSurface('chat');
    workspace.navigate(id, origin, targetMessageId);
  }, [workspace.navigate, route.id, workspaceId]);

  const openModal = (next: Modal) => { setModalError(''); setCreateNeedsReconnect(false); setModal(next); setPulseOpen(false); setSidebarOpen(false); };
  const closeModal = () => { if (!busy) { setModal(null); setModalError(''); } };
  const composerDialogIsCurrent = () => Boolean(modal && workspaceId && bootstrap?.serviceInstanceId
    && currentModal.current === modal && currentPage.current === route.id
    && currentRouteSerial.current === route.serial
    && latestBootstrap.current?.workspaceId === workspaceId
    && latestBootstrap.current?.serviceInstanceId === bootstrap.serviceInstanceId);
  const finishComposerDialog = (selection?: number) => {
    if (!modal || !workspaceId || !bootstrap || !composerDialogIsCurrent()) return;
    composerFocus.current = {
      sourceModal: modal, pageId: route.id, serial: route.serial, workspaceId,
      serviceId: bootstrap.serviceInstanceId, selection,
    };
    recordInteraction();
    setModal(null);
  };
  const persistDraft = useCallback((pageId: string, next: Draft) => {
    if (!workspaceId) return false;
    const saved = saveDraft(workspaceId, pageId, next);
    const key = `${workspaceId}/${pageId}`;
    setDraftSaveFailures(previous => {
      if (saved && !previous[key]) return previous;
      const updated = { ...previous };
      if (saved) delete updated[key];
      else updated[key] = true;
      return updated;
    });
    return saved;
  }, [workspaceId]);
  const changeDraft = useCallback((next: Draft) => {
    if (!workspaceId) return false;
    interacted.current = `${workspaceId}-${route.id}-${route.serial}`;
    const previous = draftsRef.current[draftKey] ?? readDraft(workspaceId, route.id);
    // An edited message is a new user intent, not a retry of an uncertain send.
    const samePayload = previous.text === next.text
      && JSON.stringify(previous.references) === JSON.stringify(next.references)
      && JSON.stringify(previous.materials ?? []) === JSON.stringify(next.materials ?? []);
    const changed = samePayload ? next : { ...next, pendingSend: undefined };
    const updated = { ...draftsRef.current, [draftKey]: changed };
    draftsRef.current = updated;
    setDrafts(updated);
    return persistDraft(route.id, changed);
  }, [route.id, route.serial, workspaceId, draftKey, persistDraft]);

  const pasteFiles = async (selected: File[]) => {
    const identity = bootstrap;
    const worldId = workspaceId;
    const pageId = route.id;
    const key = draftKey;
    const serial = route.serial;
    if (!identity || !worldId || !selected.length) return;
    if (pendingPastes.current.has(key)) {
      setToast(t('composer.attachBusy'));
      return;
    }
    const before = readCurrentDraft(worldId, pageId, draftsRef.current[key] ?? EMPTY_DRAFT);
    if ((before.materials?.length ?? 0) >= 5 && !readPendingUpload(worldId, pageId)) {
      setToast(t('materials.selectionFull'));
      return;
    }

    pendingPastes.current.add(key);
    setPastingPages(previous => ({ ...previous, [key]: true }));
    let attached = 0;
    let stoppedReason = '';
    const isOriginVisible = () => currentPage.current === pageId && currentRouteSerial.current === serial;
    try {
      const acquired = await withUploadLock(worldId, pageId, async () => {
        // A batch is deliberately sequential: each native receipt is verified
        // and added to the original page's unsent draft before the next upload.
        // Stop at the first failure; do not lose successfully attached sources.
        for (const inputFile of selected) {
          if (!isSupportedUpload(inputFile)) { stoppedReason = t('library.textOnly'); break; }
          const extension = inputFile.type === 'image/png' ? 'png'
            : inputFile.type === 'image/jpeg' ? 'jpg' : '';
          const name = extension && !/\.(png|jpe?g)$/i.test(inputFile.name)
            ? `Pasted image.${extension}` : inputFile.name;
          const file = name === inputFile.name ? inputFile
            : new File([inputFile], name, { type: inputFile.type });
          if (!file.size) { stoppedReason = t('library.emptyFile'); break; }
          if (file.size > uploadLimit(name)) { stoppedReason = t('library.tooLarge'); break; }
          const current = readCurrentDraft(worldId, pageId, draftsRef.current[key] ?? EMPTY_DRAFT);
          if ((current.materials?.length ?? 0) >= 5 && !current.materials?.some(item => item.id === readPendingUpload(worldId, pageId)?.id)) {
            stoppedReason = t('materials.selectionFull');
            break;
          }
          const pending = await reserveUpload(worldId, pageId, file);
          if (!pending) { stoppedReason = t('library.pendingDifferent'); break; }
          const uploadId = pending.id;
          if (latestBootstrap.current?.workspaceId !== worldId || latestBootstrap.current.serviceInstanceId !== identity.serviceInstanceId) return;
          const response = await api.uploadMaterial(pageId, identity, uploadId, file);
          if (response.workspaceId !== worldId || response.serviceInstanceId !== identity.serviceInstanceId
              || response.material.pageId !== pageId || response.material.id !== uploadId) {
            throw new Error(t('library.referenceUnconfirmed'));
          }
          // A late result may update the originating Work but must never attach
          // to a replacement World or steal focus from another page.
          if (latestBootstrap.current?.workspaceId !== worldId
              || latestBootstrap.current.serviceInstanceId !== identity.serviceInstanceId) return;
          const latest = readCurrentDraft(worldId, pageId, draftsRef.current[key] ?? EMPTY_DRAFT);
          const alreadyAttached = latest.materials?.some(item => item.id === uploadId);
          if ((latest.materials?.length ?? 0) >= 5 && !alreadyAttached) {
            stoppedReason = t('composer.pastedImageSaved');
            break;
          }
          const next: Draft = alreadyAttached ? latest : { ...latest, pendingSend: undefined, materials: [
            ...(latest.materials ?? []), { id: response.material.id, name: response.material.name },
          ] };
          const updated = { ...draftsRef.current, [key]: next };
          draftsRef.current = updated;
          setDrafts(updated);
          if (!persistDraft(pageId, next)) { stoppedReason = t('library.pendingDraft'); break; }
          clearPendingUpload(worldId, pageId, uploadId);
          attached++;
        }
        if (isOriginVisible()) {
          setToast(stoppedReason ? attached
            ? t('composer.filesPartial', { count: String(attached), reason: stoppedReason })
            : stoppedReason
            : t('composer.filesReady', { count: String(attached) }));
        }
      });
      if (!acquired && isOriginVisible()) setToast(t('composer.attachBusy'));
    } catch (problem) {
      if (isOriginVisible()) {
        const reason = problem instanceof ApiError
          && (problem.code === 'network_error' || problem.code === 'material_upload_unconfirmed')
          ? (pendingUploadIsDurable(worldId, pageId, readPendingUpload(worldId, pageId)?.id ?? '')
            ? t('library.pendingUnconfirmed') : t('library.uploadUnconfirmed')) : errorText(problem);
        setToast(attached
          ? t('composer.filesPartial', { count: String(attached), reason })
          : reason);
      }
    } finally {
      pendingPastes.current.delete(key);
      setPastingPages(previous => {
        const next = { ...previous };
        delete next[key];
        return next;
      });
    }
  };

  useEffect(() => {
    document.title = view?.page.kind === 'work' ? `${view.page.title} · Per Pulse` : 'Per Pulse';
  }, [view?.page.kind, view?.page.title]);

  const dialogScope = useRef({ pageId: route.id, serial: route.serial, workspaceId, serviceId: bootstrap?.serviceInstanceId });
  useLayoutEffect(() => {
    const previous = dialogScope.current;
    dialogScope.current = { pageId: route.id, serial: route.serial, workspaceId, serviceId: bootstrap?.serviceInstanceId };
    // A plain Create can be opened and edited while the first workspace
    // observation is pending. Bind it to that first identity without discarding
    // its fields. Actual navigation or a known service/World change still closes it.
    if (previous.pageId === route.id && previous.serial === route.serial
        && !previous.workspaceId && workspaceId && bootstrap?.serviceInstanceId
        && currentModal.current?.kind === 'create') return;
    // Browser Back can leave a create request in flight. Dismiss only its
    // dialog; the native Work creation and original source keep running.
    if (currentModal.current?.kind === 'create') setBusy(false);
    setModal(previous => previous?.kind === 'create' || previous?.kind === 'history' || previous?.kind === 'message-search' || previous?.kind === 'materials' || previous?.kind === 'save-example' || previous?.kind === 'transfer' || (previous?.kind === 'picker' && previous.mode === 'compose') ? null : previous);
  }, [route.id, route.serial, workspaceId, bootstrap?.serviceInstanceId]);

  useLayoutEffect(() => {
    const pending = composerFocus.current;
    if (!pending) return;
    const sameScope = pending.pageId === route.id && pending.serial === route.serial
      && pending.workspaceId === workspaceId && pending.serviceId === bootstrap?.serviceInstanceId;
    if (sameScope && modal === pending.sourceModal) return;
    composerFocus.current = null;
    // A successful insert resumes writing only after the native dialog's
    // layout cleanup has closed it. Ordinary dismissal restores its trigger.
    if (!sameScope || modal || pulseOpen || view?.page.id !== route.id) return;
    const element = input.current;
    if (!element) return;
    element.focus();
    if (pending.selection !== undefined) {
      element.setSelectionRange(pending.selection, pending.selection);
    }
  }, [modal, route.id, route.serial, workspaceId, bootstrap?.serviceInstanceId, pulseOpen, view?.page.id]);

  useEffect(() => () => window.clearTimeout(scrollTimer.current), [route.id]);

  // Arrival belongs to the committed destination. Focus restoration can be
  // cancelled by typing, or finish before a later poll brings in the answer.
  useLayoutEffect(() => {
    if (!view || loading || surface !== 'chat' || !bootstrap
        || view.page.id !== route.id || view.workspaceId !== bootstrap.workspaceId
        || view.serviceInstanceId !== bootstrap.serviceInstanceId) return;
    const id = route.restoreFocus ? undefined : route.targetMessageId;
    const target = id && document.getElementById(`message-${id}`);
    const arrived = !!target && target.dataset.messageId === id && main.current?.contains(target);
    setSourceNotice(id && !arrived ? t('app.sourceOutside') : '');
    const pending = pendingResult.current;
    if (arrived && pending && pending.messageId === id && pending.id === route.id
        && pending.world === view.workspaceId && pending.service === view.serviceInstanceId) {
      markVisitedLocalEvent(pending.world, pending.eventId);
      pendingResult.current = null;
    }
  }, [view, bootstrap, loading, surface, route, t]);

  useLayoutEffect(() => {
    if (!view || loading || !workspaceId || surface !== 'chat') return;
    const key = `${workspaceId}-${route.id}-${route.serial}`;
    if (restored.current === key) return;
    const frame = requestAnimationFrame(() => {
      const target = route.targetMessageId ? document.getElementById(`message-${route.targetMessageId}`) : null;
      // A cached page can be edited while its fresh view is loading. Once the
      // user starts writing or opens a dialog, delayed route restoration must
      // not move their focus or scroll back to the earlier reading position.
      if (interacted.current === key || document.activeElement?.closest('dialog[open]')) {
        restored.current = key;
        return;
      }
      if (target && !route.restoreFocus) {
        target.scrollIntoView({ block: 'center' });
      }
      else if (main.current) main.current.scrollTop = route.restorePosition?.workspaceId === workspaceId
        ? route.restorePosition.value : readPosition(workspaceId, route.id);
      const origin = route.restoreFocus;
      const originContainer = origin?.messageId ? document.getElementById(`message-${origin.messageId}`) : main.current;
      const originLink = origin?.referenceId ? originContainer?.querySelector<HTMLElement>(`[data-reference-id="${CSS.escape(origin.referenceId)}"]`) : null;
      const focusTarget = originLink ?? (origin?.messageId ? originContainer : null) ?? target ?? main.current?.querySelector<HTMLElement>('h1');
      focusTarget?.focus({ preventScroll: true });
      restored.current = key;
    });
    return () => cancelAnimationFrame(frame);
  }, [view, loading, route.id, route.serial, route.targetMessageId, route.restoreFocus, route.restorePosition, workspaceId, surface]);

  useEffect(() => {
    const preservePosition = () => {
      window.clearTimeout(scrollTimer.current);
      if (workspaceId) savePosition(workspaceId, route.id, main.current?.scrollTop ?? 0);
    };
    window.addEventListener('pagehide', preservePosition);
    return () => window.removeEventListener('pagehide', preservePosition);
  }, [route.id, workspaceId]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(''), 4500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    const onShortcut = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); setModalError(''); setModal({ kind: 'picker', mode: 'search' }); }
    };
    window.addEventListener('keydown', onShortcut);
    return () => window.removeEventListener('keydown', onShortcut);
  }, []);

  const sendMessage = async () => {
    if ((!draft.text.trim() && !draft.materials?.length) || !workspaceId || !bootstrap || pendingSends.current.has(draftKey)) return;
    const id = route.id;
    const key = draftKey;
    const outgoing = draft;
    // `/tick` is a control command for this page; it never reaches the model.
    const command = outgoing.materials?.length ? null : parseTickCommand(outgoing.text);
    if (command?.kind === 'invalid') {
      setSendErrors(previous => ({ ...previous, [key]: t('tick.countInvalid') }));
      return;
    }
    // Only this local context is saving. Another Work remains usable while
    // this request is awaiting the native World/Kernel response.
    const requestId = command ? undefined : outgoing.pendingSend ?? crypto.randomUUID();
    if (requestId && !outgoing.pendingSend) {
      // Persist the identity *before* sending. A browser reload after a lost
      // receipt reuses the original native input, not another model turn.
      const prepared: Draft = { ...outgoing, pendingSend: requestId };
      const updated = { ...draftsRef.current, [key]: prepared };
      draftsRef.current = updated;
      setDrafts(updated);
      persistDraft(id, prepared);
    }
    pendingSends.current.add(key);
    setSendingPages(previous => ({ ...previous, [key]: true }));
    setSendErrors(previous => ({ ...previous, [key]: '' }));
    setError('');
    try {
      const response = command?.kind === 'start' ? await api.tick(id, command.count, bootstrap)
        : command?.kind === 'stop' ? await api.stopTick(id, bootstrap)
        : await api.send(id, outgoing.text.trim(), outgoing.references.filter(reference => outgoing.text.includes(reference.label)), bootstrap, outgoing.materials?.map(item => item.id), requestId);
      applyView(response.view);
      if (command) setToast(command.kind === 'stop' ? t('tick.stopped')
        : command.count === 1 ? t('tick.startedOne') : t('tick.started', { count: command.count }));
      const empty = { text: '', references: [] };
      const currentDraft = draftsRef.current[draftKey] ?? readDraft(workspaceId, id);
      const unchanged = currentDraft.text === outgoing.text
        && JSON.stringify(currentDraft.references) === JSON.stringify(outgoing.references)
        && JSON.stringify(currentDraft.materials ?? []) === JSON.stringify(outgoing.materials ?? []);
      // A user can start composing the next message while the previous Send
      // awaits its native receipt. Preserve those new edits, but do not carry
      // attachments that are already part of the confirmed sent message into
      // the next draft (or silently send the same source a second time).
      const sentMaterials = new Set((outgoing.materials ?? []).map(material => material.id));
      const nextDraft: Draft = unchanged ? empty : {
        ...currentDraft,
        pendingSend: undefined,
        text: currentDraft.text === outgoing.text ? '' : currentDraft.text,
        materials: currentDraft.materials?.filter(material => !sentMaterials.has(material.id)),
      };
      const updated = { ...draftsRef.current, [draftKey]: nextDraft };
      draftsRef.current = updated;
      setDrafts(updated);
      persistDraft(id, nextDraft);
      if (currentPage.current === id) {
        const messageId = 'messageId' in response ? response.messageId : null;
        if (messageId) requestAnimationFrame(() => { if (currentPage.current === id) document.getElementById(`message-${messageId}`)?.scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); });
        input.current?.focus();
      }
    } catch (problem) {
      // A late failure belongs to its originating Work, not whichever page
      // the user has opened while the request was outstanding. Keep its draft.
      setSendErrors(previous => ({ ...previous, [key]: errorText(problem) }));
    } finally {
      pendingSends.current.delete(key);
      setSendingPages(previous => {
        const next = { ...previous };
        delete next[key];
        return next;
      });
    }
  };

  const retryCreateConnection = () => {
    const original = currentModal.current;
    setError('');
    setModalError('');
    refreshWorkspace().then(() => {
      if (currentModal.current === original) setCreateNeedsReconnect(false);
    }).catch(problem => {
      if (currentModal.current === original) {
        if (workspaceId) setModalError(errorText(problem));
        else setError(errorText(problem));
      }
    });
  };

  const createPage = async (title: string, instruction: string, sourceExcerpt?: string) => {
    if (!bootstrap?.workspaceId || !bootstrap.serviceInstanceId || createNeedsReconnect) return;
    const sourceId = route.id;
    const sourceSerial = route.serial;
    const sourceModal = modal;
    const sourceWorkspace = bootstrap?.workspaceId;
    const sourceService = bootstrap?.serviceInstanceId;
    const message = modal?.kind === 'create' ? modal.message : undefined;
    const sameService = () => latestBootstrap.current?.workspaceId === sourceWorkspace
      && latestBootstrap.current?.serviceInstanceId === sourceService;
    const stillHere = () => sameService() && currentPage.current === sourceId
      && currentRouteSerial.current === sourceSerial && currentModal.current === sourceModal;
    setBusy(true); setModalError('');
    try {
      const artifact = modal?.kind === 'create' ? modal.artifact : undefined;
      if (artifact && (!bootstrap || artifact.pageId !== sourceId)) {
        throw new Error(t('library.referenceUnconfirmed'));
      }
      const payload = { title, instruction, sourcePageId: sourceId,
        sourceMessageId: message?.id, sourceExcerpt,
        sourceExperienceId: modal?.kind === 'create' ? modal.fromExperience?.id : undefined,
        sourceArtifact: artifact ? { id: artifact.id, pageId: artifact.pageId, path: artifact.path, sha256: artifact.sha256 } : undefined };
      // A tab or browser can close after the native Work is admitted but before
      // its receipt arrives. Keep only a request ID and content digest in
      // origin-local storage, never the source text, bytes or a second World.
      // The native World still owns the request and determines whether it ran.
      const digestBytes = await crypto.subtle.digest('SHA-256',
        new TextEncoder().encode(JSON.stringify(payload)));
      const fingerprint = Array.from(new Uint8Array(digestBytes),
        byte => byte.toString(16).padStart(2, '0')).join('');
      // Different unconfirmed Works from the same Home/source must not evict
      // each other's retry identity when their tabs complete out of order.
      const pendingKey = `per-pulse-create-pending:${sourceWorkspace}:${sourceId}:${fingerprint}`;
      // An edited payload is a new intent, not a retry of the first Work.
      // Keep per-payload identities in the dialog even without localStorage.
      const dialogRequests = sourceModal ? createRequests.current.get(sourceModal) ?? new Map<string, string>() : new Map<string, string>();
      if (sourceModal) createRequests.current.set(sourceModal, dialogRequests);
      let requestId = dialogRequests.get(fingerprint) ?? crypto.randomUUID();
      try {
        const stored = JSON.parse(localStorage.getItem(pendingKey) ?? 'null');
        if (stored?.fingerprint === fingerprint && typeof stored.requestId === 'string') requestId = stored.requestId;
        localStorage.setItem(pendingKey, JSON.stringify({ fingerprint, requestId }));
      } catch {
        // Storage-disabled browsers can still retry while this dialog remains open.
      }
      dialogRequests.set(fingerprint, requestId);
      const response = await api.createPage({ ...payload, requestId }, bootstrap);
      dialogRequests.delete(fingerprint);
      try {
        const stored = JSON.parse(localStorage.getItem(pendingKey) ?? 'null');
        if (stored?.fingerprint === fingerprint && stored.requestId === requestId) localStorage.removeItem(pendingKey);
      } catch {
        // A confirmed native response is authoritative, not browser storage.
      }
      // An admitted Work remains real even if the user navigated elsewhere
      // while its receipt was in flight. Update the original World, but never
      // replace a later route, dialog or workspace with an older response.
      if (sameService()) {
        applyView(response.view);
        refreshPage(sourceId).catch(() => {});
        if (stillHere()) navigate(response.page.id, { pageId: sourceId, messageId: message?.id, referenceId: response.reference.id });
        setToast(t('app.pageCreated'));
      }
    } catch (problem) {
      if (stillHere()) {
        if (problem instanceof ApiError && problem.code === 'workspace_changed') setCreateNeedsReconnect(true);
        setModalError(errorText(problem));
      } else if (sameService()) setToast(errorText(problem));
    } finally {
      // Do not clear the busy state of a different dialog started since this
      // request, even when the old response arrives last.
      if (currentModal.current === sourceModal || currentModal.current === null) setBusy(false);
    }
  };

  const selectPage = async (page: PageSummary) => {
    if (modal?.kind !== 'picker') return;
    if (modal.mode === 'search') { navigate(page.id); return; }
    if (modal.mode === 'artifact') {
      const artifact = modal.artifact;
      const sourceId = route.id;
      const sourceSerial = route.serial;
      const sourceModal = modal;
      if (!bootstrap || !workspaceId || !view
          || artifact.pageId !== sourceId || page.kind !== 'work' || page.id === sourceId) {
        setModalError(t('library.referenceUnconfirmed'));
        return;
      }
      const targetKey = `${workspaceId}/${page.id}`;
      const before = readCurrentDraft(workspaceId, page.id, draftsRef.current[targetKey] ?? EMPTY_DRAFT);
      if ((before.materials?.length ?? 0) >= 5) {
        setModalError(t('materials.selectionFull'));
        return;
      }
      const sourceTitle = view.page.title;
      setBusy(true); setModalError('');
      try {
        // The existing native material receipt verifies World, file version,
        // source bytes and the receiving Work. No model or tool action starts.
        const response = await api.referenceMaterial(page.id, artifact, bootstrap);
        if (response.workspaceId !== workspaceId
            || response.serviceInstanceId !== bootstrap.serviceInstanceId
            || response.material.pageId !== page.id
            || response.material.sha256 !== artifact.sha256
            || response.material.path !== artifact.path) {
          throw new Error(t('library.referenceUnconfirmed'));
        }
        // A different tab or route may have edited the destination draft
        // during the native check. Never overwrite its later text/attachments.
        const current = readCurrentDraft(workspaceId, page.id, draftsRef.current[targetKey] ?? EMPTY_DRAFT);
        if ((current.materials?.length ?? 0) >= 5
            && !current.materials?.some(item => item.id === response.material.id)) {
          throw new Error(t('materials.selectionFull'));
        }
        if (!current.materials?.some(item => item.id === response.material.id)) {
          const existingLink = current.references.find(item => item.targetPageId === sourceId);
          const sourceLine = t('library.artifactToHomeSource', {
            title: existingLink?.label ?? sourceTitle, path: artifact.path,
          });
          const next: Draft = {
            ...current,
            pendingSend: undefined,
            text: current.text ? `${current.text}\n\n${sourceLine}` : sourceLine,
            references: existingLink ? current.references
              : [...current.references, { targetPageId: sourceId, label: sourceTitle }],
            materials: [...(current.materials ?? []), { id: response.material.id, name: response.material.name }],
          };
          const updated = { ...draftsRef.current, [targetKey]: next };
          draftsRef.current = updated;
          setDrafts(updated);
          persistDraft(page.id, next);
        }
        // A late native answer may update that Work, never hijack a newer
        // route or close another dialog the user has since opened.
        if (currentPage.current === sourceId && currentRouteSerial.current === sourceSerial
            && currentModal.current === sourceModal) {
          navigate(page.id, { pageId: sourceId });
        }
        setToast(t('library.artifactToWorkAdded'));
      } catch (problem) {
        if (currentPage.current === sourceId && currentRouteSerial.current === sourceSerial
            && currentModal.current === sourceModal) setModalError(errorText(problem));
        else setToast(errorText(problem));
      } finally { setBusy(false); }
      return;
    }
    if (modal.mode === 'compose') {
      if (!composerDialogIsCurrent()) return;
      const { start, end } = composerSelection.current;
      const before = draft.text.slice(0, start);
      const after = draft.text.slice(end);
      const insertion = `${before && !/\s$/.test(before) ? ' ' : ''}${page.title}${after && !/^\s/.test(after) ? ' ' : ''}`;
      changeDraft({ ...draft, text: before + insertion + after, references: [...draft.references.filter(reference => reference.targetMessageId || reference.targetPageId !== page.id), { targetPageId: page.id, label: page.title }] });
      finishComposerDialog(before.length + insertion.length);
      return;
    }
    setBusy(true); setModalError('');
    try {
      const response = await api.reference(route.id, { targetPageId: page.id, label: page.title, sourceMessageId: modal.message?.id });
      applyView(response.view); setModal(null); setToast(t('app.pageLinked', { title: page.title }));
    } catch (problem) { setModalError(errorText(problem)); }
    finally { setBusy(false); }
  };

  const bringHome = async (content: string, includeMaterials = false) => {
    if (modal?.kind !== 'return') return;
    const sourceId = route.id;
    const sourceSerial = route.serial;
    const sourceModal = modal;
    // A completed native return belongs in Home even if the person has moved
    // elsewhere. Never redirect a later route or replace its dialog/error.
    const stillHere = () => currentPage.current === sourceId
      && currentRouteSerial.current === sourceSerial && currentModal.current === sourceModal;
    setBusy(true); setModalError('');
    try {
      const receipt = workspaceId
        ? await reserveHandoff(workspaceId, 'return', {
          sourceId, messageId: sourceModal.message.id, content, includeMaterials,
        }, sourceModal.requestId)
        : { requestId: sourceModal.requestId, fingerprint: null };
      const response = await api.bringHome(
        sourceId, content, sourceModal.message.id, includeMaterials, receipt.requestId,
      );
      if (workspaceId) confirmHandoff(workspaceId, receipt);
      applyView(response.view);
      if (stillHere()) navigate('home', undefined, response.messageId);
      setToast(t('app.broughtHome'));
    } catch (problem) {
      if (stillHere()) setModalError(errorText(problem));
      else setToast(errorText(problem));
    } finally { setBusy(false); }
  };

  const prepareArtifactHome = async (artifact: Artifact, reader?: AbortSignal) => {
    // A Results reader owns a particular file independently of the chat
    // underneath. Changing the result or leaving that reader cancels its handoff.
    const allowed = reader ? surface === 'results' && !syncError && !reader.aborted
      && bootstrap?.pages.some(p => p.id === artifact.pageId && p.kind === 'work')
      : view && (route.id === 'home' || artifact.pageId === route.id);
    if (!bootstrap || !workspaceId || !allowed) {
      throw new Error(t('library.referenceUnconfirmed'));
    }
    const sourceId = artifact.pageId;
    const originPage = route.id;
    const sourceSerial = route.serial;
    const sourceTitle = bootstrap.pages.find(page => page.id === sourceId)?.title ?? sourceId;
    const homeKey = `${workspaceId}/home`;
    const before = readCurrentDraft(workspaceId, 'home', draftsRef.current[homeKey] ?? EMPTY_DRAFT);
    if (before.pendingSend || pendingSends.current.has(homeKey)) throw new Error(t('room.wait'));
    // Existing native file version/reference contract: same World, no copy,
    // no model call, and no implicit message or action permission.
    const response = await api.referenceMaterial('home', artifact, bootstrap, reader);
    if (reader && (reader.aborted || readSurface() !== 'results'
      || currentRouteSerial.current !== sourceSerial || currentPage.current !== originPage)) return;
    if (response.workspaceId !== workspaceId || response.serviceInstanceId !== bootstrap.serviceInstanceId
      || response.material.pageId !== 'home' || response.material.sha256 !== artifact.sha256
      || response.material.path !== artifact.path || response.material.originArtifactPageId !== sourceId
      || response.material.originArtifactId !== artifact.id
      || latestBootstrap.current?.workspaceId !== workspaceId
      || latestBootstrap.current?.serviceInstanceId !== bootstrap.serviceInstanceId) {
      throw new Error(t('library.referenceUnconfirmed'));
    }
    // Read again after the native call: Home may have been edited in another
    // local route while the file version was being verified.
    const current = readCurrentDraft(workspaceId, 'home', draftsRef.current[homeKey] ?? EMPTY_DRAFT);
    if (current.pendingSend || pendingSends.current.has(homeKey)) throw new Error(t('room.wait'));
    if ((current.materials?.length ?? 0) >= 5 && !current.materials?.some(item => item.id === response.material.id)) {
      throw new Error(t('materials.selectionFull'));
    }
    if (!current.materials?.some(item => item.id === response.material.id)) {
      // A pre-existing Home link can have a user-chosen label. Preserve it
      // rather than overwriting the reference with the Work's current title.
      const existingLink = current.references.find(item => item.targetPageId === sourceId);
      const sourceLine = t('library.artifactToHomeSource', {
        title: existingLink?.label ?? sourceTitle, path: artifact.path,
      });
      const next: Draft = {
        ...current,
        pendingSend: undefined,
        text: current.text ? `${current.text}\n\n${sourceLine}` : sourceLine,
        references: existingLink ? current.references
          : [...current.references, { targetPageId: sourceId, label: sourceTitle }],
        materials: [...(current.materials ?? []), { id: response.material.id, name: response.material.name }],
      };
      if (next.text.length > 32000 || next.references.length > 20) throw new Error(t('room.roomFull'));
      persistDraft('home', next);
      draftsRef.current = { ...draftsRef.current, [homeKey]: next };
    } else if (reader) {
      draftsRef.current = { ...draftsRef.current, [homeKey]: current };
    }
    setDrafts(draftsRef.current);
    // Never steal the user's focus if they navigated elsewhere during I/O.
    if (reader) {
      showHomeDraft();
    } else if (originPage !== 'home' && currentPage.current === originPage && currentRouteSerial.current === sourceSerial) {
      navigate('home', { pageId: sourceId });
    }
    setToast(t('library.artifactToHomeAdded'));
  };
  const transferWork = async (targetId: string, excerpt: string, instruction: string) => {
    if (modal?.kind !== 'transfer') return;
    const sourceId = route.id;
    const messageId = modal.message.id;
    const sourceSerial = route.serial;
    const sourceModal = modal;
    // The native transfer may settle after the user has opened a different
    // Work. Store its result, but never move an unrelated active route.
    const stillHere = () => currentPage.current === sourceId
      && currentRouteSerial.current === sourceSerial && currentModal.current === sourceModal;
    setBusy(true); setModalError('');
    try {
      const receipt = workspaceId
        ? await reserveHandoff(workspaceId, 'transfer', {
          sourceId, targetId, messageId, excerpt, instruction,
        }, sourceModal.requestId)
        : { requestId: sourceModal.requestId, fingerprint: null };
      const response = await api.transferWork(sourceId, targetId, messageId, excerpt, instruction, receipt.requestId);
      if (workspaceId) confirmHandoff(workspaceId, receipt);
      applyView(response.view);
      // Back returns to the exact originating message only when this is
      // still the active transfer. Both Works retain their unsent drafts.
      if (stillHere()) navigate(targetId, { pageId: sourceId, messageId }, response.messageId);
      setToast(t('app.transferredToWork'));
    } catch (problem) {
      if (stillHere()) setModalError(errorText(problem));
      else setToast(errorText(problem));
    } finally { setBusy(false); }
  };

  const renamePage = async (title: string) => {
    setBusy(true); setModalError('');
    try { const next = await api.rename(route.id, title); applyView(next); setModal(null); }
    catch (problem) { setModalError(errorText(problem)); }
    finally { setBusy(false); }
  };

  const goBack = () => {
    window.clearTimeout(scrollTimer.current);
    if (workspaceId) savePosition(workspaceId, route.id, main.current?.scrollTop ?? 0);
    if (route.samePageReturn) {
      // Finish the local source detour first; keep the actual incoming Work
      // available for the next Back action.
      navigate(route.samePageReturn.pageId, undefined, route.samePageReturn.messageId);
    } else if (route.origin) {
      const origin = route.origin;
      if (route.canGoBack) history.back();
      else navigate(origin.pageId, undefined, origin.messageId);
    } else navigate(view?.page.sourcePageId ?? 'home', undefined, view?.page.sourceMessageId ?? undefined);
  };

  const pages = bootstrap?.pages ?? [];
  const sourcePage = view?.page.sourcePageId ? pages.find(page => page.id === view.page.sourcePageId) : undefined;
  const sourceExperience = view?.sourceExperience;
  const sourceStatusKey = sourceExperience?.status === 'revised' ? 'learning.sourceRevised'
    : sourceExperience?.status === 'withdrawn' ? 'learning.sourceWithdrawn'
    : sourceExperience?.status === 'unavailable' ? 'learning.sourceUnavailable'
    : 'learning.sourceCurrent';
  const breadcrumbs = view?.breadcrumbs.length ? view.breadcrumbs : [{ id: 'home', title: 'Home' }];
  const activity = view ? getPageActivity(view.page.status, view.provider.configured, Boolean(syncError), view.execution?.failureCode, view.execution?.providerWaiting) : null;
  const failedMessage = view?.page.status === 'error'
    ? [...view.messages].reverse().find(message => message.role !== 'assistant') ?? null : null;
  const lastMessage = view?.messages[view.messages.length - 1];
  const retryInput = failedMessage ? retryMessageInput(failedMessage, view?.execution) : null;
  const canSendAgain = Boolean(retryInput && lastMessage?.id === failedMessage?.id
    && !view?.execution?.recoveryRequired && !sendingPages[draftKey]);
  const sendAgain = async () => {
    if (!canSendAgain || !failedMessage || !retryInput || !view || !bootstrap || pendingSends.current.has(draftKey)) return;
    const id = view.page.id;
    pendingSends.current.add(draftKey);
    setSendingPages(previous => ({ ...previous, [draftKey]: true }));
    try {
      const response = await api.send(id, retryInput.content, retryInput.references, bootstrap, retryInput.materials);
      applyView(response.view);
    } catch (problem) {
      setSendErrors(previous => ({ ...previous, [draftKey]: errorText(problem) }));
    } finally {
      pendingSends.current.delete(draftKey);
      setSendingPages(previous => ({ ...previous, [draftKey]: false }));
    }
  };

  const editDirection = (draft: Edit) => { setDeskOpen(false); setEditing(draft); };
  const openSurface = (to: Surface) => {
    setSidebarOpen(false);
    if (to === surface) return;
    pendingResult.current = null;
    const url = new URL(location.href);
    if (to === 'chat') url.searchParams.delete('view');
    else url.searchParams.set('view', to);
    history.pushState(history.state, '', url);
    setSurface(to);
  };
  const preparedHome = useRef<string | undefined>(undefined);
  useLayoutEffect(() => {
    if (preparedHome.current !== workspaceId || !workspaceId || route.id !== 'home'
        || surface !== 'chat' || loading || view?.page.id !== 'home') return;
    preparedHome.current = undefined;
    input.current?.focus();
    input.current?.scrollIntoView({block: 'center'});
  }, [surface, workspaceId, route.id, loading, view?.page.id]);
  const showHomeDraft = () => {
    preparedHome.current = workspaceId;
    if (route.id !== 'home') navigate('home');
    else openSurface('chat');
  };
  const gather = (picks: Selection[]) => {
    if (!workspaceId || !bootstrap || syncError) return t('dir.stale');
    const key = workspaceId + '/home';
    const current = readCurrentDraft(workspaceId, 'home', draftsRef.current[key] ?? EMPTY_DRAFT);
    if (pendingSends.current.has(key) || current.pendingSend) return t('room.wait');
    const references = [...current.references];
    const lines = [t('room.quote')];
    for (const pick of picks) {
      const page = pages.find(p => p.id === pick.pageId && p.kind === 'work');
      if (!page) return t('dir.stale');
      const existing = references.find(r => r.targetPageId === page.id && r.targetMessageId === pick.reply.messageId);
      let label = existing?.label ?? page.title;
      // Labels are matched against rendered message text. Keep two sources
      // distinct even when projects share a title or the draft has old links.
      if (!existing) {
        let number = 1;
        while (references.some(r => r.label === label) || current.text.includes(label)) {
          label = Array.from(page.title).slice(0, 146).join('') + ' · ' + (++number);
        }
        references.push({targetPageId: page.id, targetMessageId: pick.reply.messageId, label});
      }
      lines.push(label
        + '\n' + pick.reply.text.split('\n').map(s => '> ' + s).join('\n') + (pick.reply.longer ? '…' : ''));
    }
    const text = [current.text, ...lines].filter(Boolean).join('\n\n');
    if (text.length > 32000 || references.length > 20) return t('room.roomFull');
    const next = { ...current, text, references };
    draftsRef.current = { ...draftsRef.current, [key]: next };
    setDrafts(draftsRef.current);
    persistDraft('home', next);
    showHomeDraft();
    setToast(t('room.copied'));
    return '';
  };
  const guidance = bootstrap?.directions?.find(d => d.pageIds.includes(route.id));
  const desk = bootstrap && <DirectionDesk key={bootstrap.workspaceId + bootstrap.serviceInstanceId + route.id}
    workspace={bootstrap} page={route.id} navigate={navigate} stale={Boolean(syncError)}
    edit={editDirection} close={() => setDeskOpen(false)} />;
  return <div className={`app-shell ${sidebarHidden ? 'is-sidebar-collapsed' : ''}`}>
    <Navigation surface={surface} ready={Boolean(bootstrap)} go={openSurface}
      attention={!syncError && pages.some(p => p.status === 'error' || p.status === 'needs_attention')}
      activity={() => { setModal(null); setSidebarOpen(false); setPulseOpen(true); }} />
    <div className={'conversation-space' + (surface !== 'chat' && bootstrap ? ' is-away' : '')}>
    <Sidebar onFiles={() => openModal({ kind: 'materials' })} onLearning={() => openModal({ kind: 'learning' })} stale={Boolean(syncError)} bootstrap={bootstrap} sendingPages={sendingPages} sendErrors={sendErrors} activePageId={route.id} open={sidebarOpen} close={() => setSidebarOpen(false)} navigate={navigate} onSearch={() => openModal({ kind: 'picker', mode: 'search' })} onCreate={() => openModal({ kind: 'create' })} onSettings={() => openModal({ kind: 'settings' })} />
    <div className="workspace">
      <header className="topbar">
        <button className="icon-button nav-toggle" aria-label={t('app.toggleNavigation')} onClick={() => { if (window.matchMedia('(max-width: 760px)').matches) setSidebarOpen(previous => !previous); else setSidebarHidden(previous => !previous); }}><Icon name="menu" size={20} /></button>
        <nav className="breadcrumbs" aria-label={t('app.breadcrumb')}>
          {breadcrumbs.map((crumb, index) => <Fragment key={crumb.id}>
            {index > 0 ? <Icon name="chevron" size={14} /> : null}
            {crumb.id === route.id && crumb.id !== 'home' ? <span className="current-crumb" aria-current="page" title={pageTitle(crumb)}>{pageTitle(crumb)}</span> : <button className="crumb-ancestor" onClick={() => navigate(crumb.id)} title={pageTitle(crumb)}>{crumb.id === 'home' ? <Icon name="home" size={18} /> : null}<span>{pageTitle(crumb)}</span></button>}
          </Fragment>)}
        </nav>
        {(route.id !== 'home' || Boolean(route.origin) || Boolean(route.samePageReturn)) ? <button className="text-button return-to-thread" onClick={goBack} aria-label={t('app.back')}><Icon name="back" size={16} /><span className="return-label-long">{t('app.back')}</span><span className="return-label-short">{t('app.backShort')}</span></button> : null}
        <button className="icon-button desk-toggle" title={t(hideDesk ? 'dir.show' : 'dir.hide')}
          aria-label={t(hideDesk ? 'dir.show' : 'dir.hide')} aria-expanded={!hideDesk} onClick={() => setHideDesk(!hideDesk)}>
          <Icon name="panel" size={19} /></button>
        <button className="icon-button desk-mobile" aria-label={t('dir.drawer')} onClick={() => setDeskOpen(true)}>
          <Icon name="panel" size={20} /></button>
      </header>
      <main className="workspace-main" ref={main} onPointerDownCapture={recordInteraction}
        onFocusCapture={recordInteraction} onKeyDownCapture={recordInteraction} onWheelCapture={recordInteraction} onScroll={() => {
        if (!workspaceId) return;
        const key = `${workspaceId}-${route.id}-${route.serial}`;
        // A shorter cached or loading page can clamp the shared scroll box.
        // Do not save that transient position over the destination preference.
        if (restored.current !== key && interacted.current !== key) return;
        window.clearTimeout(scrollTimer.current);
        const id = route.id;
        const position = main.current?.scrollTop ?? 0;
        scrollTimer.current = window.setTimeout(() => savePosition(workspaceId, id, position), 120);
      }}>
        <div className="page-column">
          <section className={`page-heading ${route.id === 'home' ? 'home-heading' : 'work-heading'}`}>
            {route.id === 'home' ? <><h1 tabIndex={-1}>{t('app.heading')}</h1><p className="page-subtitle">{t('dir.homeHint')}</p></> : <>
              <h1 tabIndex={-1}><button className="editable-title" onClick={() => openModal({ kind: 'rename' })} title={t('app.rename')}>{view?.page.title ?? t('app.openingPage')}<Icon name="edit" size={21} /></button></h1>
              {sourcePage ? <p className="page-subtitle page-origin">{t('app.origin')} <SessionLink pageId={sourcePage.id} label={pageTitle(sourcePage)} navigate={navigate} targetMessageId={view?.page.sourceMessageId ?? undefined} /></p> : <p className="page-subtitle">{t('app.pageSubtitle')}</p>}
              {sourceExperience ? <p className="page-subtitle source-experience-state" role={sourceExperience.status === 'current' ? undefined : 'status'}>
                {t(sourceStatusKey, { revision: sourceExperience.revision, currentRevision: sourceExperience.currentRevision ?? sourceExperience.revision })}
                {sourcePage ? <> <SessionLink pageId={sourcePage.id} label={t('learning.openSourceWork')} navigate={navigate} /></> : null}
              </p> : null}
            </>}
            {bootstrap?.example ? <p className="mobile-workspace-status">{t('settings.exampleWorkspace')}</p> : null}
            {activity ? <div className="page-activity" role="status" aria-atomic="true"><span className={`activity-indicator tone-${activity.tone}`}><span className="activity-dot" aria-hidden="true" />{t(activity.labelKey)}</span>{['attention', 'error'].includes(activity.tone) ? <p className="page-activity-detail">{t(activity.detailKey, activity.detailParams)}</p> : null}{canSendAgain ? <button type="button" className="secondary-button send-again" onClick={() => void sendAgain()}>{t('status.sendAgain')}</button> : null}</div> : null}
            {sourceNotice ? <p className="conversation-note source-notice" role="status">{sourceNotice}</p> : null}
            {guidance && <button className="compact-direction" onClick={() => setDeskOpen(true)}>
              <span>{t('dir.title')} · v{guidance.version} · {guidance.pageIds.length} {t('sidebar.pages')}</span>
              <strong>{guidance.text}</strong><Icon name="chevron" size={17} /></button>}
            <PageUsage usage={view?.execution?.usage} />
          </section>
          {route.id === 'home' && bootstrap ? <HomeContinuations openLocalResult={(eventId, id, messageId) => {
            navigate(id, { pageId: 'home' }, messageId);
            pendingResult.current = { eventId, id, messageId, world: bootstrap.workspaceId, service: bootstrap.serviceInstanceId };
          }} pages={pages} workspaceId={bootstrap.workspaceId} serviceInstanceId={bootstrap.serviceInstanceId} readWorkspace={workspace.refreshBootstrap} navigate={navigate} /> : null}
          {error ? <div className="error-notice" role="alert"><span>{error}</span><button disabled={isRefreshing} onClick={() => { setError(''); refreshWorkspace().catch(problem => setError(errorText(problem))); }}>{t('app.retry')}</button></div> : null}
          {sendError && !error ? <div className="error-notice" role="alert"><span>{sendError}</span><button disabled={isRefreshing} onClick={() => { setSendErrors(previous => ({ ...previous, [draftKey]: '' })); refreshWorkspace().catch(problem => setError(errorText(problem))); }}>{t('app.retry')}</button></div> : null}
          {syncError && !error && !sendError ? <div className="error-notice sync-notice" role="status"><span>{syncError}</span><button disabled={isRefreshing} onClick={() => refreshWorkspace().catch(() => {})}>{isRefreshing ? t('app.checkingUpdates') : t('app.refreshUpdates')}</button></div> : null}
          {view ? <ExecutionStatus key={`exec-${route.id}`} view={view} applyView={applyView} /> : null}
          {view ? <CommandOutputs key={`commands-${workspaceId}/${route.id}`} view={view} /> : null}
          {view ? <WebSources key={`web-${workspaceId}/${route.id}`} view={view} navigate={navigate}
            onReviewExperience={() => openModal({ kind: 'learning' })}
            onContinueWork={experience => openModal({ kind: 'create', fromExperience: experience })} /> : null}
          {view ? <PageArtifacts key={`artifacts-${workspaceId}/${route.id}`} view={view} onUseInHome={view.page.kind === 'work' ? prepareArtifactHome : undefined} onUseInWork={pages.some(page => page.kind === 'work' && page.id !== view.page.id) ? artifact => openModal({ kind: 'picker', mode: 'artifact', artifact }) : undefined} onCreateWork={artifact => openModal({ kind: 'create', artifact })} onChanged={() => refreshPage(view.page.id)} /> : null}
          {view?.page.kind === 'work' ? <CollaboratorChoices key={`${workspaceId}/${route.id}`} pageId={route.id} pages={pages} navigate={navigate} /> : null}
          {view ? <Conversation targetMessageId={route.targetMessageId} onDirection={(text, messageId) => {
            if (bootstrap) editDirection(draftFor(bootstrap, route.id, text, messageId));
          }} view={view} pages={pages} navigate={navigate} onUseReportedFile={prepareArtifactHome} stale={Boolean(syncError)} onCreate={(message, sourceExcerpt, needsExactExcerpt) => openModal({ kind: 'create', message, sourceExcerpt, needsExactExcerpt })} onReference={message => openModal({ kind: 'picker', mode: 'reference', message })} onReturn={(message, selection, needsExactExcerpt) => openModal({ kind: 'return', message, content: selection, needsExactExcerpt, requestId: crypto.randomUUID() })} onTransfer={(message, excerpt) => openModal({ kind: 'transfer', message, excerpt, requestId: crypto.randomUUID() })} onSaveExample={bootstrap?.postureEnabled ? (message, content, needsExactExcerpt) => openModal({ kind: 'save-example', message, content, needsExactExcerpt }) : undefined} onResultFeedback={bootstrap?.postureEnabled ? (pageId, messageId, originMessageId) => openModal({ kind: 'learning', result: { pageId, messageId, originMessageId } }) : undefined} onHistory={beforeMessageId => openModal({ kind: 'history', beforeMessageId })} onFind={() => openModal({ kind: 'message-search' })} onMaterial={(materialId, pageId) => openModal({ kind: 'materials', materialId, pageId })} /> : loading ? <div className="loading-state" role="status"><span className="loading-dot" />{t('app.openingConversation')}</div> : null}
          {view?.tick?.status === 'running' && view.provider.configured ? <div className="tick-status" role="status">
            <span className="activity-indicator tone-active"><span className="activity-dot" aria-hidden="true" />{t('tick.running', { completed: view.tick.completed, target: view.tick.target })}</span>
            <button type="button" className="text-button" onClick={() => {
              if (!bootstrap) return;
              const id = route.id;
              api.stopTick(id, bootstrap).then(response => { applyView(response.view); setToast(t('tick.stopped')); })
                .catch(problem => setSendErrors(previous => ({ ...previous, [draftKey]: errorText(problem) })));
            }}>{t('tick.stop')}</button>
          </div> : null}
          {view?.page.kind === 'home' && !view.messages.length && pages.length === 1 && !draft.text && !draft.materials?.length && !draft.references.length && !loading ?
            <section className="first-step">
              <h2>{t('dir.start')}</h2>
              {(['draft', 'plan'] as const).map(kind => <button type="button" key={kind}
                onClick={() => {
                  changeDraft({ ...draft, text: t(kind === 'draft' ? 'dir.draftText' : 'dir.planText') });
                  input.current?.focus();
                }}><Icon name={kind === 'draft' ? 'edit' : 'star'} size={18} />
                <span>{t(kind === 'draft' ? 'dir.draft' : 'dir.plan')}</span><Icon name="chevron" size={15} /></button>)}
              <button type="button" onClick={() => openModal({ kind: 'materials' })}>
                <Icon name="books" size={18} /><span>{t('dir.reading')}</span><Icon name="chevron" size={15} /></button>
            </section> : null}
          {view && workspaceId ? <Composer draft={draft} onPasteFiles={pasteFiles} pastingImage={pastingPages[draftKey] === true} draftSaveFailed={draftSaveFailures[draftKey] === true} retryDraftSave={() => persistDraft(route.id, draft)} changeDraft={changeDraft} send={sendMessage} busy={sending} inputRef={input} pageTitle={view.page.title} pageKind={view.page.kind} provider={view.provider} onSettings={() => openModal({ kind: 'settings' })} onMaterials={() => openModal({ kind: 'materials' })} onInspectMaterial={materialId => openModal({ kind: 'materials', materialId, pageId: route.id })} onLink={() => { composerSelection.current = { start: input.current?.selectionStart ?? draft.text.length, end: input.current?.selectionEnd ?? draft.text.length }; openModal({ kind: 'picker', mode: 'compose' }); }} /> : null}
        </div>
      </main>
    </div>
    {!hideDesk && !deskOpen && <aside className="desk" aria-label={t('dir.title')}>{desk}</aside>}
    </div>
    {surface !== 'chat' && bootstrap && <Workroom workspace={bootstrap} shelf={shelf}
      key={bootstrap.workspaceId + bootstrap.serviceInstanceId + surface} surface={surface}
      navigate={navigate} edit={editDirection} stale={Boolean(syncError)}
      create={() => openModal({kind:'create'})} gather={gather} attach={prepareArtifactHome}/>}
    {deskOpen && <Dialog className="desk-sheet" title={t('dir.title')} onClose={() => setDeskOpen(false)}>{desk}</Dialog>}
    {editing && bootstrap && <DirectionEditor workspace={bootstrap} draft={editing} close={() => setEditing(null)}
      refresh={() => workspace.refreshBootstrap()} saved={() => { setEditing(null); setToast(t('dir.saved')); }} />}
    {pulseOpen && bootstrap ? <PulseActivity pageId={route.id} pages={pages}
      workspaceId={bootstrap.workspaceId} serviceInstanceId={bootstrap.serviceInstanceId}
      navigate={navigate} onChanged={() => { void refreshWorkspace().catch(() => {}); }}
      onClose={() => setPulseOpen(false)} /> : null}
    {toast ? <div className="toast" role="status"><Icon name="check" size={17} />{toast}</div> : null}
    {modal?.kind === 'create' ? <CreatePageDialog initial={modal.message} sourceExcerpt={modal.sourceExcerpt} needsExactExcerpt={modal.needsExactExcerpt} initialInstruction={modal.initialInstruction} fromExperience={modal.fromExperience} artifact={modal.artifact} ready={Boolean(workspaceId && bootstrap?.serviceInstanceId && !createNeedsReconnect)} retryConnection={createNeedsReconnect || (!workspaceId && error) ? retryCreateConnection : undefined} checkingConnection={isRefreshing} busy={busy} error={modalError || (!workspaceId ? error : '')} close={closeModal} create={createPage} /> : null}
    {modal?.kind === 'picker' ? <PagePickerDialog pages={modal.mode === 'search' ? pages : modal.mode === 'artifact' ? pages.filter(page => page.kind === 'work' && page.id !== modal.artifact.pageId) : pages.filter(page => page.id !== route.id)} mode={modal.mode} busy={busy} error={modalError} close={closeModal} select={selectPage} create={() => openModal({ kind: 'create', message: modal.mode === 'artifact' ? undefined : modal.message })} /> : null}
    {modal?.kind === 'return' ? <ReturnDialog initial={modal.content} sourceText={messageBody(modal.message)} needsExactExcerpt={modal.needsExactExcerpt} materials={modal.message.materials} sourceTitle={view?.page.title} busy={busy} error={modalError} close={closeModal} send={bringHome} /> : null}
    {modal?.kind === 'transfer' ? <TransferWorkDialog key={`${route.id}/${modal.message.id}`} excerpt={modal.excerpt}
      sourceTitle={view?.page.title} sourceText={messageBody(modal.message)}
      destinations={pages.filter(page => page.kind === 'work' && page.id !== route.id)}
      busy={busy} error={modalError} close={closeModal} send={transferWork}
       createNew={(sourceExcerpt, initialInstruction) => openModal({ kind: 'create', message: modal.message, sourceExcerpt, initialInstruction })} /> : null}
    {modal?.kind === 'rename' ? <RenameDialog initial={view?.page.title ?? ''} busy={busy} error={modalError} close={closeModal} rename={renamePage} /> : null}
    {modal?.kind === 'settings' ? <SettingsDialog bootstrap={bootstrap} close={closeModal} learning={() => openModal({ kind: 'learning' })} refresh={() => refreshWorkspace().then(() => setToast(t('app.connectionChecked'))).catch(problem => setToast(errorText(problem)))} /> : null}
    {modal?.kind === 'learning' ? <LearningDialog key={`${workspaceId}/${route.id}/${modal.result?.pageId ?? ''}/${modal.result?.messageId ?? ''}`} pageId={modal.result?.pageId ?? route.id} pageTitle={modal.result ? pages.find(page => page.id === modal.result!.pageId)?.title ?? t('dialogs.thisPage') : view?.page.title ?? t('dialogs.thisPage')} messages={view?.messages ?? []} focusedResultId={modal.result?.messageId} close={closeModal} navigate={modal.result ? (id, origin, messageId) => navigate(id, id !== route.id ? { pageId: route.id, messageId: modal.result?.originMessageId ?? modal.result?.messageId } : origin, messageId) : navigate} continueWebWork={experience => openModal({ kind: 'create', fromExperience: experience })} /> : null}
    {modal?.kind === 'save-example' ? <SaveExampleDialog key={`${workspaceId}/${route.id}/${modal.message.id}`} pageId={route.id} message={modal.message} initial={modal.content} needsExactExcerpt={modal.needsExactExcerpt} messages={view?.messages ?? []} close={closeModal} saved={() => openModal({ kind: 'learning' })} /> : null}
    {modal?.kind === 'history' ? <HistoryDialog key={`${workspaceId}/${route.id}`} pageId={route.id} beforeMessageId={modal.beforeMessageId} close={closeModal} navigate={navigate} /> : null}
    {modal?.kind === 'message-search' ? <MessageSearchDialog key={`${workspaceId}/${route.id}`} pageId={route.id} close={closeModal} navigate={navigate} /> : null}
    {modal?.kind === 'materials' && modal.materialId && bootstrap && workspaceId ? <MaterialDialog key={`${workspaceId}/${bootstrap.serviceInstanceId}`} identity={bootstrap} pageId={modal.pageId ?? route.id} materialId={modal.materialId} close={closeModal} browse={() => openModal({ kind: 'materials' })} pages={pages} navigate={navigate} /> : null}
    {modal?.kind === 'materials' && !modal.materialId && bootstrap && workspaceId ? <MaterialsDialog key={`${workspaceId}/${bootstrap.serviceInstanceId}/${route.id}/${route.serial}`} pageId={route.id} identity={bootstrap} pasteBusy={pastingPages[draftKey] === true} currentSelectedIds={() =>
      readCurrentDraft(workspaceId, route.id, draftsRef.current[draftKey] ?? EMPTY_DRAFT).materials?.map(item => item.id) ?? []} close={closeModal} add={(material, keepOpen = false) => {
      if (!composerDialogIsCurrent() || material.pageId !== route.id) return 'rejected';
      const current = readCurrentDraft(workspaceId, route.id, draftsRef.current[draftKey] ?? EMPTY_DRAFT);
      const materials = current.materials ?? [];
      if (!materials.some(item => item.id === material.id)) {
        if (materials.length >= 5) return 'rejected';
      }
      const next = materials.some(item => item.id === material.id) ? current : { ...current, materials: [...materials, { id: material.id, name: material.name }] };
      const saved = changeDraft(next);
      if (!keepOpen && saved) finishComposerDialog();
      return saved ? 'saved' : 'unsaved';
    }} /> : null}
  </div>;
}
