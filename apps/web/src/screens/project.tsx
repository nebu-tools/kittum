// The open project, its protocol, and who is at the workbench, for every screen inside it.
import { createContext, useContext } from "react";

import type {
  Criterion,
  Member,
  ProjectSummary,
  ProtocolVersion,
  Role,
  Stage,
  StageInfo,
} from "../data/schema.ts";

export interface LedgerMarkState {
  readonly ok: boolean;
  readonly seq: number | null;
}

export interface ProjectState {
  readonly project: ProjectSummary;
  readonly projects: ReadonlyArray<ProjectSummary>;
  /** Null until a protocol is published. */
  readonly protocol: ProtocolVersion | null;
  /** The person acting. There is no sign-in yet: the reviewer picks who they are. */
  readonly me: Member;
  /** Updates or refreshes the header's ledger verification mark (e.g. after Audit verifies). */
  readonly notifyLedger?: (status?: LedgerMarkState) => void;
}

export const ProjectContext = createContext<ProjectState | null>(null);

/** The words the screens use for the review's core concepts, so each is said one way. */
const LABELS = {
  scope: "Question",
  population: "Population",
  intervention: "Intervention",
  comparator: "Comparator",
  outcome: "Outcome",
  study_type: "Study type",
  other: "Other",
  report: "Report",
  study: "Study",
  search_topic: "Search topic",
} as const;
export type Labels = typeof LABELS;

// Who acts is remembered per browser tab, so two reviewers can work side by side in two tabs.
const key = (projectId: string) => `kittum.reviewer.${projectId}`;

export const rememberedReviewer = (projectId: string): string | null =>
  sessionStorage.getItem(key(projectId)) ?? localStorage.getItem(key(projectId));

export const rememberReviewer = (projectId: string, actorId: string | null) => {
  for (const store of [sessionStorage, localStorage]) {
    if (actorId) store.setItem(key(projectId), actorId);
    else store.removeItem(key(projectId));
  }
};

/** An English plural for a label ("Study" to "Studies"). Labels are singular nouns. */
export const plural = (word: string) =>
  /[^aeiou]y$/i.test(word)
    ? `${word.slice(0, -1)}ies`
    : /(s|x|ch|sh)$/i.test(word)
      ? `${word}es`
      : `${word}s`;

/** Why the catalogue is the lead's alone, for screens that would show it. */
export const LEAD_ONLY =
  "Only the methods lead sees every record. A reviewer who could list them all could tell which records in their queue were placed there to check them.";

export const ROLE_LABELS: Record<Role, string> = {
  lead: "Methods lead",
  reviewer: "Reviewer",
  auditor: "Auditor",
  adjudicator: "Adjudicator",
};

export function useProject() {
  const state = useContext(ProjectContext);
  if (!state) throw new Error("useProject outside a project");
  return derive(state);
}

// Derived once per project state, so screens can depend on what it returns. The layout, which
// provides the context, derives from the state directly.
const derived = new WeakMap<ProjectState, ReturnType<typeof compute>>();
export const derive = (state: ProjectState) => {
  let found = derived.get(state);
  if (!found) derived.set(state, (found = compute(state)));
  return found;
};

function compute(state: ProjectState) {
  const labels: Labels = LABELS;
  const topics = state.protocol?.protocol.topics ?? [];
  const scopes = topics.flatMap((t) => t.scopes);
  const me = state.me;
  const has = (role: Role) => me.roles.includes(role);
  /** The stage of a kind that `me` screens: as a screener, or as its auditor. With `scopeId`,
   * that scope's stage if `me` screens it. */
  const screeningStage = (stage: Stage, scopeId?: string): StageInfo | null => {
    const mine = state.project.stages.filter(
      (s) =>
        s.stage === stage && (s.screeners.includes(me.actor_id) || s.auditor_id === me.actor_id),
    );
    return mine.find((s) => s.scope_id === scopeId) ?? mine[0] ?? null;
  };
  /** The server's rule: a lead who screens, audits, or adjudicates no stage sees what only
   * the lead sees (every record, the stages' figures, the reports). */
  const seesLeadData =
    has("lead") &&
    !state.project.stages.some(
      (s) =>
        s.screeners.includes(me.actor_id) ||
        s.auditor_id === me.actor_id ||
        s.adjudicators.includes(me.actor_id),
    );
  const adjudicatedStages = state.project.stages.filter((s) =>
    s.adjudicators.includes(me.actor_id),
  );
  /** Matches the server's `screening_table` permission rule: a screener or auditor of any stage,
   * or a methods lead who sees lead data (before stages open, reviewers/auditors/leads). */
  const canOpenTable =
    seesLeadData ||
    state.project.stages.some(
      (s) => s.screeners.includes(me.actor_id) || s.auditor_id === me.actor_id,
    ) ||
    (state.project.stages.length === 0 && (has("reviewer") || has("auditor") || has("lead")));
  // A question's short label where the protocol gives one; the full question otherwise.
  const questions = state.protocol?.protocol.questions ?? [];
  const scopeLabel = (scopeId: string) =>
    questions.find((q) => q.id === scopeId)?.short_label?.trim() ||
    (scopes.find((s) => s.id === scopeId)?.label ?? scopeId);
  /** The criteria decided at `stage` in a scope, in key order. */
  // Each criterion with its permanent number: its place in its search topic, from 1.
  const criteriaFor = (
    stage: Stage,
    scopeId: string | null,
  ): Array<Criterion & { readonly number?: number }> =>
    // A criterion applies to a scope when it names the scope or the whole search topic, as the
    // server's screening rules read it.
    topics.flatMap((t) =>
      t.criteria
        .map((c, i) => ({ ...c, number: i + 1 }))
        .filter(
          (c) =>
            c.decidable_at.includes(stage) &&
            (!scopeId ||
              c.applies_to.includes(scopeId) ||
              (c.applies_to.includes(t.id) && t.scopes.some((s) => s.id === scopeId))),
        ),
    );
  return {
    ...state,
    labels,
    scopes,
    has,
    seesLeadData,
    canOpenTable,
    screeningStage,
    adjudicatedStages,
    scopeLabel,
    criteriaFor,
  };
}
