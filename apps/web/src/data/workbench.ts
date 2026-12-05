// The one interface the screens use for data. `api.ts` implements it on the generated client in
// @kittum/contracts; `mock/` implements it on recorded fixtures for the unit tests. Calls that
// depend on who asks take `as`, the reviewer's actor ID, which the API sends as
// `X-Kittum-Reviewer` (a stand-in until the API has authentication).
import * as Data from "effect/Data";
import * as Effect from "effect/Effect";

import type {
  Acceptance,
  AdjudicationItem,
  AdjudicationResult,
  Adjustment,
  Anchor,
  Answer,
  AppraisableReport,
  Appraisal,
  AppraisalScreen,
  ArtifactCheck,
  AsOf,
  Assertion,
  AssistModel,
  AssistOutcome,
  BenchResult,
  Box,
  BulkAction,
  BulkResult,
  BulkRow,
  ChainAudit,
  CheckpointStatus,
  CorpusRevision,
  CorpusView,
  DecideResult,
  Decision,
  DecisionTiming,
  DiffPreview,
  EnrichmentRun,
  EventPage,
  ExampleProtocol,
  ExtractionReview,
  ExtractionRun,
  DecisionImportPreview,
  ExportView,
  ImportResult,
  ExtractionSchema,
  FullText,
  FullTextAssignment,
  HeldUpload,
  IdentityRevision,
  Judgement,
  LayerSummary,
  LedgerSummary,
  KnownPoolFile,
  LinkProposal,
  Member,
  Milestone,
  MissingReport,
  OpenAccessRun,
  PageLayer,
  ParsedSource,
  PromptTemplate,
  Phase,
  PoolComparison,
  Progress,
  ProjectSummary,
  ProtocolDiff,
  ProtocolDraft,
  ProtocolRevision,
  ProtocolSource,
  ProtocolVersion,
  QueryCount,
  QueryDialect,
  QueueItem,
  RecordEnrichment,
  RecordFlag,
  RecordPrompt,
  RecordTrace,
  RenderedReport,
  ReplacedFullText,
  ReportInfo,
  RetrievalItem,
  RetrievalStatus,
  RetrievalStatusNote,
  RetryPlan,
  RetryPreview,
  RevealSetting,
  Role,
  RunListing,
  ScopeStatus,
  ScreeningTable,
  SealOutcome,
  SearchExecution,
  SearchPlan,
  SendToAdjudicationResult,
  Sentinel,
  Stage,
  StageInfo,
  StoredProtocol,
  UploadResult,
  ValidationReport,
  ValueInterval,
} from "./schema.ts";

export class WorkbenchError extends Data.TaggedError("WorkbenchError")<{
  readonly reason: "not_found" | "forbidden" | "conflict" | "invalid" | "unavailable";
  readonly message: string;
}> {}

type Call<A> = Effect.Effect<A, WorkbenchError>;

/** An edited extraction value with its source span: code-point offsets and per-line boxes. */
interface AcceptedEdit {
  readonly value: string;
  readonly start: number;
  readonly end: number;
  readonly quote: string;
  readonly boxes: ReadonlyArray<Box>;
  readonly reason?: string | null;
  readonly adjustment?: Adjustment | null;
  readonly interval?: ValueInterval | null;
}

/** Who asks, in which project. */
export interface Caller {
  readonly projectId: string;
  readonly as: string;
}

interface StageRef extends Caller {
  readonly scopeId: string;
  readonly stage: Stage;
}

export interface Workbench {
  /** False for the mock: the screens say they show example data. */
  readonly live: boolean;

  readonly projects: () => Call<ReadonlyArray<ProjectSummary>>;
  /** The published protocol, or null before one is published. */
  readonly protocol: (projectId: string) => Call<ProtocolVersion | null>;

  // Setting a review up. Each step is the methods lead's; the server records it in the ledger.

  /** A new review and its methods lead, who adds everyone else. */
  readonly createProject: (request: {
    readonly name: string;
    readonly leadName: string;
  }) => Call<ProjectSummary>;
  readonly addMember: (
    request: Caller & { readonly displayName: string; readonly roles: ReadonlyArray<Role> },
  ) => Call<Member>;
  /** The example protocols the server ships, to start a review from. */
  readonly protocolExamples: () => Call<ReadonlyArray<ExampleProtocol>>;
  /** The published protocol as YAML, to edit into the next version. */
  readonly protocolSource: (projectId: string) => Call<string>;
  /** YAML or JSON text as data; a syntax error comes back as an issue. */
  readonly parseProtocol: (text: string) => Call<ParsedSource>;
  /** A source as YAML, compiling or not, so the YAML editor opens what the form holds. */
  readonly protocolYaml: (source: ProtocolSource) => Call<string>;
  readonly validateProtocol: (source: ProtocolSource) => Call<ValidationReport>;
  /** What publishing `source` would change against the published version; saves nothing. */
  readonly previewProtocol: (
    request: Caller & { readonly source: ProtocolSource },
  ) => Call<DiffPreview>;

  // The project's one open draft: the text every lead edits until one publishes it. Each save
  // names the revision it was written on; a stale one fails with reason "conflict". A draft is
  // not a record of the review: the ledger and the sealed bundle hold only what is published.
  // Every member reads it; only a lead starts, saves, discards, or publishes it ("forbidden").

  /** The open draft, or null when none is open. */
  readonly openDraft: (caller: Caller) => Call<ProtocolDraft | null>;
  /** Opens the draft with `source`, or the published version without one, or returns the draft
   * already open, unchanged. */
  readonly startDraft: (
    request: Caller & { readonly source: string | null; readonly baseRevisionId: string | null },
  ) => Call<ProtocolDraft>;
  readonly saveDraft: (
    request: Caller & { readonly revision: number; readonly source: string },
  ) => Call<ProtocolDraft>;
  readonly discardDraft: (request: Caller & { readonly revision: number }) => Call<void>;
  /** Publishes the draft at `revision` with the caller's approval, under the label Kittum
   * assigns, and closes it. */
  readonly publishDraft: (
    request: Caller & { readonly revision: number; readonly reason: string | null },
  ) => Call<StoredProtocol>;

  // The protocol assistant, the methods lead's alone. A model drafts a protocol from a
  // description or suggests changes to one part; every draft, suggestion, accepted selection,
  // edit, and restore is a revision, and only the lead publishes one.

  /** The model the assistant asks; `configured` is false when there is none. */
  readonly assistModel: (caller: Caller) => Call<AssistModel>;
  /** Every revision of the project, oldest first. */
  readonly assistRevisions: (caller: Caller) => Call<ReadonlyArray<ProtocolRevision>>;
  /** A first protocol from the lead's description; without a revision, the problems. */
  readonly draftProtocol: (
    request: Caller & { readonly description: string },
  ) => Call<AssistOutcome>;
  /** Suggested changes to one part of a revision, each with a reason, as a suggestion revision. */
  readonly improvePart: (
    request: Caller & { readonly revisionId: string; readonly part: string },
  ) => Call<AssistOutcome>;
  /** The suggestion's base with only the chosen changes. */
  readonly acceptChanges: (
    request: Caller & { readonly suggestionId: string; readonly changeIds: ReadonlyArray<string> },
  ) => Call<ProtocolRevision>;
  /** An earlier revision as the newest. */
  readonly restoreRevision: (
    request: Caller & { readonly revisionId: string },
  ) => Call<ProtocolRevision>;
  /** The lead's own text as a revision, edited from `baseId` or written anew. */
  readonly saveRevision: (
    request: Caller & { readonly source: ProtocolSource; readonly baseId: string | null },
  ) => Call<ProtocolRevision>;
  readonly compareRevisions: (
    request: Caller & { readonly from: string; readonly to: string },
  ) => Call<ProtocolDiff>;
  readonly publishRevision: (
    request: Caller & { readonly revisionId: string; readonly reason: string | null },
  ) => Call<StoredProtocol>;
  /** How many records a strategy finds today; informational, no search runs. */
  readonly countHits: (
    request: Caller & { readonly dialect: QueryDialect; readonly strategy: string },
  ) => Call<QueryCount>;

  /** A live search (PubMed or ClinicalTrials.gov) through the server's gateway. */
  readonly runSearch: (request: Caller & { readonly plan: SearchPlan }) => Call<SearchExecution>;
  /** An export file: RIS, NBIB, Scopus, Web of Science, PubMed XML, a registry's CSV, or a
   * team's list as CSV or XLSX. `data` is the file's text, or its bytes for `records-xlsx`. */
  readonly importSearch: (
    request: Caller & {
      readonly plan: SearchPlan;
      readonly data: string | Uint8Array;
      readonly format: string;
      readonly fileName?: string | null;
    },
  ) => Call<SearchExecution>;
  /** A topic's known pool beside its searches: found, missed, and new. */
  readonly knownPool: (request: Caller & { readonly topicId: string }) => Call<PoolComparison>;
  /** Adds a file of known papers (any search import format) to a topic's known pool. */
  readonly importKnownPool: (
    request: Caller & {
      readonly topicId: string;
      readonly data: string | Uint8Array;
      readonly format: string;
      readonly fileName: string;
    },
  ) => Call<KnownPoolFile>;
  readonly withdrawKnownPool: (
    request: Caller & { readonly fileId: string },
  ) => Call<KnownPoolFile>;
  /** Deduplicates every search into the first identity revision. */
  readonly ingestCorpus: (caller: Caller) => Call<CorpusRevision>;
  /** A sentinel file as `kittum project open-stage --sentinels` reads it. */
  readonly parseSentinels: (
    request: Caller & { readonly text: string },
  ) => Call<ReadonlyArray<Sentinel>>;
  /** Every report of the corpus with its outcomes and full text: the lead's upload queue. */
  readonly fullTexts: (caller: Caller) => Call<ReadonlyArray<RetrievalItem>>;
  readonly attachFullText: (
    request: Caller & {
      readonly itemRef: string;
      readonly pdf: Uint8Array;
      readonly licence: string | null;
    },
  ) => Call<FullText>;
  /** Replaces a report's PDF with a new one (methods lead only), voiding full-text decisions on
   * the old PDF and returning the report to reviewers' queues. */
  readonly replaceFullText: (
    request: Caller & {
      readonly itemRef: string;
      readonly pdf: Uint8Array;
      readonly reason: string;
      readonly licence: string | null;
    },
  ) => Call<ReplacedFullText>;
  /** A report with a known outcome, which full-text stages seed into every queue. */
  readonly attachSentinelFullText: (
    request: Caller & {
      readonly title: string;
      readonly expectedOutcome: "include" | "exclude";
      readonly pdf: Uint8Array;
      readonly licence: string | null;
    },
  ) => Call<FullText>;

  /** The reviewer's next undecided assignments in queue order, after `after`. */
  readonly queue: (
    request: StageRef & { readonly after: string | null; readonly limit: number },
  ) => Call<ReadonlyArray<QueueItem>>;

  /**
   * A provisional decision returns `phase: "final"` when no reveal follows (the AI agrees, or the
   * stage never reveals), and `phase: "provisional"` with the reveal otherwise. The reviewer then
   * keeps or revises with `phase: "final"`. `expectedEtag` is the token the item last came with.
   */
  readonly decide: (
    request: Caller & {
      readonly assignmentId: string;
      readonly decision: Decision;
      readonly phase: Phase;
      readonly expectedEtag: string;
      readonly timing: DecisionTiming;
    },
  ) => Call<DecideResult>;

  /** Takes a decision back; the item returns to the queue under the returned token. */
  readonly undo: (
    request: Caller & { readonly assignmentId: string; readonly expectedEtag: string },
  ) => Call<{ readonly etag: string }>;

  readonly status: (request: StageRef) => Call<ScopeStatus>;
  /** The stage as rows: the reviewer's own assignments, decided ones included, or every record
   * for the methods lead. The server leaves out what the caller may not see. */
  readonly screeningTable: (request: StageRef) => Call<ScreeningTable>;
  /**
   * Decides many of the caller's own records at once, in a topic with working documentation:
   * include them, exclude them on one criterion, or give each the AI's proposal. One decision per
   * record and one batch in the ledger, with the table's filter in words. A complete topic
   * refuses.
   */
  readonly bulkDecide: (
    request: Caller & {
      readonly stageId: string;
      readonly rows: ReadonlyArray<BulkRow>;
      readonly action: BulkAction;
      readonly reasonCriterionId: string | null;
      readonly filter: string | null;
      readonly timing: DecisionTiming;
    },
  ) => Call<BulkResult>;
  /** The prompt the AI judge reads a record with: any record for the methods lead (by its
   * reference), one of the caller's own in a working topic (by assignment). */
  readonly recordPrompt: (
    request: Caller & {
      readonly stageId: string;
      readonly assignmentId?: string;
      readonly itemRef?: string;
    },
  ) => Call<RecordPrompt>;
  /** The judge's fixed prompt and the wordings a topic's strictness selects. */
  readonly promptTemplate: () => Call<PromptTemplate>;
  /** The test bench: the stage's judge with a draft protocol's instructions on the topic's known
   * includes and up to `limit` settled records. A job judges them; read `bench` until done. */
  readonly runBench: (
    request: Caller & {
      readonly stageId: string;
      readonly source: ProtocolSource;
      readonly limit?: number;
    },
  ) => Call<BenchResult>;
  readonly bench: (request: Caller & { readonly benchId: string }) => Call<BenchResult>;
  /** The methods lead re-judges an open stage under the newest published protocol version,
   * which may change only what the AI reads. */
  readonly rejudgeStage: (request: Caller & { readonly stageId: string }) => Call<StageInfo>;
  /** The working spreadsheet (XLSX) of the stage, or of the rows and columns in view, as the
   * caller may see it. The server stores it and records it in the ledger. */
  readonly workingExport: (
    request: StageRef & { readonly view: ExportView | null },
  ) => Call<Uint8Array>;
  /** What importing a working export the caller edited in a spreadsheet would decide: the rows
   * that change, the unchanged ones, and the refused ones with their reasons. Records nothing.
   * Only a screener's export of a title and abstract stage in a working topic. */
  readonly previewDecisionImport: (
    request: Caller & {
      readonly stageId: string;
      readonly data: Uint8Array;
      readonly fileName: string;
    },
  ) => Call<DecisionImportPreview>;
  /** Imports the file as its preview (`previewHash`) showed it: the server stores the file, and
   * records one batch and one decision per changed row. If anything changed since, it refuses. */
  readonly importDecisions: (
    request: Caller & {
      readonly stageId: string;
      readonly data: Uint8Array;
      readonly fileName: string;
      readonly previewHash: string;
    },
  ) => Call<ImportResult>;

  /** The reviewer's next full text in the scope, or null when none is waiting. */
  readonly fullText: (
    request: Caller & { readonly scopeId: string },
  ) => Call<FullTextAssignment | null>;
  readonly page: (layer: LayerSummary, page: number) => Call<PageLayer>;
  /** Saves a mention or a selection (code-point offsets into the layer) as an evidence anchor. */
  readonly adopt: (request: {
    readonly layerId: string;
    readonly quote: string;
    readonly start: number;
  }) => Call<Anchor>;

  /**
   * The AI's verified quote on the page, once the reviewer's own provisional decision revealed
   * its reading; null before that, and when the quote is not in the text.
   */
  readonly aiQuote: (request: Caller & { readonly assignmentId: string }) => Call<Anchor | null>;
  /**
   * The PDF of a full-text assignment is not the record's report. The report leaves screening
   * and the record has no full text again. Not an exclusion.
   */
  readonly wrongDocument: (
    request: Caller & {
      readonly assignmentId: string;
      readonly expectedEtag: string;
      readonly documentId: string;
      readonly note: string | null;
    },
  ) => Call<{ readonly recorded_at: string }>;

  readonly adjudications: (request: StageRef) => Call<ReadonlyArray<AdjudicationItem>>;
  /**
   * The full text behind a full-text conflict: its layer and the protocol-term mentions per
   * criterion, and the AI's verified quotes on the page by criterion, which stay empty until the
   * caller has adjudicated the conflict.
   */
  readonly adjudicationFullText: (
    request: Caller & {
      readonly conflictId: string;
      /** The conflict's text, which for a full-text item is its layer's text. */
      readonly text: string;
    },
  ) => Call<{
    readonly layer: LayerSummary;
    readonly mentions: ReadonlyArray<readonly [string, ReadonlyArray<Anchor>]>;
    readonly aiQuotes: Readonly<Record<string, Anchor>>;
  }>;
  readonly adjudicate: (
    request: Caller & {
      readonly conflictId: string;
      readonly expectedEtag: string;
      /** A column label to adopt, or null with an own decision. */
      readonly adopted: string | null;
      readonly decision: Decision | null;
      readonly timing: DecisionTiming;
    },
  ) => Call<AdjudicationResult>;
  /** Sends one or more records of a stage to adjudication (methods lead only). */
  readonly sendToAdjudication: (
    request: Caller & {
      readonly stageId: string;
      readonly itemRefs: ReadonlyArray<string>;
      readonly reason?: string | null;
    },
  ) => Call<SendToAdjudicationResult>;

  readonly progress: (caller: Caller) => Call<Progress>;
  /** The methods lead opens a scope at a stage; the AI judge starts reading at once. */
  readonly openStage: (
    request: Caller & {
      readonly scopeId: string;
      readonly stage: Stage;
      readonly reveal?: RevealSetting;
      readonly sentinels?: ReadonlyArray<Sentinel>;
      /** Mode S: the reviewers who share the records; every reviewer if left out. */
      readonly screeners?: ReadonlyArray<string>;
    },
  ) => Call<StageInfo>;
  /** Whether the hash chain holds; its event counts and where it breaks for the lead only. */
  readonly ledger: (caller: Caller) => Call<LedgerSummary>;

  // The catalogue (every search's records, the corpus, the link proposals) is the methods
  // lead's alone: a reviewer who could list every record could tell the sentinels in their
  // queue by their absence. The server refuses anyone else (`not_found` is not used for it).
  readonly searches: (caller: Caller) => Call<ReadonlyArray<SearchExecution>>;
  /** The newest identity revision with its reports, or null before the corpus is ingested. */
  readonly corpus: (caller: Caller) => Call<CorpusView | null>;
  readonly proposals: (caller: Caller) => Call<ReadonlyArray<LinkProposal>>;
  readonly link: (
    request: Caller & { readonly revisionId: string } & (
        | { readonly action: "confirm"; readonly proposalId: string }
        /** Every open duplicate that shares a DOI, PMID, or PMCID. */
        | { readonly action: "confirm_exact" }
        | {
            readonly action: "merge";
            readonly occurrenceIds: ReadonlyArray<string>;
            readonly relation: "same_record" | "same_report" | "same_study";
          }
        | {
            readonly action: "split";
            readonly occurrenceIds: ReadonlyArray<string>;
            readonly level: "report" | "study";
          }
      ),
  ) => Call<IdentityRevision>;

  // Enrichment from the open sources and open-access retrieval, the methods lead's alone like
  // the catalogue. Each run is a job a worker fills; the screens poll it until it is done.

  /** The newest enrichment run with its progress per source, or null before the first. */
  readonly enrichment: (caller: Caller) => Call<EnrichmentRun | null>;
  /** Enriches the corpus again; a run still going comes back instead. */
  readonly startEnrichment: (caller: Caller) => Call<EnrichmentRun>;
  /** Per enriched record: retraction and other notices, answering sources, open access. */
  readonly enrichmentFlags: (caller: Caller) => Call<ReadonlyArray<RecordFlag>>;
  /** One record as enrichment completed it, or null before it is enriched. */
  readonly recordEnrichment: (
    request: Caller & { readonly occurrenceId: string },
  ) => Call<RecordEnrichment | null>;
  /** Corrects or clears a record's identifiers (e.g. after a wrong match). */
  readonly correctRecordIdentifiers: (
    request: Caller & {
      readonly occurrenceId: string;
      readonly doi: string | null;
      readonly pmid: string | null;
      readonly pmcid: string | null;
      readonly reason?: string;
    },
  ) => Call<RecordEnrichment>;
  /** The newest open-access retrieval with each report's attempts, or null before the first. */
  readonly openAccess: (caller: Caller) => Call<OpenAccessRun | null>;
  /** Walks the open-access waterfall for every report sought without a full text, or only the
   * named `reportIds`. */
  readonly startOpenAccess: (
    request: Caller & { readonly reportIds?: ReadonlyArray<string> },
  ) => Call<OpenAccessRun>;
  /** Sets or clears a manual retrieval status (`requested`, `unavailable`) for a report. */
  readonly setRetrievalStatus: (
    request: Caller & {
      readonly reportId: string;
      readonly status: RetrievalStatus | null;
      readonly note?: string | null;
    },
  ) => Call<RetrievalStatusNote | null>;
  /** What a retry would ask again: the failed sources, with the records and reports they
   * failed for. */
  readonly retryPreview: (caller: Caller) => Call<RetryPreview>;
  /** Asks the failed sources again: enrichment of the records, then retrieval of the reports. */
  readonly retryFailedSources: (caller: Caller) => Call<RetryPlan>;
  /** The reports sought for retrieval without a usable full text, with every attempt. */
  readonly missingFullTexts: (caller: Caller) => Call<ReadonlyArray<MissingReport>>;
  /** The same list as a CSV or RIS file. */
  readonly exportMissing: (
    request: Caller & { readonly format: "csv" | "ris" },
  ) => Call<Uint8Array>;
  /** One PDF of a bulk upload: attached to the report it matches, or held for the lead. */
  readonly uploadFullText: (
    request: Caller & {
      readonly fileName: string;
      readonly pdf: Uint8Array;
      readonly licence: string | null;
    },
  ) => Call<UploadResult>;
  /** The uploads waiting for the lead to assign or discard them. */
  readonly heldUploads: (caller: Caller) => Call<ReadonlyArray<HeldUpload>>;
  readonly assignUpload: (
    request: Caller & { readonly uploadId: string; readonly reportId: string },
  ) => Call<FullText>;
  readonly discardUpload: (request: Caller & { readonly uploadId: string }) => Call<void>;

  /** Reports, the methods lead's alone: render a target from the ledger, fetch one of its
   * files, and seal the handover bundle. */
  readonly renderReport: (
    request: Caller & {
      readonly target: string;
      /** The ledger event to render at; the head when absent. */
      readonly cutoffSeq?: number;
    },
  ) => Call<RenderedReport>;
  readonly reportFile: (request: Caller & { readonly sha256: string }) => Call<Uint8Array>;
  /** Seals the bundle, leaving out the artifacts in `withhold` (hash to reason). A file the seal
   * scan refuses comes back as `refused`, not as a failure. */
  readonly sealBundle: (
    request: Caller & { readonly withhold: Readonly<Record<string, string>> },
  ) => Call<SealOutcome>;

  // The audit trail, the methods lead's alone: the ledger holds every reviewer's decisions.

  /** Every ledger event that concerns a record: a report, a search result, or a study. */
  readonly trace: (request: Caller & { readonly ref: string }) => Call<RecordTrace>;
  /** Ledger events after `afterSeq`, oldest first. */
  readonly ledgerEvents: (
    request: Caller & { readonly afterSeq: number; readonly limit: number },
  ) => Call<EventPage>;
  /** Every check on every event and checkpoint, naming each one that fails. */
  readonly auditLedger: (caller: Caller) => Call<ChainAudit>;
  /** Signs the chain head with the server's checkpoint key. */
  readonly signCheckpoint: (caller: Caller) => Call<CheckpointStatus>;
  readonly milestones: (caller: Caller) => Call<ReadonlyArray<Milestone>>;
  /** The PRISMA flows and the AI disclosure at a cutoff (the head when null). */
  readonly asOf: (request: Caller & { readonly cutoffSeq: number | null }) => Call<AsOf>;
  /** An artifact the project names: a raw response, a full text, a model call's request. */
  readonly auditArtifact: (request: Caller & { readonly sha256: string }) => Call<Uint8Array>;
  /** The artifact read back from the store and hashed again by the server. */
  readonly checkArtifact: (request: Caller & { readonly sha256: string }) => Call<ArtifactCheck>;

  // Extraction. The lead requests runs on reports with a full text (`fullTexts` names them); a
  // worker fills each run; a reviewer accepts each value after viewing its source.

  // A run exists only for a report included at full text, so the server shows a run only to a
  // lead who screens nothing or to someone who has decided every screen of its report.
  readonly extractionRuns: (caller: Caller) => Call<ReadonlyArray<RunListing>>;
  /** The model recipes the LLM path can use here; empty means the Janus path only. */
  readonly extractionModels: (projectId: string) => Call<ReadonlyArray<string>>;
  /** An extraction schema file (YAML or JSON) as the server reads it. */
  readonly parseExtractionSchema: (
    request: Caller & { readonly text: string },
  ) => Call<ExtractionSchema>;
  readonly requestExtraction: (
    request: Caller & {
      readonly layerId: string;
      readonly studyId: string;
      readonly reportId: string;
      readonly schema: ExtractionSchema;
      /** The model for the LLM path, or null for the Janus path only. */
      readonly modelId: string | null;
      readonly report: ReportInfo;
    },
  ) => Call<ExtractionRun>;
  readonly extraction: (request: Caller & { readonly runId: string }) => Call<ExtractionReview>;
  readonly accept: (
    request: Caller & {
      readonly fieldId: string;
      readonly path: "janus" | "llm";
      /** The reviewer's own value and the span it came from, when they edited the path's value. */
      readonly edit: AcceptedEdit | null;
      /** How long the source region was on screen before the reviewer accepted. */
      readonly sourceViewedMs: number;
      /** The reviewer checked the source although a validator failed on the value. */
      readonly override: boolean;
      readonly adjustment?: Adjustment | null;
      readonly interval?: ValueInterval | null;
    },
  ) => Call<Acceptance>;
  /** Reopens an accepted extraction field with a reason, keeping the prior acceptance in history. */
  readonly reopenExtractionField: (
    request: Caller & {
      readonly fieldId: string;
      readonly reason: string;
    },
  ) => Call<Acceptance>;
  /** Agreeing, validated standard fields together, after the list was on screen. */
  readonly groupAccept: (
    request: Caller & {
      readonly runId: string;
      readonly fieldIds: ReadonlyArray<string>;
      readonly listViewedMs: number;
    },
  ) => Call<ReadonlyArray<Acceptance>>;
  /** The accepted values of the project, the latest per semantic key: what reports use. */
  readonly assertions: (caller: Caller) => Call<ReadonlyArray<Assertion>>;

  // Risk of bias. A report included at full text is appraised one result at a time; like
  // extraction, the server shows it only to a lead who screens nothing or to someone who has
  // decided every screen of it.

  /** The reports included at full text with a full text, each with its appraisals. */
  readonly appraisableReports: (caller: Caller) => Call<ReadonlyArray<AppraisableReport>>;
  /** A new RoB 2 appraisal of one result of a report. */
  readonly startAppraisal: (
    request: Caller & { readonly reportId: string; readonly result: string },
  ) => Call<Appraisal>;
  readonly appraisal: (request: Caller & { readonly appraisalId: string }) => Call<AppraisalScreen>;
  /** One signalling question's answer with its quotes; the proposed judgements come back. */
  readonly answerQuestion: (
    request: Caller & {
      readonly appraisalId: string;
      readonly questionId: string;
      readonly answer: Answer;
      readonly anchorIds: ReadonlyArray<string>;
    },
  ) => Call<Appraisal>;
  /** A domain's (or with `target` "overall" the result's) judgement against the algorithm's,
   * with a reason; a null judgement takes the override back. */
  readonly overrideJudgement: (
    request: Caller & {
      readonly appraisalId: string;
      readonly target: string;
      readonly judgement: Judgement | null;
      readonly reason: string | null;
    },
  ) => Call<Appraisal>;
}

export const run = <A>(call: Call<A>): Promise<A> => Effect.runPromise(call);
