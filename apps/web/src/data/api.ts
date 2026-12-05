// The Workbench on the server, through the client @kittum/contracts generates from its OpenAPI
// document. The screens never fetch; everything they read or write goes through here.
import { KittumApi } from "@kittum/contracts";
import * as Effect from "effect/Effect";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";

import type { Criterion, Decision, DecisionTiming, ProtocolVersion } from "./schema.ts";
import { WorkbenchError } from "./workbench.ts";
import type { Workbench } from "./workbench.ts";

const client = Effect.gen(function* () {
  const http = yield* HttpClient.HttpClient;
  return KittumApi.make(http, {
    transformClient: (c) =>
      Effect.succeed(
        HttpClient.mapRequest(c, HttpClientRequest.prependUrl(window.location.origin)),
      ),
  });
});

/** The client for one upload: the generated operations declare a PDF body but do not send one. */
const withPdf = (pdf: Uint8Array) =>
  Effect.gen(function* () {
    const http = yield* HttpClient.HttpClient;
    return KittumApi.make(http, {
      transformClient: (c) =>
        Effect.succeed(
          HttpClient.mapRequest(c, (request) =>
            request.pipe(
              HttpClientRequest.prependUrl(window.location.origin),
              HttpClientRequest.bodyUint8Array(pdf, "application/pdf"),
            ),
          ),
        ),
    });
  });

/** The server's `detail`, or the error's own message. */
const describe = (error: unknown): { status: number | null; message: string } => {
  const e = error as {
    _tag?: string;
    reason?: { _tag?: string; response?: { status: number }; description?: string };
    response?: { status: number };
    cause?: { detail?: unknown };
    message?: string;
  };
  const status = e.reason?.response?.status ?? e.response?.status ?? null;
  let detail: unknown = e.cause?.detail;
  if (detail === undefined && e.reason?.description) {
    try {
      detail = (JSON.parse(e.reason.description) as { detail?: unknown }).detail;
    } catch {
      detail = e.reason.description;
    }
  }
  const issues = (detail as { issues?: ReadonlyArray<{ path: string; message: string }> } | null)
    ?.issues;
  const message =
    typeof detail === "string"
      ? detail
      : detail && typeof (detail as { message?: unknown }).message === "string"
        ? [
            (detail as { message: string }).message,
            ...(issues ?? []).map((i) => (i.path ? `${i.path}: ${i.message}` : i.message)),
          ].join("; ")
        : Array.isArray(detail)
          ? detail.map((d: { msg?: string }) => d.msg ?? "").join(" ")
          : detail
            ? JSON.stringify(detail)
            : e.reason?._tag === "TransportError"
              ? "The server is not reachable."
              : (e.message ?? "The server could not answer.");
  return { status, message };
};

const toError = (error: unknown) => {
  const { status, message } = describe(error);
  const reason =
    status === 404
      ? "not_found"
      : status === 403
        ? "forbidden"
        : status === 409
          ? "conflict"
          : status === 422 || status === 400
            ? "invalid"
            : "unavailable";
  return new WorkbenchError({ reason, message });
};

const call = <A, E>(
  program: (api: KittumApi.KittumApi) => Effect.Effect<A, E>,
  api: Effect.Effect<KittumApi.KittumApi, never, HttpClient.HttpClient> = client,
) =>
  api.pipe(
    Effect.flatMap(program),
    Effect.provide(FetchHttpClient.layer),
    Effect.mapError(toError),
  );

/** Null instead of a 404, for reads of something that may not exist yet. */
const orNull = <A>(effect: Effect.Effect<A, WorkbenchError>) =>
  effect.pipe(
    Effect.catchIf(
      (e) => e.reason === "not_found",
      () => Effect.succeed(null),
    ),
  );

const reviewer = (as: string) => ({ "X-Kittum-Reviewer": as });

/** A file in a JSON body: its text as is, a binary file (an XLSX list) in base64. */
const upload = (data: string | Uint8Array) => {
  if (typeof data === "string") return { data, encoding: "text" as const };
  let binary = "";
  for (let i = 0; i < data.length; i += 0x8000) {
    binary += String.fromCharCode(...data.subarray(i, i + 0x8000));
  }
  return { data: btoa(binary), encoding: "base64" as const };
};

const commandId = () => crypto.randomUUID();

const decisionBody = (d: Decision) => ({
  outcome: d.outcome,
  reason_criterion_id: d.reason_criterion_id,
  evidence_anchor_ids: d.evidence_anchor_ids,
  comment: d.comment,
  criteria: d.criteria ?? [],
  ...(d.second_opinion ? { second_opinion: true } : {}),
});

const timingBody = (t: DecisionTiming) => t;

/** A server anchor as the viewer reads it. */
const anchorView = (a: KittumApi.Anchor) => ({
  id: a.id,
  layer_id: a.layer_id,
  quote: { exact: a.quote.exact, prefix: a.quote.prefix ?? "", suffix: a.quote.suffix ?? "" },
  start: a.start,
  end: a.end,
  boxes: a.boxes,
});

// The protocol, as the screens read it.

type Localized = { readonly [language: string]: string };

/** Throws an invalid-response `WorkbenchError` when the server names no documentation level for
 * a topic. */
const toProtocol = (published: KittumApi.PublishedProtocol): ProtocolVersion => {
  const protocol = published.stored.version.protocol;
  const documentation = (topicId: string) => {
    const level = published.documentation[topicId];
    if (level === undefined) {
      throw new WorkbenchError({
        reason: "invalid",
        message: `The server sent no documentation level for topic ${topicId}.`,
      });
    }
    return level;
  };
  const lang = protocol.default_language;
  const text = (t: Localized | null | undefined) =>
    t ? (t[lang] ?? t["en"] ?? Object.values(t)[0] ?? "") : "";
  return {
    version_id: published.stored.id,
    content_hash: published.stored.version.content_hash,
    published_at: published.stored.published_at ?? null,
    next_label: published.next_label,
    protocol: {
      title: text(protocol.title),
      version_label: protocol.version_label,
      questions: protocol.questions.map((q) => ({
        id: q.id,
        label: text(q.label),
        short_label: q.short_label ?? null,
        population: text(q.population),
        intervention: text(q.intervention),
        comparators: (q.comparators ?? []).map((c) => text(c.text)),
      })),
      outcomes: protocol.outcomes.map((o) => ({
        id: o.id,
        category: o.category,
        name: text(o.name),
      })),
      topics: protocol.search_topics.map((topic) => {
        const scopes = topic.scopes.map((s) => ({ id: s.id, label: s.label }));
        return {
          id: topic.id,
          label: text(topic.label),
          mode: topic.mode,
          documentation: documentation(topic.id),
          mode_rationale: topic.mode_rationale ? text(topic.mode_rationale) : null,
          scopes,
          sentinel_percent: topic.audit?.sentinel_percent ?? "0",
          random_audit_percent: topic.audit?.random_audit_percent ?? "0",
          sources: topic.source_plan.sources.map((s) => ({ id: s.id, kind: s.kind, name: s.name })),
          criteria: topic.criteria.map((c): Criterion => ({
            id: c.id,
            slot: c.slot,
            polarity: c.polarity ?? "include",
            text_en: c.text["en"] ?? text(c.text),
            text_original: text(c.text),
            language: lang,
            short_label: c.short_label ?? null,
            exclusion_reason: c.exclusion_reason ?? null,
            decidable_at: c.decidable_at,
            // A criterion for the whole topic applies to each of its scopes.
            applies_to: c.applies_to.flatMap((a) =>
              a === topic.id ? scopes.map((s) => s.id) : [a],
            ),
            keywords: c.keywords ?? [],
            positive_examples: c.positive_examples ?? [],
            negative_examples: c.negative_examples ?? [],
          })),
        };
      }),
    },
  };
};

export const makeApiWorkbench = (): Workbench => ({
  live: true,

  projects: () => call((api) => api.listProjects(undefined)),

  protocol: (projectId) =>
    orNull(call((api) => api.getPublishedProtocol(projectId, undefined))).pipe(
      Effect.flatMap((p) =>
        p
          ? Effect.try({
              try: () => toProtocol(p),
              catch: (e) =>
                e instanceof WorkbenchError
                  ? e
                  : new WorkbenchError({ reason: "invalid", message: String(e) }),
            })
          : Effect.succeed(null),
      ),
    ),

  createProject: ({ name, leadName }) =>
    call((api) => api.createProject({ payload: { name, lead_name: leadName } })),

  addMember: ({ projectId, as, displayName, roles }) =>
    call((api) =>
      api.addProjectMember(projectId, {
        payload: { display_name: displayName, roles, added_by: as },
      }),
    ),

  protocolExamples: () => call((api) => api.listExampleProtocols(undefined)),

  protocolSource: (projectId) =>
    call((api) => api.getPublishedProtocolSource(projectId, undefined)).pipe(
      Effect.map((s) => s.text),
    ),

  parseProtocol: (text) => call((api) => api.parseProtocol({ payload: { text } })),

  protocolYaml: (source) =>
    call((api) => api.protocolAsYaml({ payload: source })).pipe(Effect.map((s) => s.text)),

  validateProtocol: (source) => call((api) => api.validateProtocol({ payload: source })),

  previewProtocol: ({ projectId, source }) =>
    call((api) => api.previewProtocolDiff(projectId, { payload: source })),

  openDraft: ({ projectId, as }) =>
    orNull(call((api) => api.getProtocolDraft(projectId, { params: reviewer(as) }))),

  startDraft: ({ projectId, as, source, baseRevisionId }) =>
    call((api) =>
      api.startProtocolDraft(projectId, {
        params: reviewer(as),
        payload: { source, base_revision_id: baseRevisionId },
      }),
    ),

  saveDraft: ({ projectId, as, revision, source }) =>
    call((api) =>
      api.saveProtocolDraft(projectId, { params: reviewer(as), payload: { revision, source } }),
    ),

  discardDraft: ({ projectId, as, revision }) =>
    call((api) => api.discardProtocolDraft(projectId, { params: { revision, ...reviewer(as) } })),

  publishDraft: ({ projectId, as, revision, reason }) =>
    call((api) =>
      api.publishProtocolDraft(projectId, { payload: { revision, approved_by: as, reason } }),
    ),

  assistModel: ({ projectId, as }) =>
    call((api) => api.getAssistModel(projectId, { params: reviewer(as) })),

  assistRevisions: ({ projectId, as }) =>
    call((api) => api.listAssistRevisions(projectId, { params: reviewer(as) })),

  draftProtocol: ({ projectId, as, description }) =>
    call((api) => api.draftProtocol(projectId, { params: reviewer(as), payload: { description } })),

  improvePart: ({ projectId, as, revisionId, part }) =>
    call((api) =>
      api.improveProtocolPart(projectId, revisionId, { params: reviewer(as), payload: { part } }),
    ),

  acceptChanges: ({ projectId, as, suggestionId, changeIds }) =>
    call((api) =>
      api.acceptSuggestedChanges(projectId, suggestionId, {
        params: reviewer(as),
        payload: { change_ids: [...changeIds] },
      }),
    ),

  restoreRevision: ({ projectId, as, revisionId }) =>
    call((api) => api.restoreAssistRevision(projectId, revisionId, { params: reviewer(as) })),

  saveRevision: ({ projectId, as, source, baseId }) =>
    call((api) =>
      api.saveAssistRevision(projectId, {
        params: reviewer(as),
        payload: { source, base_id: baseId },
      }),
    ),

  compareRevisions: ({ projectId, as, from, to }) =>
    call((api) => api.compareAssistRevisions(projectId, from, to, { params: reviewer(as) })),

  publishRevision: ({ projectId, as, revisionId, reason }) =>
    call((api) =>
      api.publishAssistRevision(projectId, revisionId, {
        params: reviewer(as),
        payload: { reason },
      }),
    ),

  countHits: ({ projectId, as, dialect, strategy }) =>
    call((api) =>
      api.countStrategyHits(projectId, { params: reviewer(as), payload: { dialect, strategy } }),
    ),

  runSearch: ({ projectId, as, plan }) =>
    call((api) => api.runSearch(projectId, { payload: { plan, actor_id: as } })),

  importSearch: ({ projectId, as, plan, data, format, fileName }) =>
    call((api) =>
      api.importSearchFile(projectId, {
        payload: {
          plan,
          ...upload(data),
          format,
          ...(fileName ? { file_name: fileName } : {}),
          actor_id: as,
        },
      }),
    ),

  knownPool: ({ projectId, as, topicId }) =>
    call((api) => api.getKnownPool(projectId, { params: { ...reviewer(as), topic_id: topicId } })),

  importKnownPool: ({ projectId, as, topicId, data, format, fileName }) =>
    call((api) =>
      api.importKnownPool(projectId, {
        payload: {
          topic_id: topicId,
          ...upload(data),
          format,
          file_name: fileName,
          actor_id: as,
        },
      }),
    ),

  withdrawKnownPool: ({ projectId, as, fileId }) =>
    call((api) => api.withdrawKnownPoolFile(projectId, fileId, { payload: { actor_id: as } })),

  ingestCorpus: ({ projectId, as }) =>
    call((api) => api.ingestCorpus(projectId, { payload: { actor_id: as } })),

  parseSentinels: ({ projectId, text }) =>
    call((api) => api.parseScreeningSentinels(projectId, { payload: { text } })),

  fullTexts: ({ projectId, as }) =>
    call((api) => api.listFullTexts(projectId, { params: reviewer(as) })),

  attachFullText: ({ projectId, as, itemRef, pdf, licence }) =>
    call(
      (api) =>
        api.attachFullText(projectId, itemRef, {
          params: { actor_id: as, ...(licence ? { licence } : {}) },
        }),
      withPdf(pdf),
    ),

  replaceFullText: ({ projectId, as, itemRef, pdf, reason, licence }) =>
    call(
      (api) =>
        api.replaceFullText(projectId, itemRef, {
          params: {
            actor_id: as,
            command_id: commandId(),
            reason,
            ...(licence ? { licence } : {}),
          },
        }),
      withPdf(pdf),
    ),

  attachSentinelFullText: ({ projectId, as, title, expectedOutcome, pdf, licence }) =>
    call(
      (api) =>
        api.attachFullTextSentinel(projectId, {
          params: {
            actor_id: as,
            title,
            expected_outcome: expectedOutcome,
            ...(licence ? { licence } : {}),
          },
        }),
      withPdf(pdf),
    ),

  queue: ({ projectId, as, scopeId, stage, after, limit }) =>
    call((api) =>
      api.getScreeningQueue(projectId, {
        params: {
          scope_id: scopeId,
          stage,
          limit,
          ...(after ? { after } : {}),
          ...reviewer(as),
        },
      }),
    ),

  decide: ({ projectId, as, assignmentId, decision, phase, expectedEtag, timing }) =>
    call((api) =>
      api.decideScreeningAssignment(projectId, assignmentId, {
        params: reviewer(as),
        payload: {
          command_id: commandId(),
          decision: decisionBody(decision),
          phase,
          expected_etag: expectedEtag,
          timing: timingBody(timing),
        },
      }),
    ),

  undo: ({ projectId, as, assignmentId, expectedEtag }) =>
    call((api) =>
      api.undoScreeningDecision(projectId, assignmentId, {
        params: reviewer(as),
        payload: { command_id: commandId(), expected_etag: expectedEtag },
      }),
    ),

  screeningTable: ({ projectId, as, scopeId, stage }) =>
    call((api) =>
      api.getScreeningTable(projectId, {
        params: { scope_id: scopeId, stage, ...reviewer(as) },
      }),
    ),

  bulkDecide: ({ projectId, as, stageId, rows, action, reasonCriterionId, filter, timing }) =>
    call((api) =>
      api.bulkDecideScreening(projectId, stageId, {
        params: reviewer(as),
        payload: {
          command_id: commandId(),
          rows,
          action,
          reason_criterion_id: reasonCriterionId,
          filter,
          timing: timingBody(timing),
        },
      }),
    ),

  recordPrompt: ({ projectId, as, stageId, assignmentId, itemRef }) =>
    call((api) =>
      api.getScreeningRecordPrompt(projectId, stageId, {
        params: {
          ...reviewer(as),
          ...(assignmentId ? { assignment_id: assignmentId } : {}),
          ...(itemRef ? { item_ref: itemRef } : {}),
        },
      }),
    ),

  promptTemplate: () => call((api) => api.getJudgePromptTemplate(undefined)),

  runBench: ({ projectId, as, stageId, source, limit }) =>
    call((api) =>
      api.runScreeningBench(projectId, stageId, {
        payload: {
          actor_id: as,
          command_id: commandId(),
          source,
          ...(limit !== undefined ? { limit } : {}),
        },
      }),
    ),

  bench: ({ projectId, as, benchId }) =>
    call((api) => api.getScreeningBench(projectId, benchId, { params: reviewer(as) })),

  rejudgeStage: ({ projectId, as, stageId }) =>
    call((api) =>
      api.rejudgeScreeningStage(projectId, stageId, {
        payload: { actor_id: as, command_id: commandId() },
      }),
    ),

  workingExport: ({ projectId, as, scopeId, stage, view }) =>
    call((api) =>
      api.exportWorkingSpreadsheet(projectId, {
        params: reviewer(as),
        payload: { scope_id: scopeId, stage, view },
      }),
    ),

  previewDecisionImport: ({ projectId, as, stageId, data, fileName }) =>
    call((api) =>
      api.previewDecisionImport(projectId, {
        params: reviewer(as),
        payload: { stage_id: stageId, data: upload(data).data, file_name: fileName },
      }),
    ),

  importDecisions: ({ projectId, as, stageId, data, fileName, previewHash }) =>
    call((api) =>
      api.importDecisions(projectId, {
        params: reviewer(as),
        payload: {
          stage_id: stageId,
          data: upload(data).data,
          file_name: fileName,
          command_id: commandId(),
          preview_hash: previewHash,
        },
      }),
    ),

  status: ({ projectId, as, scopeId, stage }) =>
    call((api) =>
      api.getScreeningStatus(projectId, {
        params: { scope_id: scopeId, stage, ...reviewer(as) },
      }),
    ),

  fullText: ({ projectId, as, scopeId }) =>
    call((api) =>
      Effect.gen(function* () {
        const [item] = yield* api.getScreeningQueue(projectId, {
          params: { scope_id: scopeId, stage: "full_text", limit: 1, ...reviewer(as) },
        });
        if (!item) return null;
        const source = yield* api.getScreeningAssignmentFullText(projectId, item.assignment_id, {
          params: reviewer(as),
        });
        const view = yield* api.getDocument(source.document_id, undefined);
        const facts = [item.record.journal, item.record.year].filter(Boolean).join(" ");
        return {
          assignment_id: item.assignment_id,
          scope_id: item.scope_id,
          etag: item.etag,
          phase: item.phase,
          reveal: item.reveal,
          ai: item.ai ?? null,
          second_opinion: item.second_opinion ?? null,
          report: {
            id: item.assignment_id,
            study_label: item.record.registry_ids[0] ?? item.record.doi ?? "Record",
            title: item.title,
            citation: facts || "No journal recorded",
            licence: source.licence ?? "Licence not recorded",
          },
          document: {
            id: view.document.id,
            artifact_hash: view.document.artifact_hash,
            media_type: view.document.media_type,
            page_count: view.document.page_count ?? null,
          },
          // A full-text item's text is its layer's text, so offsets agree with the words.
          layer: {
            id: source.layer_id,
            document_id: source.document_id,
            text: item.text,
            pages: view.pages.map((p) => ({ page: p.number, width: p.width, height: p.height })),
          },
          mentions: source.mentions.map(
            (m) => [m.criterion_id, m.mentions.map(anchorView)] as const,
          ),
        };
      }),
    ),

  page: (layer, page) =>
    call((api) => api.getPageWords(layer.id, String(page), undefined)).pipe(
      Effect.map((words) => ({
        page,
        width: words.width,
        height: words.height,
        image_url: `/api/documents/${layer.document_id}/pages/${page}/image?scale=2`,
        words: words.words.map((w) => ({
          start: w.start,
          end: w.end,
          box: { page, x0: w.x0, y0: w.y0, x1: w.x1, y1: w.y1 },
        })),
      })),
    ),

  adopt: ({ layerId, quote, start }) =>
    call((api) => api.createAnchor(layerId, { payload: { quote, start } })).pipe(
      Effect.map(anchorView),
    ),

  aiQuote: ({ projectId, as, assignmentId }) =>
    call((api) =>
      api.getScreeningAssignmentFullText(projectId, assignmentId, { params: reviewer(as) }),
    ).pipe(Effect.map((source) => (source.ai_quote ? anchorView(source.ai_quote) : null))),

  wrongDocument: ({ projectId, as, assignmentId, expectedEtag, documentId, note }) =>
    call((api) =>
      api.markScreeningWrongDocument(projectId, assignmentId, {
        params: reviewer(as),
        payload: {
          command_id: commandId(),
          expected_etag: expectedEtag,
          document_id: documentId,
          note,
        },
      }),
    ),

  adjudications: ({ projectId, as, scopeId, stage }) =>
    call((api) =>
      api.listScreeningAdjudications(projectId, {
        params: { scope_id: scopeId, stage, ...reviewer(as) },
      }),
    ),

  adjudicationFullText: ({ projectId, as, conflictId, text }) =>
    call((api) =>
      Effect.gen(function* () {
        const source = yield* api.getScreeningAdjudicationFullText(projectId, conflictId, {
          params: reviewer(as),
        });
        const view = yield* api.getDocument(source.document_id, undefined);
        return {
          // A full-text item's text is its layer's text, so offsets agree with the words.
          layer: {
            id: source.layer_id,
            document_id: source.document_id,
            text,
            pages: view.pages.map((p) => ({ page: p.number, width: p.width, height: p.height })),
          },
          mentions: source.mentions.map(
            (m) => [m.criterion_id, m.mentions.map(anchorView)] as const,
          ),
          aiQuotes: Object.fromEntries(
            Object.entries(source.ai_quotes).map(([id, a]) => [id, anchorView(a)]),
          ),
        };
      }),
    ),

  adjudicate: ({ projectId, as, conflictId, expectedEtag, adopted, decision, timing }) =>
    call((api) =>
      api.decideScreeningAdjudication(projectId, conflictId, {
        params: reviewer(as),
        payload: {
          command_id: commandId(),
          expected_etag: expectedEtag,
          adopted,
          decision: decision ? decisionBody(decision) : null,
          timing,
        },
      }),
    ),

  sendToAdjudication: ({ projectId, as, stageId, itemRefs, reason }) =>
    call((api) =>
      api.sendToAdjudication(projectId, stageId, {
        payload: {
          command_id: commandId(),
          actor_id: as,
          item_refs: itemRefs,
          ...(reason ? { reason } : {}),
        },
      }),
    ),

  progress: ({ projectId, as }) =>
    call((api) => api.getProjectProgress(projectId, { params: reviewer(as) })),

  openStage: ({ projectId, as, scopeId, stage, reveal, sentinels, screeners }) =>
    call((api) =>
      api.openScreeningStage(projectId, {
        payload: {
          scope_id: scopeId,
          stage,
          actor_id: as,
          ...(reveal ? { reveal } : {}),
          ...(sentinels ? { sentinels } : {}),
          ...(screeners ? { screeners } : {}),
        },
      }),
    ),

  ledger: ({ projectId, as }) =>
    call((api) => api.verifyProjectLedger(projectId, { params: reviewer(as) })),

  searches: ({ projectId, as }) =>
    call((api) => api.listSearchExecutions(projectId, { params: reviewer(as) })),

  corpus: ({ projectId, as }) =>
    orNull(call((api) => api.getLatestCorpusRevision(projectId, { params: reviewer(as) }))),

  proposals: ({ projectId, as }) =>
    call((api) => api.listCorpusProposals(projectId, { params: reviewer(as) })),

  link: (request) =>
    call((api): Effect.Effect<KittumApi.IdentityRevision, unknown> => {
      const base = { revision_id: request.revisionId, actor_id: request.as };
      switch (request.action) {
        case "confirm":
          return api.confirmCorpusProposal(request.projectId, {
            payload: { ...base, proposal_id: request.proposalId },
          });
        case "confirm_exact":
          return api.confirmExactDuplicates(request.projectId, { payload: base });
        case "merge":
          return api.mergeCorpusOccurrences(request.projectId, {
            payload: { ...base, occurrence_ids: request.occurrenceIds, relation: request.relation },
          });
        case "split":
          return api.splitCorpusOccurrences(request.projectId, {
            payload: { ...base, occurrence_ids: request.occurrenceIds, level: request.level },
          });
      }
    }),

  enrichment: ({ projectId, as }) =>
    orNull(call((api) => api.getLatestEnrichmentRun(projectId, { params: reviewer(as) }))),

  startEnrichment: ({ projectId, as }) =>
    call((api) => api.startEnrichment(projectId, { payload: { actor_id: as } })),

  enrichmentFlags: ({ projectId, as }) =>
    call((api) => api.listRecordEnrichmentFlags(projectId, { params: reviewer(as) })),

  recordEnrichment: ({ projectId, as, occurrenceId }) =>
    orNull(
      call((api) => api.getRecordEnrichment(projectId, occurrenceId, { params: reviewer(as) })),
    ),

  correctRecordIdentifiers: ({ projectId, as, occurrenceId, doi, pmid, pmcid, reason }) =>
    call((api) =>
      api.correctRecordIdentifiers(projectId, occurrenceId, {
        payload: { actor_id: as, doi, pmid, pmcid, ...(reason ? { reason } : {}) },
      }),
    ),

  openAccess: ({ projectId, as }) =>
    orNull(call((api) => api.getLatestOpenAccessRetrieval(projectId, { params: reviewer(as) }))),

  startOpenAccess: ({ projectId, as, reportIds }) =>
    call((api) =>
      api.startOpenAccessRetrieval(projectId, {
        payload: { actor_id: as, ...(reportIds ? { report_ids: reportIds } : {}) },
      }),
    ),

  setRetrievalStatus: ({ projectId, as, reportId, status, note }) =>
    call((api) =>
      api.setRetrievalStatus(projectId, reportId, {
        payload: { actor_id: as, status, ...(note !== undefined ? { note } : {}) },
      }),
    ),

  retryPreview: ({ projectId, as }) =>
    call((api) => api.previewRetry(projectId, { params: reviewer(as) })),

  retryFailedSources: ({ projectId, as }) =>
    call((api) => api.retryFailedSources(projectId, { payload: { actor_id: as } })),

  missingFullTexts: ({ projectId, as }) =>
    call((api) => api.listMissingFullTexts(projectId, { params: reviewer(as) })),

  exportMissing: ({ projectId, as, format }) =>
    call((api) => api.exportMissingFullTexts(projectId, { params: { format, ...reviewer(as) } })),

  uploadFullText: ({ projectId, as, fileName, pdf, licence }) =>
    call(
      (api) =>
        api.uploadFullTexts(projectId, {
          params: { actor_id: as, file_name: fileName, ...(licence ? { licence } : {}) },
        }),
      withPdf(pdf),
    ),

  heldUploads: ({ projectId, as }) =>
    call((api) => api.listHeldUploads(projectId, { params: reviewer(as) })),

  assignUpload: ({ projectId, as, uploadId, reportId }) =>
    call((api) =>
      api.assignHeldUpload(projectId, uploadId, {
        payload: { actor_id: as, report_id: reportId },
      }),
    ),

  discardUpload: ({ projectId, as, uploadId }) =>
    call((api) => api.discardHeldUpload(projectId, uploadId, { payload: { actor_id: as } })),

  renderReport: ({ projectId, as, target, cutoffSeq }) =>
    call((api) =>
      api.renderReportTarget(projectId, target, {
        payload: { actor_id: as, ...(cutoffSeq === undefined ? {} : { cutoff_seq: cutoffSeq }) },
      }),
    ),

  reportFile: ({ projectId, as, sha256 }) =>
    call((api) => api.downloadReportArtifact(projectId, sha256, { params: reviewer(as) })),

  sealBundle: ({ projectId, as, withhold }) =>
    call((api) =>
      api
        .sealReportBundle(projectId, { payload: { actor_id: as, withhold_artifacts: withhold } })
        .pipe(
          Effect.map((sealed) => ({ sealed })),
          // The seal scan's refusal is an answer the lead acts on; a broken chain stays an error.
          Effect.catchTag("SealReportBundle409", (e) =>
            typeof e.cause.detail === "string"
              ? Effect.fail(e)
              : Effect.succeed({ refused: e.cause.detail }),
          ),
        ),
    ),

  trace: ({ projectId, as, ref }) =>
    call((api) => api.traceRecord(projectId, ref, { params: reviewer(as) })),

  ledgerEvents: ({ projectId, as, afterSeq, limit }) =>
    call((api) =>
      api.listAuditEvents(projectId, { params: { after_seq: afterSeq, limit, ...reviewer(as) } }),
    ),

  auditLedger: ({ projectId, as }) =>
    call((api) => api.auditLedger(projectId, { params: reviewer(as) })),

  signCheckpoint: ({ projectId, as }) =>
    call((api) => api.signCheckpoint(projectId, { payload: { actor_id: as } })),

  milestones: ({ projectId, as }) =>
    call((api) => api.listMilestones(projectId, { params: reviewer(as) })),

  asOf: ({ projectId, as, cutoffSeq }) =>
    call((api) =>
      api.reviewAsOf(projectId, {
        params: { ...(cutoffSeq === null ? {} : { cutoff_seq: cutoffSeq }), ...reviewer(as) },
      }),
    ),

  auditArtifact: ({ projectId, as, sha256 }) =>
    call((api) => api.downloadAuditArtifact(projectId, sha256, { params: reviewer(as) })),

  checkArtifact: ({ projectId, as, sha256 }) =>
    call((api) => api.checkAuditArtifact(projectId, sha256, { params: reviewer(as) })),

  extractionRuns: ({ projectId, as }) =>
    call((api) => api.listExtractionRuns(projectId, { params: reviewer(as) })),

  extractionModels: (projectId) => call((api) => api.listExtractionModels(projectId, undefined)),

  parseExtractionSchema: ({ projectId, text }) =>
    call((api) => api.parseExtractionSchema(projectId, { payload: { text } })),

  requestExtraction: ({ projectId, as, layerId, studyId, reportId, schema, modelId, report }) =>
    call((api) =>
      api.requestExtractionRun(projectId, {
        payload: {
          command_id: commandId(),
          actor_id: as,
          layer_id: layerId,
          study_id: studyId,
          report_id: reportId,
          extraction_schema: schema,
          agent: modelId ? { model_id: modelId } : null,
          report,
        },
      }),
    ),

  extraction: ({ projectId, as, runId }) =>
    call((api) => api.getExtractionReview(projectId, runId, { params: reviewer(as) })),

  accept: ({
    projectId,
    as,
    fieldId,
    path,
    edit,
    sourceViewedMs,
    override,
    adjustment,
    interval,
  }) =>
    call((api): Effect.Effect<KittumApi.Acceptance, unknown> =>
      edit
        ? api.editAndAcceptExtractionField(projectId, fieldId, {
            payload: {
              command_id: commandId(),
              reviewer_id: as,
              path,
              source_viewed_ms: sourceViewedMs,
              value: edit.value,
              start: edit.start,
              end: edit.end,
              quote: edit.quote,
              ...(edit.reason ? { reason: edit.reason } : {}),
              ...(edit.adjustment !== undefined ? { adjustment: edit.adjustment } : {}),
              ...(edit.interval !== undefined ? { interval: edit.interval } : {}),
            },
          })
        : api.acceptExtractionField(projectId, fieldId, {
            payload: {
              command_id: commandId(),
              reviewer_id: as,
              path,
              source_viewed_ms: sourceViewedMs,
              override_failed_checks: override,
              ...(adjustment !== undefined ? { adjustment } : {}),
              ...(interval !== undefined ? { interval } : {}),
            },
          }),
    ),

  reopenExtractionField: ({ projectId, as, fieldId, reason }) =>
    call((api) =>
      api.reopenExtractionField(projectId, fieldId, {
        payload: {
          command_id: commandId(),
          reviewer_id: as,
          reason,
        },
      }),
    ),

  groupAccept: ({ projectId, as, runId, fieldIds, listViewedMs }) =>
    call((api) =>
      api.groupAcceptExtractionFields(projectId, runId, {
        payload: {
          command_id: commandId(),
          reviewer_id: as,
          field_ids: fieldIds,
          list_viewed_ms: listViewedMs,
        },
      }),
    ),

  assertions: ({ projectId, as }) =>
    call((api) => api.listExtractionAssertions(projectId, { params: reviewer(as) })),

  appraisableReports: ({ projectId, as }) =>
    call((api) => api.listAppraisableReports(projectId, { params: reviewer(as) })),

  startAppraisal: ({ projectId, as, reportId, result }) =>
    call((api) =>
      api.startAppraisal(projectId, {
        params: reviewer(as),
        payload: { command_id: commandId(), report_id: reportId, instrument: "rob2", result },
      }),
    ),

  appraisal: ({ projectId, as, appraisalId }) =>
    call((api) => api.getAppraisalScreen(projectId, appraisalId, { params: reviewer(as) })).pipe(
      Effect.map((screen) => ({
        appraisal: screen.appraisal,
        layer: {
          id: screen.layer.id,
          document_id: screen.layer.document_id,
          text: screen.layer.text,
          pages: screen.layer.pages,
        },
        mentions: screen.mentions.map((m) => [m.question_id, m.mentions.map(anchorView)] as const),
        authors: screen.authors ?? [],
        year: screen.year ?? null,
      })),
    ),

  answerQuestion: ({ projectId, as, appraisalId, questionId, answer, anchorIds }) =>
    call((api) =>
      api.answerAppraisalQuestion(projectId, appraisalId, {
        params: reviewer(as),
        payload: {
          command_id: commandId(),
          question_id: questionId,
          answer,
          anchor_ids: anchorIds,
        },
      }),
    ),

  overrideJudgement: ({ projectId, as, appraisalId, target, judgement, reason }) =>
    call((api) =>
      api.overrideAppraisalJudgement(projectId, appraisalId, {
        params: reviewer(as),
        payload: { command_id: commandId(), target, judgement, reason },
      }),
    ),
});

/** The server's health, for the start page. */
export const health = () => Effect.runPromise(call((api) => api.getHealth(undefined)));
