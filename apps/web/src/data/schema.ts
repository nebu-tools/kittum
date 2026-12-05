// What the screens work with, as Effect Schemas.
//
// Server records come from @kittum/contracts, generated from the server's OpenAPI document, so the
// Pydantic models stay the single source of truth. This file adds what the screens compose from
// several responses (a full-text assignment, a page with its words), the protocol as the screens
// read it. Both Workbench implementations, the API one and the mock, return these shapes.
import { KittumApi } from "@kittum/contracts";
import * as Schema from "effect/Schema";

const Id = Schema.String;
const Sha256 = Schema.String;

// Server records, as generated.

export const Stage = Schema.Literals(["title_abstract", "full_text"]);
export type Stage = KittumApi.Stage;
export type Phase = KittumApi.Phase;
export type CriterionStatus = KittumApi.CriterionStatus;
export type Outcome = KittumApi.Kittum__screening__types__Outcome;
export type RevealSetting = KittumApi.RevealSetting;
export type Role = KittumApi.MemberRole;

export const QueueItem = KittumApi.QueueItem;
/** Never carries AI output before the reviewer's own provisional decision, or sentinel flags. */
export type QueueItem = KittumApi.QueueItem;
export const DecideResult = KittumApi.DecideResult;
export type DecideResult = KittumApi.DecideResult;
export type Reveal = KittumApi.Reveal;
export type QuoteSpan = KittumApi.QuoteSpan;
export type Highlight = KittumApi.Highlight;
export type ScopeStatus = KittumApi.ScopeStatus;
/** A reviewer's own rows, or the whole stage for the methods lead; blinded by the server. */
export type ScreeningTable = KittumApi.ScreeningTable;
export type TableRow = KittumApi.TableRow;
export type TableDecision = KittumApi.TableDecision;
/** What the AI proposes for a record; an unverified exclusion only in a working topic. */
export type AiProposal = KittumApi.AiProposal;
export type BulkAction = KittumApi.BulkAction;
export type BulkRow = KittumApi.BulkRow;
export type BulkResult = KittumApi.BulkResult;
/** The prompt the AI judge reads a record with, as the server renders it. */
export type RecordPrompt = KittumApi.RecordPrompt;
/** The judge's fixed prompt around the parts a topic's instructions fill in. */
export type PromptTemplate = KittumApi.PromptTemplate;
export type BenchResult = KittumApi.BenchResult;
export type ExportView = KittumApi.ExportView;
/** What importing an edited working export would decide, before anything is recorded. */
export type DecisionImportPreview = KittumApi.DecisionImportPreview;
export type ImportRow = KittumApi.ImportRow;
export type ImportResult = KittumApi.ImportResult;
export type StageInfo = KittumApi.StageInfo;
export type ProjectSummary = KittumApi.ProjectSummary;
export type Member = KittumApi.Member;
export type AdjudicationItem = KittumApi.AdjudicationItem;
export type AdjudicationResult = KittumApi.AdjudicationResult;
export type SendToAdjudicationResult = KittumApi.SendToAdjudicationResult;
export type ReviewerColumn = KittumApi.ReviewerColumn;
export type CriterionVerdict = KittumApi.CriterionVerdict;
export type Progress = KittumApi.Progress;
export type StageProgressView = KittumApi.StageProgress;
export type SearchExecution = KittumApi.SearchExecution;
export type PoolComparison = KittumApi.PoolComparison;
export type KnownPoolFile = KittumApi.KnownPoolFile;
export type PoolEntry = KittumApi.PoolEntry;
export type CorpusView = KittumApi.CorpusView;
export type CorpusReport = KittumApi.CorpusReport;
export type CorpusLink = KittumApi.CorpusLink;
export type CorpusSearch = KittumApi.CorpusSearch;
export type SourceRecord = KittumApi.SourceRecord;
export type LinkProposal = KittumApi.LinkProposal;
export type IdentityRevision = KittumApi.IdentityRevision;
export type LedgerSummary = KittumApi.LedgerSummary;
export type RenderedReport = KittumApi.RenderedArtifact;
export type SealedBundle = KittumApi.SealedBundle;
export type SealRefusal = KittumApi.SealRefusal;
/** A sealed bundle, or the seal scan's refusal of one of its files. */
export type SealOutcome =
  | { readonly sealed: SealedBundle; readonly refused?: undefined }
  | { readonly refused: SealRefusal; readonly sealed?: undefined };

// The audit trail: the ledger as the methods lead reads it.
export type RecordTrace = KittumApi.RecordTrace;
export type TracedEvent = KittumApi.TracedEvent;
export type ModelCall = KittumApi.ModelCall;
export type CallPart = KittumApi.CallPart;
export type ArtifactCheck = KittumApi.ArtifactCheck;
export type PairAgreement = KittumApi.PairAgreement;
export type EventPage = KittumApi.EventPage;
export type ChainAudit = KittumApi.ChainAudit;
export type Finding = KittumApi.Finding;
export type CheckpointStatus = KittumApi.CheckpointStatus;
export type Milestone = KittumApi.Milestone;
export type AsOf = KittumApi.AsOf;
export type PrismaFlow = KittumApi.PrismaFlow;
type CriterionDecision = KittumApi.CriterionDecision;

// Setting a review up: the protocol as the lead writes it, searches, the corpus, full texts.
export type ExampleProtocol = KittumApi.ExampleProtocol;
export type ParsedSource = KittumApi.ParsedSource;
export type ProtocolSource = KittumApi.ProtocolSource;
export type ProtocolIssue = KittumApi.ProtocolIssue;
export type ValidationReport = KittumApi.ValidationReport;
export type DiffPreview = KittumApi.DiffPreview;
export type StoredProtocol = KittumApi.StoredProtocol;
export type ProtocolDraft = KittumApi.ProtocolDraft;
export type ProtocolDiff = KittumApi.ProtocolDiff;

// The protocol assistant: revisions a model or the lead wrote, and hit counts of a strategy.
export type ProtocolRevision = KittumApi.ProtocolRevision;
export type AssistOutcome = KittumApi.AssistOutcome;
export type SuggestedChange = KittumApi.SuggestedChange;
export type AiMark = KittumApi.AiMark;
export type QueryCount = KittumApi.QueryCount;
export type AssistModel = KittumApi.AssistModel;
export type QueryDialect = KittumApi.QueryDialect;
export type SearchPlan = KittumApi.SearchPlan;
export type CorpusRevision = KittumApi.CorpusRevision;
export type Sentinel = KittumApi.Sentinel;
export type RetrievalItem = KittumApi.RetrievalItem;
export type RetrievalStatus = KittumApi.RetrievalStatus;
export type RetrievalStatusNote = KittumApi.RetrievalStatusNote;
export type FullText = KittumApi.FullText;
export type ReplacedFullText = KittumApi.ReplacedFullText;

// Enrichment from the open sources and the open-access end of the full-text waterfall.
export type EnrichmentRun = KittumApi.EnrichmentRun;
export type SourceProgress = KittumApi.SourceProgress;
export type RecordFlag = KittumApi.RecordFlag;
export type RecordEnrichment = KittumApi.RecordEnrichmentView;
export type EntityTag = KittumApi.EntityTag;
export type OpenAccessRun = KittumApi.OpenAccessRun;
export type ReportRetrieval = KittumApi.ReportRetrieval;
export type AttemptView = KittumApi.AttemptView;
export type SourceFailure = KittumApi.SourceFailureView;
export type RetryPreview = KittumApi.RetryPreview;
export type RetryPlan = KittumApi.RetryPlan;
export type MissingReport = KittumApi.MissingReport;
export type UploadResult = KittumApi.UploadResult;
export type HeldUpload = KittumApi.HeldUpload;

/** A decision as the screens build it: every field the server reads, none left to defaults. */
export interface Decision {
  readonly outcome: Outcome;
  readonly reason_criterion_id: string | null;
  readonly evidence_anchor_ids: ReadonlyArray<string>;
  readonly comment: string | null;
  /** Full text: one reading per criterion, with its evidence. */
  readonly criteria?: ReadonlyArray<CriterionDecision>;
  /** Mode S: ask another screener of the pool, who sees this decision and its comment. */
  readonly second_opinion?: boolean;
}

/** Per-item timing the workbench reports with each decision (DESIGN.md "Metrics"). */
export interface DecisionTiming {
  readonly shown_at: string;
  readonly first_key_at: string | null;
  readonly decided_at: string;
  readonly reveal_shown_at: string | null;
}

// The protocol as the screens read it: criteria per scope, worded in English and in the protocol's
// own language.

const PicoSlot = Schema.Literals([
  "population",
  "intervention",
  "comparator",
  "outcome",
  "study_type",
  "other",
]);

export const Criterion = Schema.Struct({
  id: Schema.String,
  slot: PicoSlot,
  polarity: Schema.Literals(["include", "exclude"]),
  text_en: Schema.String,
  /** The wording in the protocol's own language, or the English one when it has none there. */
  text_original: Schema.String,
  /** The protocol's own language, as a language code. */
  language: Schema.String,
  /** A word or two for the screening strip; the strip shortens the text when there is none. */
  short_label: Schema.NullOr(Schema.String),
  /** The reason the PRISMA flow names for records excluded on this criterion, if the protocol
   * gives one; the flow words it from the criterion otherwise. */
  exclusion_reason: Schema.NullOr(Schema.String),
  decidable_at: Schema.Array(Stage),
  /** Scope IDs; a criterion for a whole search topic lists every scope of the topic. */
  applies_to: Schema.Array(Schema.String),
  keywords: Schema.Array(Schema.String),
  positive_examples: Schema.Array(Schema.String),
  negative_examples: Schema.Array(Schema.String),
});
export type Criterion = typeof Criterion.Type;

const Scope = Schema.Struct({ id: Schema.String, label: Schema.String });

const SearchTopic = Schema.Struct({
  id: Schema.String,
  label: Schema.String,
  mode: Schema.Literals(["M1", "M2", "M3", "S"]),
  /** `working` for mode S (a targeted search), `complete` otherwise. Only `working` allows the
   * AI's reading before the decision. */
  documentation: Schema.Literals(["complete", "working"]),
  mode_rationale: Schema.NullOr(Schema.String),
  scopes: Schema.Array(Scope),
  criteria: Schema.Array(Criterion),
  sentinel_percent: Schema.String,
  random_audit_percent: Schema.String,
  sources: Schema.Array(
    Schema.Struct({ id: Schema.String, kind: Schema.String, name: Schema.String }),
  ),
});
export type SearchTopic = typeof SearchTopic.Type;

const Question = Schema.Struct({
  id: Schema.String,
  label: Schema.String,
  /** A few words that name the question where the full question does not fit, if the protocol
   * gives them. */
  short_label: Schema.NullOr(Schema.String),
  population: Schema.String,
  intervention: Schema.String,
  comparators: Schema.Array(Schema.String),
});

const ReviewProtocol = Schema.Struct({
  title: Schema.String,
  version_label: Schema.String,
  questions: Schema.Array(Question),
  outcomes: Schema.Array(
    Schema.Struct({
      id: Schema.String,
      category: Schema.Literals(["primary", "secondary"]),
      name: Schema.String,
    }),
  ),
  topics: Schema.Array(SearchTopic),
});

export const ProtocolVersion = Schema.Struct({
  version_id: Id,
  protocol: ReviewProtocol,
  content_hash: Sha256,
  published_at: Schema.NullOr(Schema.String),
  /** The label Kittum publishes the next version under. */
  next_label: Schema.String,
});
export type ProtocolVersion = typeof ProtocolVersion.Type;

// kittum.documents, as the viewer uses them

export const Box = Schema.Struct({
  page: Schema.Number, // 1-based
  x0: Schema.Number,
  y0: Schema.Number,
  x1: Schema.Number,
  y1: Schema.Number,
});
export type Box = typeof Box.Type;

const Word = Schema.Struct({ start: Schema.Number, end: Schema.Number, box: Box });

const Document = Schema.Struct({
  id: Id,
  artifact_hash: Sha256,
  media_type: Schema.String,
  page_count: Schema.NullOr(Schema.Number),
});

const TextQuote = Schema.Struct({
  exact: Schema.String,
  prefix: Schema.String,
  suffix: Schema.String,
});

export const Anchor = Schema.Struct({
  id: Id,
  layer_id: Id,
  quote: TextQuote,
  start: Schema.Number,
  end: Schema.Number,
  boxes: Schema.Array(Box),
});
export type Anchor = typeof Anchor.Type;

export const PageSize = Schema.Struct({
  page: Schema.Number,
  width: Schema.Number,
  height: Schema.Number,
});
export type PageSize = typeof PageSize.Type;

/** A parsed layer without its words: the viewer loads words per page. */
export const LayerSummary = Schema.Struct({
  id: Id,
  document_id: Id,
  text: Schema.String,
  pages: Schema.Array(PageSize),
});
export type LayerSummary = typeof LayerSummary.Type;

/** One rendered page: the server's PNG and the layer's words on it. */
export const PageLayer = Schema.Struct({
  page: Schema.Number,
  width: Schema.Number,
  height: Schema.Number,
  image_url: Schema.String,
  words: Schema.Array(Word),
});
export type PageLayer = typeof PageLayer.Type;

const ReportSummary = Schema.Struct({
  id: Id,
  study_label: Schema.String,
  title: Schema.String,
  citation: Schema.String,
  licence: Schema.String,
});

/** The next full text in the reviewer's queue: the record, its layer, and the protocol-term
 * mentions per criterion in document order. */
export const FullTextAssignment = Schema.Struct({
  assignment_id: Id,
  scope_id: Schema.String,
  etag: Schema.String,
  phase: Schema.Literals(["provisional", "final"]),
  /** The AI's reading, when an earlier provisional decision of this reviewer revealed it. */
  reveal: Schema.NullOr(KittumApi.Reveal),
  /** The AI's reading before the decision: only in a stage that reveals `before`. */
  ai: Schema.NullOr(KittumApi.AiColumn),
  /** Set when this is a second opinion (mode S): the decision it is asked on. */
  second_opinion: Schema.NullOr(KittumApi.SecondOpinionContext),
  report: ReportSummary,
  document: Document,
  layer: LayerSummary,
  mentions: Schema.Array(Schema.Tuple([Schema.String, Schema.Array(Anchor)])),
});
export type FullTextAssignment = typeof FullTextAssignment.Type;

// kittum.extraction, as the server serves it: runs, their fields with both paths' proposals,
// and the accepted values.

export const ExtractionReview = KittumApi.ExtractionReview;
export type ExtractionReview = KittumApi.ExtractionReview;
export type ReviewField = KittumApi.ReviewField;
export type Proposal = KittumApi.Proposal;
export type ProposalStatus = KittumApi.Kittum__extraction__model__ProposalStatus;
export type Policy = KittumApi.Policy;
export type SemanticKey = KittumApi.SemanticKey;
export type FieldSpec = KittumApi.FieldSpec;
export type ExtractionRun = KittumApi.ExtractionRun;
export type RunListing = KittumApi.RunListing;
export type ExtractionSchema = KittumApi.ExtractionSchema;
export type ReportInfo = KittumApi.ReportInfo;
export type Acceptance = KittumApi.Acceptance;
export type Adjustment = KittumApi.Adjustment;
export type ValueInterval = KittumApi.ValueInterval;
export type Assertion = KittumApi.Assertion;

// kittum.appraisal, as the server serves it: risk-of-bias appraisals of included reports, one
// result each, with the instrument's questions, the answers, their quotes, and the judgements.

export type Appraisal = KittumApi.Appraisal;
export type AppraisalQuestion = KittumApi.QuestionView;
export type AppraisableReport = KittumApi.AppraisableReport;
export type Judgement = KittumApi.Judgement;
export type Answer = KittumApi.Answer;

/** An appraisal beside its report: the full text's layer, and each question's mentions. */
export interface AppraisalScreen {
  readonly appraisal: Appraisal;
  readonly layer: LayerSummary;
  readonly mentions: ReadonlyArray<readonly [string, ReadonlyArray<Anchor>]>;
  readonly authors?: ReadonlyArray<string>;
  readonly year?: number | null;
}
