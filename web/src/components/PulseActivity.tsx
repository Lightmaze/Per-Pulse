import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api } from '../api';
import { useLanguage } from '../i18n';
import { PulseActivityRequestGate } from '../pulseActivityRequestGate';
import { activationMessageTarget, attentionSourceTarget, localActivityPlan, localRetainedAttention } from '../pulseAttention';
import { pulseActivityLabel } from '../pulseActivityLabels';
import { pulseAdmissionHold, pulseWorkerPressure } from '../pulseAdmission';
import { otherPendingPulseContexts, pulseQueueForPage } from '../pulseQueue';
import type { PageSummary, PulseState, WeeklyRequestUsage } from '../types';
import { Dialog } from './Dialog';
import type { Navigate } from './SessionLink';

type PageOption = { id: string; title: string };

function eventTime(value: string): string {
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? value : time.toLocaleString();
}

function shortId(value: string): string {
  return value.length > 18 ? value.slice(0, 16) + '…' : value;
}

export function PulseActivity({ pageId, pages, workspaceId, serviceInstanceId, navigate, onClose, onChanged }: {
  pageId: string;
  pages: PageSummary[];
  workspaceId: string;
  serviceInstanceId: string;
  navigate: Navigate;
  onClose: () => void;
  onChanged?: () => void;
}) {
  const { t, pageTitle } = useLanguage();
  const [pulse, setPulse] = useState<PulseState | null>(null);
  const [weekly, setWeekly] = useState<WeeklyRequestUsage | null>(null);
  const [weeklyLimit, setWeeklyLimit] = useState('20');
  const weeklyLimitDirty = useRef(false);
  const [error, setError] = useState('');
  const [identityChanged, setIdentityChanged] = useState(false);
  const [busy, setBusy] = useState(false);
  const [target, setTarget] = useState('');
  const [kind, setKind] = useState<'excitatory' | 'inhibitory'>('excitatory');
  const gate = useRef(new PulseActivityRequestGate()).current;
  const options: PageOption[] = [{ id: 'home', title: t('app.home') }, ...pages
    .filter(page => page.id !== 'home').map(page => ({ id: page.id, title: pageTitle(page) }))];
  const validIds = new Set(options.map(page => page.id));
  const availableTargets = options.filter(page => page.id !== pageId);

  const reload = useCallback(async (signal?: AbortSignal, preserveError = false) => {
    const ticket = gate.beginRead();
    if (!ticket) return; // A PATCH owns the visible state until it settles.
    try {
      const [observation, { usage }] = await Promise.all([
        api.pulseObservation(signal), api.weeklyUsage(signal),
      ]);
      if (!signal?.aborted && gate.acceptsRead(ticket)) {
        if (observation.workspaceId !== workspaceId || observation.serviceInstanceId !== serviceInstanceId
            || usage.world_id !== workspaceId) {
          setPulse(null);
          setWeekly(null);
          setIdentityChanged(true);
          setError(t('pulse.workspaceChanged'));
          return;
        }
        setPulse(observation.pulse);
        setWeekly(usage);
        if (!weeklyLimitDirty.current) setWeeklyLimit(String(usage.weekly_limit || 20));
        setIdentityChanged(false);
        if (!preserveError) setError('');
      }
    } catch (problem) {
      if (!signal?.aborted && gate.acceptsRead(ticket) && !preserveError) {
        setError(problem instanceof Error ? problem.message : t('pulse.readError'));
      }
    }
  }, [gate, workspaceId, serviceInstanceId, t]);

  useEffect(() => {
    const controller = new AbortController();
    void reload(controller.signal);
    const timer = window.setInterval(() => { void reload(controller.signal); }, 10000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [reload]);

  const act = async (call: () => Promise<{ pulse: PulseState }>) => {
    if (!gate.beginWrite()) return; // Also prevent duplicate clicks before React rerenders.
    setBusy(true);
    setError('');
    let unconfirmed = false;
    try {
      const result = await call();
      setPulse(result.pulse);
      setTarget('');
    } catch (problem) {
      if (problem instanceof ApiError && problem.code === 'pulse_workspace_changed') {
        // Do not continue from the stale Activity operator context.
        setPulse(null);
        setIdentityChanged(true);
        setError(t('pulse.workspaceChanged'));
      } else {
        // A network failure can hide an already-committed mutation. Re-read
        // native status rather than claiming this action definitely failed.
        unconfirmed = true;
        const detail = problem instanceof Error ? problem.message : t('pulse.confirmUnknown');
        setError(t('pulse.confirm', { detail }));
      }
    } finally {
      gate.finishWrite();
      setBusy(false);
      if (unconfirmed) void reload(undefined, true);
    }
  };

  const saveWeekly = async (enabled: boolean, beginPractice = false, keepCurrentLimit = false) => {
    if (!gate.beginWrite()) return;
    // Pause has no weeklyLimit at all: the server preserves the latest World
    // policy even if another tab changed it after our most recent read.
    const requestedLimit = Number(weeklyLimit);
    if (!keepCurrentLimit && (!Number.isSafeInteger(requestedLimit) || requestedLimit < 1 || requestedLimit > 100000)) {
      gate.finishWrite();
      setError(t('pulse.weeklyInvalid'));
      return;
    }
    setBusy(true);
    setError('');
    let unconfirmed = false;
    try {
      const identity = { workspaceId, serviceInstanceId };
      const result = beginPractice
        ? await api.beginAutonomousPractice(requestedLimit, identity)
        : await api.setWeeklyUsage(enabled, keepCurrentLimit ? undefined : requestedLimit, identity);
      if (result.usage.world_id !== workspaceId) {
        setWeekly(null);
        setPulse(null);
        setIdentityChanged(true);
        setError(t('pulse.workspaceChanged'));
      } else {
        setWeekly(result.usage);
        weeklyLimitDirty.current = false;
        setWeeklyLimit(String(result.usage.weekly_limit));
        if (beginPractice) onChanged?.();
      }
    } catch (problem) {
      if (problem instanceof ApiError && problem.code === 'pulse_workspace_changed') {
        setPulse(null);
        setWeekly(null);
        setIdentityChanged(true);
        setError(t('pulse.workspaceChanged'));
      } else {
        unconfirmed = true;
        const detail = problem instanceof Error ? problem.message : t('pulse.confirmUnknown');
        setError(t('pulse.confirm', { detail }));
      }
    } finally {
      gate.finishWrite();
      setBusy(false);
      if (unconfirmed) void reload(undefined, true);
    }
  };

  const nameFor = (id: string | null, centerId?: string | null) => {
    if (id && validIds.has(id)) return options.find(page => page.id === id)?.title ?? id;
    if (id === null && centerId !== null && centerId !== undefined) return t('pulse.earlier', { id: shortId(centerId) });
    return t('pulse.unknown');
  };

  const jump = (id: string | null, messageId?: string) => {
    if (!id || !validIds.has(id)) return;
    onClose();
    navigate(id, id === pageId ? undefined : { pageId }, messageId);
  };

  const identity = { workspaceId, serviceInstanceId };
  const edges = pulse?.connections.filter(edge => edge.sourcePageId === pageId) ?? [];
  const incoming = pulse?.connections.filter(edge => edge.targetPageId === pageId) ?? [];
  // Model-retained notes are private to their original local context, not a
  // global cross-Work summary. An unknown older center stays unresolved.
  const retained = localRetainedAttention(pulse, pageId);
  const plan = localActivityPlan(pulse, pageId);
  const planSource = plan ? attentionSourceTarget(plan, validIds) : null;
  const lastWake = pulse?.activityPlans?.find(entry => entry.pageId === pageId)?.lastWake;
  const recent = pulse?.recentActivations ?? [];
  const thisPageHeld = pulse?.heldContexts.some(held => held.pageId === pageId) ?? false;
  const admissionHold = pulse ? pulseAdmissionHold(pulse) : null;
  const localBacklog = pulseQueueForPage(pulse, pageId);
  const otherBacklogs = otherPendingPulseContexts(pulse, pageId);
  const retainedContinuations = pulse?.pendingContinuationsByPage ?? [];
  const localContinuation = retainedContinuations.find(entry => entry.pageId === pageId);
  const otherContinuations = retainedContinuations.filter(entry => entry.pageId !== pageId && validIds.has(entry.pageId));
  const workerCapacity = pulse?.workerCapacity;
  const workerPressure = pulse ? pulseWorkerPressure(pulse, pageId) : false;
  // A page summary only proves attention is needed; it does not certify the
  // specific pending native action. The original Work alone owns decisions.
  const reviewPages = pages.filter(page => page.id !== pageId && page.status === 'needs_attention');
  // Older servers do not have partial-failure usage receipts. A receipt is a
  // proven lower bound, not a full provider bill or a released reservation.
  const budgetEvidence = pulse?.providerTokenBudget;
  const partialKnown = budgetEvidence && 'partialKnownTokens' in budgetEvidence
    && typeof budgetEvidence.partialKnownTokens === 'number'
    ? budgetEvidence.partialKnownTokens : 0;
  const partialExcess = budgetEvidence && 'partialKnownExcessTokens' in budgetEvidence
    && typeof budgetEvidence.partialKnownExcessTokens === 'number'
    ? budgetEvidence.partialKnownExcessTokens : 0;

  return <Dialog title={t('pulse.title')} onClose={onClose} className="pulse-activity-dialog">
    <p className="dialog-description">{t('pulse.description')}</p>
    {error ? <p className="form-error" role="alert"><span>{error}</span> {identityChanged
      ? <button className="text-button" type="button" onClick={() => window.location.reload()}>{t('pulse.reloadWorkspace')}</button>
      : <button className="text-button" type="button" onClick={() => void reload()}>{t('pulse.retry')}</button>}</p> : null}
    {!pulse ? <p role="status" className="pulse-activity-empty">{t('pulse.reading')}</p> : <>
      <section className="pulse-activity-section" aria-label={t('pulse.background')}>
        <div className="pulse-activity-heading">
          <h3>{t('pulse.background')}</h3>
          <button className="text-button" type="button" onClick={() => void reload()}>{t('pulse.refresh')}</button>
          <button className="text-button" type="button" disabled={busy || !pulse.enabled}
            onClick={() => void act(() => api.setPulsePaused(!pulse.paused, identity))}>
            {pulse.paused ? t('pulse.resumeBg') : t('pulse.pauseBg')}
          </button>
        </div>
        <div className="pulse-activity-heading">
          <h3>{t('pulse.current')}</h3>
          <button className="text-button" type="button" disabled={busy || !pulse.enabled}
            onClick={() => void act(() => api.setPulseContextPaused(pageId, !thisPageHeld, identity))}>
            {thisPageHeld ? t('pulse.resumePage') : t('pulse.holdPage')}
          </button>
        </div>
        <p className="pulse-activity-detail">
          {thisPageHeld ? t('pulse.held') : t('pulse.holdInfo')}
        </p>
        <p className="pulse-activity-summary" role="status">{pulse.paused && pulse.enabled ? t('pulse.paused') : pulse.running ? t('pulse.continuing') : pulse.enabled ? t('pulse.enabled') : t('pulse.disabled')} · {t('pulse.queue', { queued: pulse.queue.queued, running: pulse.queue.running })}</p>
        <p className="pulse-activity-detail">{t('pulse.localQueue', {
          queued: localBacklog?.queued ?? 0, running: localBacklog?.running ?? 0,
        })}</p>
        {localContinuation ? <p className="pulse-activity-detail" role="status">
          {t('pulse.retainedContinuation', { count: localContinuation.count })}
        </p> : null}
        {localBacklog?.oldestQueuedDeferredReason ? <p className="pulse-activity-detail">
          {t('pulse.waiting', { reason: pulseActivityLabel(t, 'reason', localBacklog.oldestQueuedDeferredReason) })}
        </p> : null}
        {admissionHold ? <p className="pulse-activity-detail">{t(admissionHold === 'hourly_count'
          ? pulse.budget.limit === 0 ? 'pulse.admissionCountDisabled' : 'pulse.admissionCountHeld'
          : pulse.providerTokenBudget?.limit === 0 ? 'pulse.admissionTokensDisabled' : 'pulse.admissionTokensHeld')}</p> : null}
        {admissionHold === 'hourly_count' && pulse.budget.nextAdmissionAfter
          ? <p className="pulse-activity-detail">{t('pulse.admissionCountOpens', {
            time: eventTime(pulse.budget.nextAdmissionAfter),
          })}</p> : null}
        <details className="pulse-activity-disclosure">
          <summary>{t('pulse.hourlyDetails')}</summary>
          <p className="pulse-activity-detail">{t('pulse.budget', { remaining: pulse.budget.remaining, limit: pulse.budget.limit })}</p>
        {pulse.providerTokenBudget ? <>
          <p className="pulse-activity-detail">{t('pulse.tokens', {
            charged: pulse.providerTokenBudget.charged,
            limit: pulse.providerTokenBudget.limit,
            accounted: pulse.providerTokenBudget.accountedTokens,
            reserved: pulse.providerTokenBudget.unaccountedReservations,
            remaining: pulse.providerTokenBudget.remaining,
          })}</p>
          {partialKnown > 0 ? <p className="pulse-activity-detail">{t('pulse.tokensPartial', {
            known: partialKnown, extra: partialExcess,
          })}</p> : null}
          {pulse.providerTokenBudget.overrunTokens > 0 ?
            <p className="pulse-activity-detail">{t('pulse.tokensOverrun', { overrun: pulse.providerTokenBudget.overrunTokens })}</p> : null}
          <p className="pulse-activity-detail">{t('pulse.tokensCaveat')}</p>
        </> : null}
        </details>
        {pulse.queue.oldestQueuedAt ? <p className="pulse-activity-detail">{t('pulse.oldest', { time: eventTime(pulse.queue.oldestQueuedAt) })}</p> : null}
        {!pulse.providerConfigured ? <p className="pulse-activity-detail">{t('pulse.noProvider')}</p> : null}
      </section>
      {plan ? <section className="pulse-activity-section" aria-label={t('pulse.planTitle')}>
        <h3>{t('pulse.planTitle')}</h3>
        <p className="pulse-activity-detail">{t('pulse.planInfo')}</p>
        {plan.selected?.kind === 'rest' ? <>
          <p className="pulse-activity-summary">{t('pulse.planRest', { id: plan.selected.id })}</p>
          <p className="pulse-activity-detail">{t('pulse.planWake')}{' '}
            <time dateTime={plan.selected.wake_at}>{eventTime(plan.selected.wake_at)}</time></p>
        </> : plan.selected?.kind === 'work' ?
          <p className="pulse-activity-summary">{t('pulse.planWork', { id: plan.selected.id, steps: plan.selected.remaining_steps })}</p>
          : <p className="pulse-activity-summary">{t('pulse.planAwaiting')}</p>}
        {plan.blocked ? <p className="pulse-activity-detail">{t('pulse.waiting', {
          reason: plan.blocked.status === 'awaiting_native_continuation' ? t('pulse.planContinuation')
            : pulseActivityLabel(t, 'status', plan.blocked.status),
        })}</p> : null}
        <details className="pulse-activity-disclosure">
          <summary>{t('pulse.planChoices', { count: plan.options.length })}</summary>
          <ul className="pulse-activity-list">{plan.options.map(option => <li key={option.id}>
            <p className="pulse-activity-detail">{option.id} · {t(option.kind === 'rest' ? 'pulse.planRestChoice' : 'pulse.planWorkChoice')} · {t('pulse.planWeight', { weight: option.weight })}</p>
            {plan.selected?.outcome_preference ? <p className="pulse-activity-detail">{t('pulse.planLearnedProbability', { probability: (100 * (plan.selected.outcome_preference.probabilities[option.id] ?? 0)).toFixed(1) })}</p> : null}
            {option.instruction ? <p className="pulse-activity-thought">{option.instruction}</p> : null}
          </li>)}</ul>
        </details>
        {planSource ? <button className="pulse-activity-link" type="button"
          onClick={() => jump(planSource.pageId, planSource.messageId)}>
          {t(planSource.messageId ? 'pulse.thoughtsOpenSource' : 'pulse.thoughtsOpenPage')}
        </button> : <p className="pulse-activity-detail">{t('pulse.thoughtsUnavailable')}</p>}
      </section> : null}
      {lastWake ? <section className="pulse-activity-section" aria-label={t('pulse.lastRestTitle')}>
        <h3>{t('pulse.lastRestTitle')}</h3>
        <p className="pulse-activity-detail">{t(lastWake.reason === 'human_input'
          ? 'pulse.planHumanWake' : 'pulse.planClockWake', { time: eventTime(lastWake.observedAt) })}</p>
        {lastWake.outcome_preference ? <details className="pulse-activity-disclosure">
          <summary>{t('pulse.ratedSelection', { id: lastWake.activityId, count: lastWake.outcome_preference.evidence.length })}</summary>
          <ul className="pulse-activity-list">{Object.entries(lastWake.outcome_preference.probabilities).map(([id, probability]) =>
            <li key={id} className="pulse-activity-detail">{t('pulse.ratedProbability', {
              id, prior: (100 * (lastWake.outcome_preference!.prior[id] ?? 0)).toFixed(1),
              probability: (100 * probability).toFixed(1),
            })}</li>)}</ul>
        </details> : null}
      </section> : null}
      {weekly ? <section className="pulse-activity-section" aria-label={t('pulse.weeklyTitle')}>
        <h3>{t('pulse.weeklyTitle')}</h3>
        <p className="pulse-activity-detail">{t('pulse.weeklyDescription')}</p>
        <p className="pulse-activity-summary" role="status">{weekly.enabled
          ? t('pulse.weeklyStatus', { used: weekly.consumed, held: weekly.held, remaining: weekly.remaining, limit: weekly.weekly_limit })
          : t('pulse.weeklyOff')}</p>
        {weekly.states.uncertain > 0 ? <p className="pulse-activity-detail">{t('pulse.weeklyUncertain', {
          count: weekly.states.uncertain,
        })}</p> : null}
        <div className="allowance-controls">
          <label className="pulse-activity-detail">{t('pulse.weeklyLimit')}
            <input type="number" min={1} max={100000} step={1} value={weeklyLimit}
              disabled={busy || identityChanged}
              onChange={event => { weeklyLimitDirty.current = true; setWeeklyLimit(event.target.value); }} />
          </label>
          <button className="secondary-button" type="button" disabled={busy || identityChanged}
            onClick={() => void saveWeekly(weekly.enabled)}>{t('pulse.weeklySave')}</button>
        </div>
        <div className="practice-controls">
          <p>{t(weekly.enabled ? 'dir.pauseHint' : 'dir.startHint')}</p>
          <button type="button" className={weekly.enabled ? 'secondary-button' : 'primary-button'}
            disabled={busy || identityChanged || (!weekly.enabled && (!pulse.providerConfigured || !pulse.enabled))}
            onClick={() => void saveWeekly(!weekly.enabled, !weekly.enabled, weekly.enabled)}>
            {weekly.enabled ? t('pulse.weeklyDisable') : t('pulse.weeklyEnable')}
          </button>
        </div>
      </section> : null}
      {workerPressure && workerCapacity ? <section className="pulse-activity-section" aria-label={t('pulse.slotPressureTitle')}>
        <h3>{t('pulse.slotPressureTitle')}</h3>
        <p role="status" className="pulse-activity-detail">{t('pulse.slotPressure', {
          attached: workerCapacity.attached, parked: workerCapacity.approvalHeld,
        })}</p>
        {reviewPages.length ? <ul className="pulse-activity-list">{reviewPages.map(page =>
          <li key={page.id}><button type="button" className="pulse-activity-link"
            onClick={() => jump(page.id)}>{t('pulse.inspectAttention', { title: nameFor(page.id) })}</button></li>
        )}</ul> : <p className="pulse-activity-detail">{t('pulse.noAttentionPages')}</p>}
      </section> : null}
      {otherContinuations.length ? <section className="pulse-activity-section" aria-label={t('pulse.retainedElsewhere')}>
        <h3>{t('pulse.retainedElsewhere')}</h3>
        <ul className="pulse-activity-list">{otherContinuations.map(entry =>
          <li key={entry.pageId}>
            <button className="pulse-activity-link" type="button" onClick={() => jump(entry.pageId)}>{nameFor(entry.pageId)}</button>
            <span className="pulse-activity-detail"> · {t('pulse.retainedContinuation', { count: entry.count })}</span>
          </li>)}</ul>
      </section> : null}
      {otherBacklogs.length ? <section className="pulse-activity-section" aria-label={t('pulse.otherBacklogs')}>
        <h3>{t('pulse.otherBacklogs')}</h3>
        <p className="pulse-activity-detail">{t('pulse.otherBacklogsInfo')}</p>
        <ul className="pulse-activity-list">{otherBacklogs.map(entry =>
          <li key={entry.center_id ?? 'home'}>
            {entry.pageId && validIds.has(entry.pageId)
              ? <button className="pulse-activity-link" type="button"
                  onClick={() => jump(entry.pageId)}>{nameFor(entry.pageId)}</button>
              : <span>{nameFor(entry.pageId, entry.center_id)}</span>}
            <span className="pulse-activity-detail"> · {t('pulse.queue', {
              queued: entry.queued, running: entry.running,
            })}</span>
            {entry.oldestQueuedDeferredReason ? <span className="pulse-activity-detail">
              {t('pulse.waiting', { reason: pulseActivityLabel(t, 'reason', entry.oldestQueuedDeferredReason) })}
            </span> : null}
            {entry.oldestQueuedAt ? <span className="pulse-activity-detail">
              {t('pulse.oldest', { time: eventTime(entry.oldestQueuedAt) })}
            </span> : null}
          </li>)}</ul>
      </section> : null}
      <section className="pulse-activity-section" aria-label={t('pulse.thoughts')}>
        <h3>{t('pulse.thoughts')}</h3>
        <p className="pulse-activity-detail">{t('pulse.thoughtsInfo')}</p>
        {!retained.length ? <p className="pulse-activity-empty">{t('pulse.thoughtsNone')}</p> :
          <ul className="pulse-activity-list">{retained.map(entry => {
            const source = attentionSourceTarget(entry, validIds);
            return <li key={entry.center_id ?? 'home'}>
              <p className="pulse-activity-thought">{entry.note || t('pulse.thoughtsReleased')}</p>
              {entry.note ? <span className="pulse-activity-detail">{t('pulse.thoughtsDrive', { drive: entry.drive.toFixed(2) })}</span> : null}
              {entry.sourceEventId ? <>
                {source
                  ? <button className="pulse-activity-link" type="button"
                      onClick={() => jump(source.pageId, source.messageId)}>
                      {t(source.messageId ? 'pulse.thoughtsOpenSource' : 'pulse.thoughtsOpenPage')}
                    </button>
                  : <span className="pulse-activity-detail">{t('pulse.thoughtsUnavailable')}</span>}
                <span className="pulse-activity-identity" title={entry.sourceEventId}>{t('pulse.source', { id: shortId(entry.sourceEventId) })}</span>
                {entry.sourceActionId ? <span className="pulse-activity-identity" title={entry.sourceActionId}>{t('pulse.thoughtsAction', { id: shortId(entry.sourceActionId) })}</span> : null}
              </> : null}
            </li>;
          })}</ul>}
      </section>
      <details className="pulse-activity-disclosure pulse-activity-connections">
        <summary>{t('pulse.manageConnections', { count: incoming.length + edges.length })}</summary>
      <section className="pulse-activity-section" aria-label={t('pulse.incomingConnections')}>
        <h3>{t('pulse.incomingConnections')}</h3>
        <p className="pulse-activity-detail">{t('pulse.incomingInfo')}</p>
        {!incoming.length ? <p className="pulse-activity-empty">{t('pulse.noIncoming')}</p> : <ul className="pulse-activity-list">
          {incoming.map(edge => <li key={edge.id}>
            {edge.sourcePageId && validIds.has(edge.sourcePageId)
              ? <button className="pulse-activity-link" type="button" onClick={() => jump(edge.sourcePageId)}>{nameFor(edge.sourcePageId)}</button>
              : <span>{nameFor(edge.sourcePageId, edge.source_center_id)}</span>}
            <span> → {edge.kind === 'inhibitory' ? t('pulse.settles') : t('pulse.excites')}</span>
            {edge.origin === 'learned' ? <span className="pulse-activity-detail">{t(edge.aboveThreshold === false ? 'pulse.formingConnection' : 'pulse.learnedConnection')}</span> : null}
            {edge.sourcePageId && validIds.has(edge.sourcePageId) ? <button className="text-button" type="button" disabled={busy}
              aria-label={t('pulse.removeIncoming', { page: nameFor(edge.sourcePageId) })}
              onClick={() => void act(() => api.disconnectPulse(edge.sourcePageId!, pageId, identity))}>{t('pulse.remove')}</button> : null}
          </li>)}
        </ul>}
      </section>
      <section className="pulse-activity-section" aria-label={t('pulse.connections')}>
        <h3>{t('pulse.connections')}</h3>
        <p className="pulse-activity-detail">{t('pulse.connectionsInfo')}</p>
        {pulse?.adaptiveConnections ? <p className="pulse-activity-detail">{t('pulse.learningInfo')}</p> : null}
        {!edges.length ? <p className="pulse-activity-empty">{t('pulse.noEdges')}</p> : <ul className="pulse-activity-list">
          {edges.map(edge => <li key={edge.id}>
            <span>{edge.kind === 'inhibitory' ? t('pulse.settles') : t('pulse.excites')} → </span>
            {edge.targetPageId && validIds.has(edge.targetPageId)
              ? <button className="pulse-activity-link" onClick={() => jump(edge.targetPageId)}>{nameFor(edge.targetPageId)}</button>
              : <span>{nameFor(edge.targetPageId, edge.target_center_id)}</span>}
            {edge.origin === 'learned' ? <span className="pulse-activity-detail">{t(edge.aboveThreshold === false ? 'pulse.formingConnection' : 'pulse.learnedConnection')}</span> : null}
            {edge.targetPageId && validIds.has(edge.targetPageId) ?
              <button className="text-button" type="button" disabled={busy} onClick={() => void act(() => api.disconnectPulse(pageId, edge.targetPageId!, identity))}>{t('pulse.remove')}</button> : null}
          </li>)}
        </ul>}
        {availableTargets.length ? <form className="pulse-activity-add" onSubmit={event => {
          event.preventDefault();
          if (!busy && target && validIds.has(target)) void act(() => api.connectPulse(pageId, target, kind, identity));
        }}>
          <label htmlFor="pulse-target">{t('pulse.connectTo')}</label>
          <select id="pulse-target" value={target} onChange={event => setTarget(event.target.value)}>
            <option value="">{t('pulse.choose')}</option>
            {availableTargets.map(page => <option key={page.id} value={page.id}>{page.title}</option>)}
          </select>
          <label htmlFor="pulse-kind">{t('pulse.influence')}</label>
          <select id="pulse-kind" value={kind} onChange={event => setKind(event.target.value as 'excitatory' | 'inhibitory')}>
            <option value="excitatory">{t('pulse.excite')}</option>
            <option value="inhibitory">{t('pulse.inhibit')}</option>
          </select>
          <button className="secondary-button" type="submit" disabled={busy || !target}>{t('pulse.connect')}</button>
        </form> : null}
      </section>
      </details>
      <section className="pulse-activity-section" aria-label={t('pulse.recent')}>
        <h3>{t('pulse.recent')}</h3>
        {!recent.length ? <p className="pulse-activity-empty">{t('pulse.none')}</p> : <ol className="pulse-activity-list">
          {recent.slice(0, 12).map(activity => <li key={activity.eventId}>
            <div className="pulse-activity-event">
              {activity.pageId && validIds.has(activity.pageId)
                ? <button className="pulse-activity-link" type="button" onClick={() => {
                    const location = activationMessageTarget(activity, validIds, 'receiver');
                    if (location) jump(location.pageId, location.messageId);
                  }}>{nameFor(activity.pageId)} · {t(activity.messageId === activity.eventId ? 'pulse.openActivityMessage' : activity.status === 'settled' && activity.resultMessageId ? 'pulse.openActivityResult' : 'pulse.openActivityPage')}</button>
                : <span>{nameFor(activity.pageId, activity.centerId)}</span>}
              <span className="pulse-activity-state" title={activity.status}>{pulseActivityLabel(t, "status", activity.status)}</span>
            </div>
            <span className="pulse-activity-detail">{eventTime(activity.createdAt)} · <span title={activity.kind}>{pulseActivityLabel(t, "kind", activity.kind)}</span></span>
            {activity.deferredReason ? <span className="pulse-activity-detail">{t('pulse.waiting', { reason: pulseActivityLabel(t, 'reason', activity.deferredReason) })}</span> : null}
            {activity.sourceEventId ? <span className="pulse-activity-detail">{t('pulse.from')} {activity.sourcePageId && validIds.has(activity.sourcePageId)
              ? <button className="pulse-activity-link" type="button" onClick={() => {
                  const location = activationMessageTarget(activity, validIds, 'source');
                  if (location) jump(location.pageId, location.messageId);
                }}>{nameFor(activity.sourcePageId)} · {t(activity.sourceMessageId === activity.sourceEventId ? 'pulse.openSourceMessage' : 'pulse.openSourcePage')}</button>
              : <span>{nameFor(activity.sourcePageId, activity.sourceCenterId)}</span>}
              <span className="pulse-activity-identity" title={activity.sourceEventId}>{t('pulse.source', { id: shortId(activity.sourceEventId) })}</span>
            </span> : null}
            {activity.pageId === pageId && activity.ratedActivitySelection ? <details className="pulse-activity-disclosure">
              <summary>{t('pulse.ratedSelection', { id: activity.ratedActivitySelection.activityId, count: activity.ratedActivitySelection.evidenceCount })}</summary>
              <ul className="pulse-activity-list">{Object.entries(activity.ratedActivitySelection.probabilities).map(([id, probability]) =>
                <li key={id} className="pulse-activity-detail">{t('pulse.ratedProbability', {
                  id, prior: (100 * (activity.ratedActivitySelection!.prior[id] ?? 0)).toFixed(1),
                  probability: (100 * probability).toFixed(1),
                })}</li>)}</ul>
            </details> : null}
            <span className="pulse-activity-identity" title={activity.eventId}>{t('pulse.event', { id: shortId(activity.eventId) })}</span>
          </li>)}
        </ol>}
      </section>
    </>}
  </Dialog>;
}
