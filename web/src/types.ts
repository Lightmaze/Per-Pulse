import type { PageUsage } from './pageUsage';
export type ImageMetadata = { mime: 'image/png' | 'image/jpeg'; width: number; height: number };
/** Present when a large original is previewed as the scaled copy a model receives. */
export type PreviewSize = { width: number; height: number };
export type WorkspaceFileIdentity = { workspaceId: string; serviceInstanceId: string };
export type WorkspaceFileEntry = { name: string; path: string; kind: 'file' | 'directory'; bytes: number | null };
export type WorkspaceFileList = WorkspaceFileIdentity & {
  path: string; entries: WorkspaceFileEntry[]; truncated: boolean; nextCursor?: string | null;
  directoryChanged?: boolean; continuedAfterChange?: boolean; restartedDueToChange?: boolean;
  limit_bytes: number; scope: 'shared_native_workspace';
};
export type WorkspaceFile = WorkspaceFileIdentity & { path: string; content: string; bytes: number; sha256: string; format?: 'pdf_text' | 'image'; complete?: boolean; image?: ImageMetadata; previewImage?: PreviewSize; imageDataUrl?: string };
export type WorkspaceUpload = WorkspaceFileIdentity & { path: string; name: string; bytes: number; sha256: string; source: 'user_upload' };

export type PageSummary = {
  id: string;
  kind: 'home' | 'work';
  title: string;
  status: 'idle' | 'queued' | 'working' | 'needs_attention' | 'error';
  createdAt: string;
  updatedAt: string;
  sourcePageId: string | null;
  sourceMessageId: string | null;
  description: string;
};

export type PageReference = {
  id: string;
  sourcePageId: string;
  sourceMessageId: string | null;
  targetPageId: string;
  targetMessageId?: string;
  label: string;
  kind: 'created' | 'reference' | 'return' | 'transfer';
  createdAt: string;
};

export type PageSource = { role: 'user' | 'assistant' | 'system'; excerpt: string; instruction: string; edited: boolean };

export type OriginalFileReference = { pageId: string; artifactId: string; path: string; sha256: string; undone: boolean };

export type Message = {
  pageSource?: PageSource | null;
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  createdAt: string;
  status: string;
  sourcePageId: string | null;
  sourceMessageId: string | null;
  reportNote?: string;
  reportedArtifact?: OriginalFileReference;
  inputArtifact?: OriginalFileReference;
  references: PageReference[];
  materials?: Material[];
  materialSuffixLength?: number;
  replay?: {
    sources: { pageId: string; messageId: string; role: 'user' | 'assistant' }[];
    unavailableSources: number; selected: boolean; contentOffset: number;
    focus?: string;
  } | null;
};

export type ProviderState = {
  configured: boolean;
  model: string | null;
  label: 'Model configured' | 'No model configured';
  detail: string;
  workspaceActions: boolean;
  autoApplyEdits?: boolean;
};

export type ActionDetails = {
  actionId: string; turnId: string; toolName: string;
  arguments: Record<string, unknown>; argumentsTruncated: boolean; argumentsRedacted: boolean;
};
export type UncertainAction = ActionDetails & { status: 'uncertain' };
export type PendingAction = ActionDetails & {
  approvalId: string | null; expiresAt: string | null; canResolve: boolean; blockedReason: string | null;
};
export type ExecutionStep = { actionId: string; toolName: string; status: string; target: string | null };
export type CommandOutputStream = 'stdout' | 'stderr';
export type CommandOutputCapture = { sha256: string; savedBytes: number; observedBytes: number; complete: boolean };
export type CommandOutput = {
  actionId: string; turnId: string; createdAt: string; exitCode: number | null; commandLabel?: string;
  streams: Partial<Record<CommandOutputStream, CommandOutputCapture>>; error?: string;
};
export type CommandOutputRead = {
  kind: string; action_id: string; stream: CommandOutputStream; sha256: string;
  saved_bytes: number; observed_bytes: number; capture_complete: boolean;
  offset: number; next_offset: number | null; total_chars: number;
  offset_unit: string; encoding: string; redacted: boolean; content: string;
};
export type WebObservation = {
  pageId: string; actionId: string;
  source: { actionId: string; turnId: string; url: string; title: string; fetchedAt: string; truncated: boolean };
  content: string; textStart: number; textEnd: number; digest: string; readingNote: string;
};
export type PageExecution = {
  pageId: string; sessionId: string | null; turnId: string | null;
  status: 'idle' | 'working' | 'needs_attention' | 'error' | 'stopped';
  canCancel: boolean; pendingActions: PendingAction[]; pendingActionsTruncated: boolean;
  recoveryRequired: boolean; historicalUncertainty: boolean; updatedAt: string | null;
  failureCode?: string | null;
  providerWaiting?: boolean;
  steps?: ExecutionStep[];
  commandOutputs?: { items: CommandOutput[]; truncated: boolean };
  webSources?: { items: { actionId: string; turnId: string; url: string; title: string;
    fetchedAt: string; truncated: boolean }[]; truncated: boolean };
  uncertainActions: UncertainAction[];
  uncertainActionsTruncated: boolean;
  replay?: { sourceCount: number; focus?: string } | null;
  usage?: PageUsage | null;
};
export type Artifact = {
  id: string; pageId: string; path: string; sha256: string;
  version: string; beforeSha256: string | null; sessionId: string;
  turnId: string; actionId: string; changeId: string; checkpointId: string;
  operationId: string; createdAt: string; state: 'unchecked' | 'current' | 'changed' | 'unavailable';
  undone?: boolean;
};
export type ArtifactRead = {
  pageId: string; artifact: Artifact; state: 'current' | 'changed' | 'unavailable';
  content: string | null; observedSha256: string | null; bytes: number | null;
  redacted: boolean; truncated: boolean; downloadable: boolean; reason: string | null;
  limitBytes: number; previewLimitBytes: number;
};

export type Material = {
  id: string; pageId: string; name: string; path: string; bytes: number; sha256: string;
  createdAt: string; source: 'user_upload' | 'workspace_reference';
  /** Verified original upload, when this workspace reference is derived from one. */
  originPageId?: string; originMaterialId?: string;
  /** Only present when a receiving reference was verified against a native file action. */
  originArtifactPageId?: string; originArtifactId?: string;
};
export type MaterialList = { pageId: string; materials: Material[]; truncated: boolean; limitBytes: number };
export type MaterialRead = { material: Material; content: string; redacted: boolean; truncated: boolean; previewLimitBytes: number; downloadable: boolean; format?: 'pdf_text' | 'image'; complete?: boolean; image?: ImageMetadata; previewImage?: PreviewSize; imageDataUrl?: string };

export type CollaboratorOutcome = 'adopted' | 'revised' | 'discarded';

export type CollaboratorFeedbackScope = 'work' | 'collaborator';
export type CollaboratorFeedbackCurrent = {
  content: string; scope: CollaboratorFeedbackScope; withdrawn: boolean;
  revision: number; recorded_at: string; recorded_by: 'operator';
};
export type CollaboratorFeedbackView = {
  source: { work_id: string; record_id: string; result_event_id: string };
  revision: number;
  current: CollaboratorFeedbackCurrent | null;
  max_revisions: number;
};


export type AdaptiveWorkChoices = {
  workId: string; historyMayBeIncomplete: boolean;
  guidedConsultations: {
    recordId: string; workId: string; selectedName: string;
    resultMessageId: string | null; outcome: CollaboratorOutcome | null;
    guidance: {
      sourceWorkId: string; sourceRecordId: string; sourceMessageId: string | null;
      revision: number; content: string;
    }[];
  }[];
  choices: {
    recordId: string; workId: string; selectedExpertId: string; selectedName: string;
    resultMessageId: string | null; outcome: CollaboratorOutcome | null;
    changedFromReference: boolean; historyIncomplete: boolean;
    kind: 'operator_rated_outcome_proxy_not_quality_proof';
    candidates: { expertId: string; name: string; referenceWeight: number; choiceWeight: number }[];
    evidence: { recordId: string; sourceWorkId?: string; sourceMessageId: string | null; outcomeProxy: number }[];
  }[];
};

export type SourceExperienceStatus = {
  id: string; revision: number; currentRevision: number | null;
  status: 'current' | 'revised' | 'withdrawn' | 'unavailable';
};

export type PageView = {
  workspaceId: string;
  serviceInstanceId: string;
  page: PageSummary;
  sourceExperience?: SourceExperienceStatus | null;
  messages: Message[];
  references: PageReference[];
  backlinks: PageReference[];
  breadcrumbs: { id: string; title: string }[];
  provider: ProviderState;
  execution: PageExecution; artifacts: Artifact[]; artifactsTruncated: boolean;
  hasMore: boolean;
  historyBeforeMessageId: string | null;
  earlierSourceMessageId?: string | null;
  tick?: TickRun | null;
};

export type TickRun = {
  status: 'running' | 'complete' | 'stopped';
  reason: string | null;
  target: number;
  delivered: number;
  completed: number;
  startedAt: string;
  updatedAt: string;
};

export type MessageHistory = {
  pageId: string;
  messages: Message[];
  hasMore: boolean;
  beforeMessageId: string | null;
};

export type ResponseLanguage = 'auto' | 'en' | 'zh-CN';
export type WorkspaceSettings = { responseLanguage: ResponseLanguage };

export type Bootstrap = {
  directions?: Direction[];
  name: 'Per Pulse';
  version: string;
  workspaceId: string;
  serviceInstanceId: string;
  example: boolean;
  homeId: 'home';
  provider: ProviderState;
  pages: PageSummary[];
  settings: WorkspaceSettings;
  postureEnabled: boolean;
};

export type LessonCondition = string | { all: LessonCondition[] } | { any: LessonCondition[] } | { not: LessonCondition };
export type LessonVerdict = 'useful' | 'not_useful' | 'harmful' | 'withdrawn';
export type LessonShift = { understanding: string; candidates: string; delivery: string };
export type ExperienceMessageSource = {
  pageId: string; messageId: string; materials: Material[]; materialSuffixLength: number;
};
type ExperienceBase = {
  id: string;
  revision: number;
  title: string;
  scope: 'context' | 'subject';
  active: boolean;
  canEdit: boolean;
  canReport: boolean;
  sourcePageId: string | null;
  sourceRegime?: 'replay' | null;
  sourceKind?: 'reading' | 'command' | 'web';
  webSource?: { url: string; title: string; fetchedAt: string; digest: string; truncated: boolean; receiptId: string };
  commandSource?: { stream: 'stdout' | 'stderr'; exitCode: number; captureComplete: boolean };
  readingSource?: { path: string; digest: string; receiptId: string; observedAt: string };
  sourceAnchor?: { resultMessageId: string; feedbackMessageId?: string };
  activityOutcomeEligible?: boolean;
  record_type: 'observed_episode' | 'constructed_fixture';
  encounter?: { situation: string; action: string; outcome?: string };
  encounterSources?: Partial<Record<'situation' | 'action' | 'outcome', ExperienceMessageSource>>;
  source?: { source_message_id?: string; feedback_message_id?: string; capture_kind?: string;
    interpretation?: string; selector_evidence_class?: string; provider_evidence_class?: string; kind?: string };
  revisionSource?: { kind: string; selector_evidence_class?: string; resultMessageId?: string };
  feedback?: { verdict: string; evidence: string; evidenceSource?: ExperienceMessageSource; source?: {
    kind?: string; page_id?: string; relation?: string;
    result_message_id?: string; result_evidence_class?: string;
    result_execution_regime?: 'ordinary' | 'replay';
    report_scope?: 'result_only'; result_offered_revisions?: number[]; activity_outcome?: boolean;
  } }[];
};
export type PostureLesson = ExperienceBase & {
  representation?: 'lesson';
  lesson: string;
  conditions: LessonCondition;
  counterexamples: string[];
  shift: LessonShift;
};
export type PostureExample = ExperienceBase & {
  representation: 'example';
  excerpt: string;
  note: string;
};
export type PostureExperience = PostureLesson | PostureExample;
export type PostureView = { enabled: boolean; experiences: PostureExperience[] };

export type DraftReference = { targetPageId: string; targetMessageId?: string; label: string };
export type Draft = { text: string; references: DraftReference[]; materials?: Pick<Material, 'id' | 'name'>[]; pendingSend?: string };
export type NavigationOrigin = { pageId: string; messageId?: string; referenceId?: string };

export type PulseConnection = {
  id: string;
  source_center_id: string | null;
  target_center_id: string | null;
  sourcePageId: string | null;
  targetPageId: string | null;
  weight: number;
  kind: 'excitatory' | 'inhibitory';
  origin?: 'configured' | 'learned';
  factory_weight?: number | null;
  learned_weight?: number | null;
  learning_source_ids?: string[] | null;
  effectiveThreshold?: number;
  aboveThreshold?: boolean;
};

export type PulseActivation = {
  eventId: string;
  centerId: string | null;
  pageId: string | null;
  /** PageService-validated local message, not an inferred Kernel event. */
  messageId: string | null;
  /** Original settled answer, verified against this activation's native turn and page lineage. */
  resultMessageId?: string | null;
  kind: string;
  status: string;
  createdAt: string;
  sourceEventId: string | null;
  /** Original source message only when it belongs to the verified source page. */
  sourceMessageId: string | null;
  sourceCenterId: string | null;
  sourcePageId: string | null;
  deferredReason: string | null;
  ratedActivitySelection?: {
    activityId: string;
    prior: Record<string, number>;
    probabilities: Record<string, number>;
    evidenceCount: number;
  };
};

export type PulseRetainedAttention = {
  center_id: string | null;
  pageId: string | null;
  note: string;
  drive: number;
  revision: number;
  sourceTurnId: string | null;
  sourceActionId: string | null;
  sourceEventId: string | null;
  sourcePageId: string | null;
  sourceMessageId: string | null;
  operatorEditedAt: string | null;
};

/** The native World ledger for physical autonomous provider attempts, UTC weeks. */
export type WeeklyRequestUsage = {
  world_id: string;
  week: string;
  enabled: boolean;
  weekly_limit: number;
  held: number;
  consumed: number;
  remaining: number;
  attempts: number;
  states: {
    reserved: number;
    dispatched: number;
    completed: number;
    rejected: number;
    uncertain: number;
    abandoned: number;
  };
};

/** Model-selected local activity, projected from the native Context Body. */
export type PulseActivityPlan = {
  center_id: string | null;
  pageId: string | null;
  version: number;
  options: { id: string; kind: 'work' | 'rest'; weight: number; instruction?: string }[];
  selected: (({ id: string; kind: 'rest'; wake_at: string } |
    { id: string; kind: 'work'; remaining_steps: number }) & {
      outcome_preference?: { probabilities: Record<string, number>; evidence: unknown[] };
    }) | null;
  blocked: { status: string; eventId: string } | null;
  lastWake: { reason: 'human_input' | 'biological_clock'; plannedAt: string; observedAt: string; activityId: string;
    outcome_preference?: { prior: Record<string, number>; probabilities: Record<string, number>; evidence: unknown[] };
  } | null;
  sourceEventId: string;
  sourceActionId: string;
  sourceTurnId: string;
  sourcePageId: string | null;
  sourceMessageId: string | null;
};

export type PulseState = {
  enabled: boolean;
  adaptiveConnections?: boolean;
  paused: boolean;
  heldContexts: { center_id: string | null; pageId: string | null }[];
  retainedAttention: PulseRetainedAttention[];
  activityPlans?: PulseActivityPlan[];
  running: boolean;
  providerConfigured: boolean;
  budget: { limit: number; used: number; remaining: number; windowSeconds: number; unit: string; nextAdmissionAfter?: string | null };
  providerTokenBudget: {
    limit: number;
    charged: number;
    remaining: number;
    accountedTokens: number;
    unaccountedReservations: number;
    syntheticTokens: number;
    overrunTokens: number;
    trackedAdmissions: number;
    reservationPerAdmission: number;
    windowSeconds: number;
    unit: string;
    hardProviderSpendingCap: false;
  } | null;
  queue: { queued: number; running: number; oldestQueuedAt: string | null };
  /** Read-only original Kernel/Pulse ownership; no implied consent or priority. */
  workerCapacity?: {
    computeLimit: number; computeRunning: number; approvalHeld: number;
    attached: number; approvalParkedLimit: number; available: number;
  };
  /** Separate native user-stimulus queue; background queueByContext excludes it. */
  foregroundQueuedByPage?: { pageId: string; queued: number }[];
  /** Safe unfinished activity retained before a background queue entry exists. */
  pendingContinuationsByPage?: { pageId: string; count: number }[];
  // Derived from the same complete native queue, not the recent-events sample.
  queueByContext?: { center_id: string | null; pageId: string | null;
    queued: number; running: number; oldestQueuedAt: string | null;
    oldestQueuedDeferredReason?: string | null }[];
  contexts: { center_id: string | null; pageId: string | null; inhibition: number }[];
  connections: PulseConnection[];
  recentActivations: PulseActivation[];
};

/** Historical Home results are always source-checked original native answers. */
export type PulseHistoricalResult = {
  eventId: string;
  pageId: string;
  resultMessageId: string;
  kind: string;
  sourcePageId: string | null;
  sourceMessageId: string | null;
};

export type PulseResultHistory = {
  workspaceId: string;
  serviceInstanceId: string;
  results: PulseHistoricalResult[];
  nextBeforeSeq: number | null;
};

/** One native Pulse read bound to the World and the serving process. */
export type PulseObservation = {
  workspaceId: string;
  serviceInstanceId: string;
  pulse: PulseState;
};

export type Direction = {
  id: string; version: number; createdAt: string; text: string; pageIds: string[];
  source: { pageId: string; messageId: string } | null;
};
export type DirectionEdit = Omit<Direction, 'createdAt' | 'id'> & { id: string | null; requestId: string };

export type DirectionReply = { messageId: string; text: string; longer: boolean; createdAt: string };
export type DirectionResults = { pageId: string; before: DirectionReply | null; after: DirectionReply | null };

export type WorkResult = {
  pageId: string; reply: DirectionReply | null;
  artifacts: Artifact[]; artifactsTruncated: boolean; artifactsNextCursor: string | null;
};
