// Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import { Fragment, useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { useLanguage, type Translate } from '../i18n';
import type { ExperienceMessageSource, LessonCondition, LessonShift, LessonVerdict, Message, PostureExperience, PostureView } from '../types';
import { Dialog } from './Dialog';
import { CopyButton } from './CopyButton';
import type { Navigate } from './SessionLink';
import { messageBody } from '../messageBody';
import { conditionIssue } from '../lessonConditions';
import { ConditionEditor } from './ConditionEditor';

function ExperienceSourceLink({ source, pageId, navigate }: {
  source: ExperienceMessageSource; pageId: string; navigate: Navigate;
}) {
  const { t } = useLanguage();
  return <div className="encounter-files">
    {source.materials.length ? <p className="lesson-note">{t('materials.attached')}: {source.materials.map(material => material.name).join(', ')}</p> : null}
    <button className="text-button" onClick={() => navigate(source.pageId, source.pageId !== pageId ? { pageId } : undefined, source.messageId)}>{t('learning.openSourceMessage')}</button>
  </div>;
}

function SourceEncounter({ experience, pageId, navigate }: {
  experience: PostureExperience; pageId: string; navigate: Navigate;
}) {
  const { t } = useLanguage();
  const fields = [['situation', 'learning.situation'], ['action', 'learning.encounterAction'], ['outcome', 'learning.outcome']] as const;
  return <dl>{fields.map(([field, label]) => {
    const content = experience.encounter?.[field];
    const source = experience.encounterSources?.[field];
    return <Fragment key={field}><dt>{t(label)}</dt><dd>
      {content === undefined ? t('learning.noFollowup') : messageBody({ content, materialSuffixLength: source?.materialSuffixLength })}
      {source ? <ExperienceSourceLink source={source} pageId={pageId} navigate={navigate} /> : null}
    </dd></Fragment>;
  })}</dl>;
}

function describeCondition(value: LessonCondition, t: Translate): string {
  if (typeof value === 'string') return value;
  if ('not' in value) return t('learning.except', { condition: describeCondition(value.not, t) });
  const all = 'all' in value;
  const children = all ? value.all : value.any;
  return children.map(child => typeof child === 'string' ? child : `(${describeCondition(child, t)})`).join(t(all ? 'learning.all' : 'learning.any'));
}

type LessonRevision = { active?: boolean; scope?: 'context' | 'subject'; lesson?: string; note?: string; conditions?: LessonCondition; counterexamples?: string[]; shift?: LessonShift };

function Experience({ experience, pageId, results, focusedResultId, busy, hidden, revise, feedback, navigate, continueWebWork }: {
  experience: PostureExperience; pageId: string; busy: boolean; hidden: boolean;
  results: Message[];
  focusedResultId?: string;
  revise: (experience: PostureExperience, changes: LessonRevision, evidence?: string) => Promise<void>;
  feedback: (experience: PostureExperience, verdict: LessonVerdict, evidence: string, resultMessageId?: string, resultOnly?: boolean, activityOutcome?: boolean) => Promise<void>;
  navigate: Navigate;
  continueWebWork: (selected: { id: string; title: string; excerpt: string }) => void;
}) {
  const { t } = useLanguage();
  const example = experience.representation === 'example' ? experience : undefined;
  const lesson = experience.representation === 'example' ? undefined : experience;
  const [evidence, setEvidence] = useState('');
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedbackRevision, setFeedbackRevision] = useState(experience.revision);
  const [resultMessageId, setResultMessageId] = useState(focusedResultId ?? '');
  const [resultOnly, setResultOnly] = useState(false);
  const [activityOutcome, setActivityOutcome] = useState(false);
  const [refineOpen, setRefineOpen] = useState(false);
  const [refineRevision, setRefineRevision] = useState(experience.revision);
  const [lessonDraft, setLessonDraft] = useState(lesson?.lesson ?? '');
  const [conditionDraft, setConditionDraft] = useState<LessonCondition>(lesson?.conditions ?? '');
  const [noteDraft, setNoteDraft] = useState(example?.note ?? '');
  const [exceptionDraft, setExceptionDraft] = useState(lesson?.counterexamples.join('\n') ?? '');
  const [shiftDraft, setShiftDraft] = useState<LessonShift>({ understanding: '', candidates: '', delivery: '', ...lesson?.shift });
  const [refineEvidence, setRefineEvidence] = useState('');
  // A refreshed projection must not lend its version to fields drafted from an
  // older experience. Keep the draft until the person explicitly reloads it.
  const refinementStale = refineOpen && refineRevision !== experience.revision;
  const refinedLesson = lessonDraft.trim();
  const refinedExceptions = exceptionDraft.split(/\r?\n/).map(value => value.trim()).filter(Boolean);
  const refinedShift = {
    understanding: shiftDraft.understanding.trim(),
    candidates: shiftDraft.candidates.trim(),
    delivery: shiftDraft.delivery.trim(),
  };
  const validRefinement = example ? new TextEncoder().encode(noteDraft.trim()).length <= 4000 : Boolean(refinedLesson) && refinedLesson.length <= 4000
    && conditionIssue(conditionDraft) === null
    && refinedExceptions.length >= 1 && refinedExceptions.length <= 8
    && refinedExceptions.every(value => value.length <= 2000)
    && Object.values(refinedShift).every(value => value.length > 0 && value.length <= 2400);
  const changedRefinement = example ? noteDraft.trim() !== example.note : refinedLesson !== lesson?.lesson
    || JSON.stringify(conditionDraft) !== JSON.stringify(lesson?.conditions)
    || JSON.stringify(refinedExceptions) !== JSON.stringify(lesson?.counterexamples)
    || Object.keys(refinedShift).some(key => refinedShift[key as keyof typeof refinedShift] !== lesson?.shift[key as keyof typeof refinedShift]);
  const beginRefinement = () => {
    setRefineRevision(experience.revision);
    setNoteDraft(example?.note ?? '');
    setLessonDraft(lesson?.lesson ?? '');
    setConditionDraft(lesson?.conditions ?? '');
    setExceptionDraft(lesson?.counterexamples.join('\n') ?? '');
    setShiftDraft({ understanding: '', candidates: '', delivery: '', ...lesson?.shift });
    setRefineEvidence('');
    setRefineOpen(true);
  };
  const submitRefinement = async () => {
    if (refinementStale) return;
    await revise({ ...experience, revision: refineRevision }, example ? { note: noteDraft.trim() } : { lesson: refinedLesson, conditions: conditionDraft, counterexamples: refinedExceptions, shift: refinedShift }, refineEvidence.trim() || undefined);
    setRefineEvidence('');
    setRefineOpen(false);
  };
  const selectedReply = example && experience.source?.capture_kind === 'operator_selected_example'
    && ((experience.record_type === 'observed_episode'
        && ['native_result_example', 'native_user_followup'].includes(experience.source?.kind ?? ''))
      || (experience.record_type === 'constructed_fixture'
        && experience.source?.kind === 'synthetic_runtime_observation'
        && ['TEST_DOUBLE', 'EXPLICIT_MOCK'].includes(experience.source?.provider_evidence_class ?? '')));
  const originalId = experience.sourceAnchor?.resultMessageId ?? experience.source?.source_message_id;
  const correctionId = experience.sourceAnchor?.feedbackMessageId ?? experience.source?.feedback_message_id;
  const rateOriginal = Boolean(experience.activityOutcomeEligible && originalId && resultMessageId === originalId);
  // Inspect the original Work without losing the receiving Work's place or draft.
  // Same-page source links need no new return origin.
  const sourceOrigin = experience.sourcePageId && experience.sourcePageId !== pageId ? { pageId } : undefined;
  const feedbackStale = feedbackRevision !== experience.revision;
  const toggleFeedback = () => {
    if (!feedbackOpen && !evidence.trim() && (!resultMessageId || focusedResultId)) setFeedbackRevision(experience.revision);
    setFeedbackOpen(value => !value);
  };
  const submit = async (verdict: LessonVerdict) => {
    if (feedbackStale) return;
    await feedback({ ...experience, revision: feedbackRevision }, verdict, evidence.trim(), resultMessageId || undefined, resultOnly, rateOriginal && activityOutcome);
    setEvidence(''); setResultMessageId(focusedResultId ?? ''); setResultOnly(false); setActivityOutcome(false); setFeedbackOpen(false);
  };
  return <article hidden={hidden} className={`lesson ${experience.active ? '' : 'lesson-paused'}`}>
    <div className="lesson-heading"><h3>{experience.title}</h3><span>{t(experience.active ? 'learning.active' : 'learning.paused')} · v{experience.revision}</span></div>
    {experience.sourceRegime === 'replay' ? <p className="lesson-note replay-saved">{t('replay.saved')}</p> : null}
    {experience.sourceKind === 'reading' ? <p className="lesson-note">{t('learning.readingExample')}</p> : null}
    {experience.sourceKind === 'web' ? <p className="lesson-note">{t('learning.webExample')}</p> : null}
    {experience.commandSource ? <p className="lesson-note">{t('learning.commandExample')} {t('learning.commandExit', { code: experience.commandSource.exitCode })}{!experience.commandSource.captureComplete ? ` ${t('learning.commandIncomplete')}` : ''}</p> : null}
    {example ? <div className="saved-example">
      <p className="lesson-scope">{t('learning.example')}</p>
      <pre tabIndex={0} aria-label={t('learning.excerpt')}><code>{example.excerpt}</code></pre>
      <CopyButton text={example.excerpt} label={t('learning.copyExample')} />
      {example.note ? <p>{example.note}</p> : null}
      <p className="lesson-note">{t('learning.exampleJudgment')}</p>
    </div> : <p>{lesson?.lesson}</p>}
    <p className="lesson-scope">{t(experience.scope === 'subject' ? 'learning.shared' : 'learning.local')}{experience.record_type === 'constructed_fixture' ? ` · ${t('learning.fixture')}` : ''}</p>
    {lesson ? <details><summary>{t('learning.when')}</summary><p>{describeCondition(lesson.conditions, t)}</p><h4>{t('learning.exclude')}</h4><ul>{lesson.counterexamples.map((value, index) => <li key={index}>{value}</li>)}</ul><h4>{t('learning.changes')}</h4><dl><dt>{t('learning.understanding')}</dt><dd>{lesson.shift.understanding}</dd><dt>{t('learning.actions')}</dt><dd>{lesson.shift.candidates}</dd><dt>{t('learning.delivery')}</dt><dd>{lesson.shift.delivery}</dd></dl></details> : null}
    {(experience.encounter || (experience.sourcePageId && (originalId || correctionId))) ? <details>
      <summary>{t('learning.source')}</summary>
      {experience.readingSource ? <div className="lesson-note">
        <p>{t('learning.readingSource')}: {experience.readingSource.path}</p>
        <p>{t('learning.readingVersion')}</p>
        <details><summary>{t('learning.readingDetails')}</summary>
          <p>SHA-256: {experience.readingSource.digest}</p>
          <p>{experience.readingSource.observedAt}</p>
          <p>{experience.readingSource.receiptId}</p>
        </details>
      </div> : null}
      {experience.webSource ? <div className="lesson-note">
        <p>{t('learning.webSource')}: <a href={experience.webSource.url} target="_blank" rel="noopener noreferrer">{experience.webSource.title || experience.webSource.url}</a></p>
        <p>{t('learning.webVersion')}{experience.webSource.truncated ? ` ${t('learning.webPartial')}` : ''}</p>
        <details><summary>{t('learning.readingDetails')}</summary>
          <p>{experience.webSource.url}</p>
          <p>SHA-256: {experience.webSource.digest}</p>
          <p>{experience.webSource.fetchedAt}</p>
          <p>{experience.webSource.receiptId}</p>
        </details>
      </div> : null}
      {experience.encounter ? <SourceEncounter experience={experience} pageId={pageId} navigate={navigate} /> : <p className="lesson-scope">{t('learning.sourcePrivate')}</p>}
      {experience.revisionSource?.kind === 'model_reinterpreted_example' ? <div className="lesson-note">
        <p>{t('learning.pulseRefinement')}{['TEST_DOUBLE', 'EXPLICIT_MOCK'].includes(experience.revisionSource.selector_evidence_class ?? '') ? ` ${t('learning.testInterpretation')}` : ''}</p>
        {experience.sourcePageId && experience.revisionSource.resultMessageId ? <button className="text-button" onClick={() => navigate(experience.sourcePageId!, sourceOrigin, experience.revisionSource!.resultMessageId!)}>{t('learning.openRefinement')}</button> : null}
      </div> : null}
      {experience.sourcePageId ? <div className="lesson-actions">
        {originalId ? <button className="text-button" onClick={() => navigate(experience.sourcePageId!, sourceOrigin, originalId)}>{t(experience.sourceKind === 'command' ? 'learning.commandTurn' : experience.sourceKind === 'reading' ? 'learning.readingTurn' : experience.sourceKind === 'web' ? 'learning.webTurn' : 'learning.original')}</button> : null}
        {correctionId ? <button className="text-button" onClick={() => navigate(experience.sourcePageId!, sourceOrigin, correctionId)}>{t('learning.correction')}</button> : null}
      </div> : null}
    </details> : null}
    {experience.feedback?.length ? <details><summary>{t('learning.later', { count: experience.feedback.length })}</summary>{experience.feedback.map((entry, index) => {
      // Only original-owner feedback includes the private report source. A
      // receiving Work never receives this history or these navigation links.
      const reportedPage = entry.source?.kind === 'operator_report' && entry.source.relation === 'shared_recipient'
        && entry.source.page_id && entry.source.page_id !== pageId ? entry.source.page_id : null;
      const resultPage = entry.source?.kind === 'operator_report' && entry.source.result_message_id
        ? entry.source.page_id : null;
      return <div key={index} className="lesson-feedback-evidence"><p><strong>{entry.verdict === 'useful' ? t('learning.verdictUseful') : entry.verdict === 'not_useful' ? t('learning.verdictNotUseful') : entry.verdict === 'harmful' ? t('learning.verdictHarmful') : entry.verdict === 'revised' ? t('learning.verdictRevised') : entry.verdict === 'withdrawn' ? t('learning.verdictWithdrawn') : entry.verdict.replaceAll('_', ' ')}</strong> · {messageBody({ content: entry.evidence, materialSuffixLength: entry.evidenceSource?.materialSuffixLength })}
        {resultPage ? <> · <button type="button" className="text-button" onClick={() => navigate(resultPage, resultPage !== pageId ? { pageId } : undefined, entry.source!.result_message_id)}>{t('learning.reportedResult')}</button>
          {['TEST_DOUBLE', 'EXPLICIT_MOCK'].includes(entry.source?.result_evidence_class ?? '') ? <> · {t('learning.resultFixture')}</> : null}
          {entry.source?.result_execution_regime === 'replay' ? <> · {t('replay.result')}</> : null}
          {entry.source?.report_scope === 'result_only' ? <> · {t('learning.resultOnlyRecorded')}</> : null}
          {entry.source?.activity_outcome ? <> · {t('learning.activityOutcomeRecorded')}</> : null}
          {entry.source?.result_offered_revisions?.length ? <> · {t('learning.resultOfferedVersions', { versions: entry.source.result_offered_revisions.map(version => `v${version}`).join(', ') })}</> : null}
        </> : reportedPage ? <> · <button type="button" className="text-button" onClick={() => navigate(reportedPage, { pageId })}>{t('learning.reportedWork')}</button></> : null}
      </p>{entry.evidenceSource ? <ExperienceSourceLink source={entry.evidenceSource} pageId={pageId} navigate={navigate} /> : null}</div>;
    })}</details> : null}
    {!focusedResultId && experience.canEdit ? <div className="lesson-actions">
      <button className="secondary-button" disabled={busy} onClick={() => { void revise(experience, { active: !experience.active }).catch(() => {}); }}>{t(experience.active ? (example ? 'learning.pauseExample' : 'learning.pause') : 'learning.resume')}</button>
      <button className="secondary-button" disabled={busy} onClick={() => { void revise(experience, { scope: experience.scope === 'context' ? 'subject' : 'context' }).catch(() => {}); }}>{t(experience.scope === 'context' ? 'learning.share' : 'learning.keepLocal')}</button>
      <button className="text-button" disabled={busy || refineOpen} onClick={beginRefinement}>{t(example ? 'learning.refineExample' : 'learning.refine')}</button>
    </div> : !focusedResultId && experience.sourcePageId && !experience.sourceAnchor ? <button className="text-button" onClick={() => navigate(experience.sourcePageId!, sourceOrigin)}>{t('learning.editSource')}</button> : null}
    {!focusedResultId && experience.active && experience.scope === 'subject' && experience.canEdit
      && experience.sourcePageId === pageId
      && ((lesson && (experience.source?.capture_kind === 'operator_selected_correction'
          || experience.source?.interpretation === 'model_proposed_lesson_from_user_followup'))
        || selectedReply
        || (example && (experience.record_type === 'observed_episode'
          || (experience.record_type === 'constructed_fixture'
              && (experience.sourceKind === 'reading' || experience.sourceKind === 'command')
              && (experience.source?.selector_evidence_class === 'TEST_DOUBLE'
                  || experience.source?.selector_evidence_class === 'EXPLICIT_MOCK')))
          && (experience.sourceKind === 'reading' || experience.sourceKind === 'command'
              || (experience.sourceKind === 'web'
                  && experience.source?.capture_kind === 'operator_selected_web_example')))) ? <div className="lesson-actions">
      <button type="button" className="secondary-button" disabled={busy}
        onClick={() => continueWebWork({ id: experience.id, title: experience.title, excerpt: example?.excerpt ?? lesson?.lesson ?? '' })}>
        {t('learning.continueWebWork')}
      </button>
    </div> : null}
    {experience.canReport ? <div className="lesson-actions"><button type="button" className="text-button" disabled={busy} onClick={toggleFeedback}>{t('learning.giveFeedback')}</button></div> : null}
    {refineOpen && experience.canEdit ? <div className="lesson-feedback">
      <p className="lesson-note">{t(example ? 'learning.refineExampleHelp' : 'learning.refineHelp')}</p>
      {refinementStale ? <div className="form-error" role="alert">
        <p>{t('learning.refinementStale')}</p>
        <button className="secondary-button" disabled={busy} onClick={beginRefinement}>{t('learning.reloadRefinement')}</button>
      </div> : null}
      {example ? <>
        <label className="field-label" htmlFor={`refine-note-${experience.id}`}>{t('learning.exampleNote')}</label>
        <textarea id={`refine-note-${experience.id}`} rows={4} value={noteDraft} maxLength={4000} disabled={busy} onChange={event => setNoteDraft(event.target.value)} />
        {!validRefinement ? <p className="form-error">{t('learning.noteLong')}</p> : null}
      </> : <>
      <label className="field-label" htmlFor={`refine-lesson-${experience.id}`}>{t('learning.refineLesson')}</label>
      <textarea id={`refine-lesson-${experience.id}`} rows={3} value={lessonDraft} maxLength={4000} disabled={busy} onChange={event => setLessonDraft(event.target.value)} />
      <ConditionEditor id={`refine-conditions-${experience.id}`} value={conditionDraft} onChange={setConditionDraft} disabled={busy} />
      <label className="field-label" htmlFor={`refine-exceptions-${experience.id}`}>{t('learning.refineExceptions')}</label>
      <textarea id={`refine-exceptions-${experience.id}`} rows={3} value={exceptionDraft} maxLength={16000} disabled={busy} onChange={event => setExceptionDraft(event.target.value)} />
      <details className="lesson-refinement-shift">
        <summary>{t('learning.refineEffect')}</summary>
        <p className="lesson-note">{t('learning.refineEffectHelp')}</p>
        {(['understanding', 'candidates', 'delivery'] as const).map(field => <div key={field}>
          <label className="field-label" htmlFor={`refine-${field}-${experience.id}`}>
            {t(field === 'understanding' ? 'learning.understanding' : field === 'candidates' ? 'learning.actions' : 'learning.delivery')}
          </label>
          <textarea id={`refine-${field}-${experience.id}`} rows={2} value={shiftDraft[field]} maxLength={2400}
            disabled={busy} onChange={event => setShiftDraft(current => ({ ...current, [field]: event.target.value }))} />
        </div>)}
      </details>
      </>}
      <label className="field-label" htmlFor={`refine-evidence-${experience.id}`}>{t('learning.refineEvidence')}</label>
      <textarea id={`refine-evidence-${experience.id}`} rows={2} value={refineEvidence} maxLength={1500} disabled={busy} onChange={event => setRefineEvidence(event.target.value)} placeholder={t('learning.refineEvidenceHint')} />
      <div className="lesson-actions">
        <button className="secondary-button" disabled={busy || refinementStale || !validRefinement || !changedRefinement} onClick={() => { void submitRefinement().catch(() => {}); }}>{t('learning.saveRefinement')}</button>
        <button className="text-button" disabled={busy} onClick={() => setRefineOpen(false)}>{t('learning.cancelRefinement')}</button>
      </div>
    </div> : null}
    {experience.scope === 'subject' && experience.canEdit ? <p className="lesson-note">{t(example ? 'learning.exampleSharingNote' : 'learning.sharingNote')}</p> : null}
    {feedbackOpen && experience.canReport ? <div className="lesson-feedback">
      {!experience.canEdit ? <p className="lesson-note">{t('learning.receivingFeedbackNote')}</p> : null}
      {feedbackStale ? <div className="form-error" role="alert">
        <p>{t('learning.feedbackStale', { from: feedbackRevision, to: experience.revision })}</p>
        <button type="button" className="secondary-button" disabled={busy} onClick={() => setFeedbackRevision(experience.revision)}>{t('learning.reviewFeedbackRevision')}</button>
      </div> : null}
      <label className="field-label" htmlFor={`feedback-${experience.id}`}>{t('learning.changed')}</label>
      <textarea id={`feedback-${experience.id}`} rows={3} value={evidence} maxLength={1500} disabled={busy} onChange={event => setEvidence(event.target.value)} placeholder={t('learning.feedbackPlaceholder')} />
      <label className="field-label" htmlFor={`feedback-result-${experience.id}`}>{t('learning.selectResult')}</label>
      <select id={`feedback-result-${experience.id}`} value={resultMessageId} disabled={busy || Boolean(focusedResultId)} aria-describedby={`feedback-result-help-${experience.id}`} onChange={event => { setResultMessageId(event.target.value); setActivityOutcome(false); if (!event.target.value) setResultOnly(false); }}>
        {!focusedResultId ? <option value="">{t('learning.noResult')}</option> : null}
        {experience.activityOutcomeEligible && originalId && !results.some(message => message.id === originalId) && !focusedResultId ? <option value={originalId}>{t('learning.originalActivityResult')}</option> : null}
        {results.map((message, index) => <option key={message.id} value={message.id}>{index + 1}. {message.content.replace(/\s+/g, ' ').slice(0, 120)}</option>)}
      </select>
      <p className="lesson-note" id={`feedback-result-help-${experience.id}`}>{t(focusedResultId ? 'learning.focusedResultHelp' : 'learning.resultHelp')}</p>
      {resultMessageId ? <label className="field-label"><input type="checkbox" checked={resultOnly} disabled={busy} onChange={event => { setResultOnly(event.target.checked); if (!event.target.checked) setActivityOutcome(false); }} /> {t('learning.resultOnly')}</label> : null}
      {rateOriginal ? <label className="field-label"><input type="checkbox" checked={activityOutcome} disabled={busy} onChange={event => { setActivityOutcome(event.target.checked); if (event.target.checked) setResultOnly(true); }} /> {t('learning.activityOutcome')}</label> : null}
      <div className="lesson-actions">
        <button className="secondary-button" disabled={busy || feedbackStale || !evidence.trim()} onClick={() => void submit('useful').catch(() => {})}>{t('learning.helped')}</button>
        <button className="secondary-button" disabled={busy || feedbackStale || !evidence.trim()} onClick={() => void submit('not_useful').catch(() => {})}>{t('learning.noBenefit')}</button>
        <button className="secondary-button" disabled={busy || feedbackStale || !evidence.trim()} onClick={() => void submit('harmful').catch(() => {})}>{t(resultOnly ? 'learning.hurtResultOnly' : 'learning.hurt')}</button>
        {!focusedResultId && experience.canEdit && experience.active && !resultOnly ? <button className="secondary-button" disabled={busy || feedbackStale || !evidence.trim()} onClick={() => void submit('withdrawn').catch(() => {})}>{t('learning.withdraw')}</button> : null}
      </div>
    </div> : null}
  </article>;
}

export function LearningDialog({ pageId, pageTitle, messages, focusedResultId, close, navigate, continueWebWork }: { pageId: string; pageTitle: string; messages: Message[]; focusedResultId?: string; close: () => void; navigate: Navigate; continueWebWork: (selected: { id: string; title: string; excerpt: string }) => void }) {
  const { t, errorText } = useLanguage();
  const [view, setView] = useState<PostureView | null>(null);
  // Keep the error code so an interface-language switch updates the message
  // without refetching, retrying a write, or clearing a person's report.
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const writing = useRef(false);
  const [refreshing, setRefreshing] = useState(true);
  const [version, setVersion] = useState(0);
  const [search, setSearch] = useState('');
  const [focusedResult, setFocusedResult] = useState<Message | null>(null);
  const [focusedReadFailed, setFocusedReadFailed] = useState(false);
  const results = focusedResultId ? (focusedResult ? [focusedResult] : []) : messages.filter(message => message.role === 'assistant' && message.status === 'settled');
  // Search only content eligible for sharing, never private encounters or feedback.
  const needle = search.trim().toLocaleLowerCase();
  const visibleExperiences = (view?.experiences ?? []).filter(item => (!focusedResultId || item.canReport) && (!needle || (item.representation === 'example' ? [item.title, item.excerpt, item.note] : [
    item.title, item.lesson, JSON.stringify(item.conditions), ...item.counterexamples,
    item.shift.understanding, item.shift.candidates, item.shift.delivery,
  ]).some(value => value.toLocaleLowerCase().includes(needle))));
  const visibleIds = new Set(visibleExperiences.map(item => item.id));
  useEffect(() => {
    const controller = new AbortController();
    // Keep mounted editors while refreshing after a version conflict. Their
    // typed report and selected result still belong to this page. App keys this
    // dialog by World/page, so neither drafts nor late writes cross contexts.
    setRefreshing(true); setError('');
    const source = focusedResultId ? api.page(pageId, controller.signal, focusedResultId).then(page => {
      const result = page.page.id === pageId && page.messages.find(message => message.id === focusedResultId && message.role === 'assistant' && message.status === 'settled');
      if (!result) throw new Error(t('learning.focusedResultUnavailable'));
      return result;
    }) : Promise.resolve(null);
    Promise.all([api.posture(pageId, controller.signal), source]).then(([next, result]) => {
      if (!controller.signal.aborted) { setView(next); setFocusedResult(result); setFocusedReadFailed(false); }
    }).catch(problem => {
      if (!controller.signal.aborted) {
        setError(problem instanceof Error ? problem : t('learning.readError'));
        if (focusedResultId) setFocusedReadFailed(true);
      }
    }).finally(() => { if (!controller.signal.aborted) setRefreshing(false); });
    return () => controller.abort();
  }, [pageId, version, focusedResultId]);

  const update = async (operation: () => Promise<{ experience: PostureExperience }>) => {
    if (writing.current || refreshing || focusedReadFailed) throw new Error('Refresh the original result before sending feedback.');
    writing.current = true;
    setBusy(true); setError('');
    try {
      const response = await operation();
      setView(current => current ? { ...current, experiences: current.experiences.map(item => item.id === response.experience.id ? response.experience : item) } : current);
    } catch (problem) {
      setError(problem instanceof Error ? problem : t('learning.updateError'));
      throw problem;
    } finally { writing.current = false; setBusy(false); }
  };
  return <Dialog title={t('learning.title')} className="learning-dialog" onClose={() => { if (!busy) close(); }}>
    <p className="dialog-description">{t('learning.description', { page: pageTitle })}</p>
    {focusedResult ? <div className="lesson-note"><strong>{t('learning.feedbackOnResult')}</strong><p>{messageBody(focusedResult).slice(0, 240)}</p></div> : null}
    <button className="text-button" disabled={busy || refreshing} onClick={() => { setRefreshing(true); setVersion(value => value + 1); }}>{t('learning.refresh')}</button>
    {error ? <div className="form-error" role="alert">{errorText(error)}{focusedReadFailed ? <p>{t('learning.focusedResultRetry')}</p> : null}</div> : null}
    {refreshing ? <p role="status">{t('learning.loading')}</p> : null}
    {view && !view.enabled ? <p>{t('learning.disabled')}</p> : null}
    {view?.enabled && !view.experiences.length ? <div className="lessons-empty"><h3>{t('learning.emptyTitle')}</h3><p>{t('learning.emptyHelp')}</p><p>{t('learning.emptyModel')}</p></div> : null}
    {view?.enabled && view.experiences.length > 0 ? <div className="lesson-search">
      <label className="field-label" htmlFor="lesson-search">{t('learning.search')}</label>
      <input id="lesson-search" type="search" autoComplete="off" value={search} onChange={event => setSearch(event.target.value)} placeholder={t('learning.searchHint')} />
    </div> : null}
    {view?.enabled && view.experiences.length > 0 && !visibleExperiences.length ? <p className="lesson-note" role="status">{t('learning.noMatches')}</p> : null}
    {/* Filtering only hides authorized lessons; unmounting their editors would
        discard unsent reports and refinements when the search changes. */}
    {(!focusedResultId || focusedResult) ? (view?.experiences ?? []).filter(experience => !focusedResultId || experience.canReport).map(experience => <Experience key={experience.id} experience={experience} pageId={pageId} results={results} focusedResultId={focusedResultId} busy={busy || refreshing || focusedReadFailed} hidden={!visibleIds.has(experience.id)} navigate={navigate} continueWebWork={continueWebWork}
      revise={(item, changes, evidence) => update(() => api.reviseExperience(pageId, item, changes, evidence))}
      feedback={(item, verdict, evidence, resultMessageId, resultOnly, activityOutcome) => update(() => api.experienceFeedback(pageId, item, verdict, evidence, resultMessageId, resultOnly, activityOutcome))} />) : null}
  </Dialog>;
}
