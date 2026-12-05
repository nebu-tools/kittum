// Overview screens (Review list, Workflow, Progress, Audit, Reports) and header LedgerMark.
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import * as Effect from "effect/Effect";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, test, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { makeMockWorkbench } from "../data/mock/index.ts";
import { PROJECTS, PROTOCOL } from "../data/mock/protocol.ts";
import type {
  AsOf,
  ChainAudit,
  LedgerSummary,
  PrismaFlow,
  Progress,
  ProjectSummary,
  ScreeningTable,
} from "../data/schema.ts";
import type { Workbench } from "../data/workbench.ts";
import { createAppRouter } from "../router.tsx";
import { rememberReviewer } from "./project.tsx";
import "../styles.css";

const PROJECT = PROJECTS[0]!;
const LEAD = PROJECT.members.find((m) => m.roles.includes("lead"))!.actor_id;
const SCOPE_ID = PROTOCOL.protocol.topics[0]!.scopes[0]!.id;
const HASH_A = "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0198765432";
const HASH_B = "11223344556677881122334455667788112233445566778811223344deadbeef";

const LEAD_PROJECT: ProjectSummary = {
  ...PROJECT,
  members: [
    { actor_id: LEAD, display_name: "Morgan Lee", roles: ["lead"] },
    { actor_id: "reviewer-1", display_name: "Sam Okafor", roles: ["reviewer"] },
    { actor_id: "reviewer-2", display_name: "Jun Park", roles: ["reviewer"] },
    { actor_id: "auditor-1", display_name: "Rita Nunes", roles: ["auditor"] },
    { actor_id: "adj-1", display_name: "Elena Weiss", roles: ["adjudicator"] },
  ],
  stages: [
    {
      project_id: PROJECT.id,
      stage_id: "stage-ta",
      scope_id: SCOPE_ID,
      stage: "title_abstract",
      topic_id: "cca",
      mode: "M1",
      documentation: "complete",
      reveal: "on_disagreement",
      protocol_hash: PROTOCOL.content_hash,
      judge_config_id: "judge-1",
      screeners: ["reviewer-1", "reviewer-2"],
      auditor_id: "auditor-1",
      adjudicators: ["adj-1"],
    },
  ],
};

function makeProgress(overrides?: Partial<Progress>): Progress {
  return {
    identity_revision_id: "rev-1",
    identification: {
      total_records_identified: 40,
      duplicates_removed: 3,
      unique_records: 37,
      studies_identified: 35,
      records_identified_per_source: { pubmed: 40 },
    },
    searches: 1,
    full_texts: 2,
    stages: [
      {
        stage: LEAD_PROJECT.stages[0]!,
        outcomes: { include: 5, exclude: 32, conflict: 0, pending: 0 },
        status: {
          scope_id: SCOPE_ID,
          stage: "title_abstract",
          view: "lead",
          remaining: 0,
          screened: 37,
          conflicts: 0,
          metrics: {
            mode: "M1",
            reveal: "on_disagreement",
            stop_test: null,
            documentation: "complete",
            agreement: [
              {
                kind: "human_human",
                raters: ["reviewer-1", "reviewer-2"],
                items: 37,
                include_include: 5,
                include_exclude: 0,
                exclude_include: 0,
                exclude_exclude: 32,
                kappa: 1,
                pabak: 1,
              },
            ],
            audit: {
              sentinels: 2,
              sentinels_decided: 2,
              sentinels_correct: 2,
              audit_samples: 4,
              audit_decided: 4,
              audit_relevant_found: 0,
              strata: [],
              excluded_population: 22,
              elusion: {
                estimate: 0,
                lower: 0,
                upper: 14,
                confidence: 0.95,
                method: "hypergeometric",
              },
            },
            rescreens: { triggered: 1, pending: 0, upheld: 1, adjudicated: 0 },
            conflicts_resolved: 1,
            reveals_shown: 38,
            revised_after_reveal: 2,
            ai_shown_before: 0,
            second_opinions: null,
          },
        },
      },
    ],
    ...overrides,
  };
}

function makeFlow(overrides?: Partial<PrismaFlow>): PrismaFlow {
  const ai = {
    decisions_with_ai_visible: 0,
    excluded_with_ai_proposal: 0,
    excluded_after_ai_reveal: 0,
    excluded_after_ai_rescreen: 0,
    excluded_with_ai_involvement: 0,
  };
  return {
    topic_id: "cca",
    scope_id: SCOPE_ID,
    cutoff_seq: 42,
    identity_revision_id: "rev-1",
    ai_title_abstract: ai,
    ai_full_text: ai,
    records_identified: 40,
    identified_from_databases: 40,
    identified_from_registers: 0,
    identified_from_other_sources: 0,
    identified_by_source: [
      { source: "pubmed", name: "MEDLINE", kind: "bibliographic", records: 40 },
    ],
    duplicates_removed: 3,
    records_screened: 37,
    records_excluded: 32,
    records_awaiting_screening: 0,
    records_unresolved: 0,
    reports_sought: 5,
    reports_not_retrieved: 0,
    reports_not_retrieved_registry: 0,
    reports_assessed: 5,
    reports_excluded: 3,
    reports_awaiting_assessment: 0,
    reports_awaiting_classification: 0,
    reports_unresolved: 0,
    reports_included: 2,
    studies_included: 2,
    records_outside_identity: 0,
    exclusion_reasons: [],
    checks: [{ name: "identified = duplicates + unique", holds: true, expected: 40, actual: 40 }],
    members: {
      records_identified: ["r1"],
      unique_records: ["r1"],
      records_screened: ["r1"],
      records_excluded: ["r1"],
      reports_sought: ["r1"],
      reports_included: ["r1"],
      studies_included: ["s1"],
    },
    ...overrides,
  };
}

function makeAsOf(overrides?: Partial<AsOf>): AsOf {
  return {
    cutoff_seq: 42,
    head_seq: 42,
    cutoff_type: "screening.decided",
    cutoff_recorded_at: "2026-11-18T10:00:00Z",
    flows: [makeFlow()],
    stages: [],
    disclosure: { cutoff_seq: 42, stages: [] },
    disclosure_hash: HASH_A,
    items: { r1: { title: "Trial report", trace_ref: "r1" } },
    ...overrides,
  };
}

function makeTable(): ScreeningTable {
  return {
    stage_id: "stage-ta",
    scope_id: SCOPE_ID,
    stage: "title_abstract",
    protocol_hash: PROTOCOL.content_hash,
    documentation: "complete",
    reveal: "on_disagreement",
    view: "lead",
    rows: [
      {
        ref: "r1",
        position: 1,
        title: "ClarIDHy trial",
        abstract: "Abstract text",
        authors: ["Abou-Alfa GK"],
        journal: "Lancet Oncol",
        year: 2020,
        pmid: null,
        doi: null,
        registry_ids: [],
        publication_types: [],
        in_known_pool: false,
        outcome: "include",
        outcome_reason: null,
        ai_excludes: false,
        ai_not_met: [],
        decisions: [
          {
            reviewer_id: "reviewer-1",
            role: "screener",
            state: "decided",
            outcome: "include",
            reason_criterion_id: null,
            comment: null,
            second_opinion: false,
            decided_at: "2026-11-18T09:50:00Z",
          },
        ],
      },
    ],
  };
}

function mountWith(
  path: string,
  overrides: Partial<Workbench> = {},
  actorId: string | null = LEAD,
) {
  const base = makeMockWorkbench();
  const workbench: Workbench = {
    ...base,
    live: true,
    projects: () => Effect.succeed([LEAD_PROJECT]),
    ...overrides,
  };
  rememberReviewer(LEAD_PROJECT.id, actorId);
  const router = createAppRouter(workbench, createMemoryHistory({ initialEntries: [path] }));
  const container = document.createElement("div");
  container.style.height = "900px";
  document.body.replaceChildren(container);
  const root = createRoot(container);
  root.render(<RouterProvider router={router} />);
  return { unmount: () => root.unmount() };
}

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  unmount = undefined;
});

describe("Review list", () => {
  test("renders a single review without a split card, shows remembered person and Open review link", async () => {
    const app = mountWith("/", { projects: () => Effect.succeed([LEAD_PROJECT]) }, LEAD);
    unmount = app.unmount;

    const row = page.getByTestId("review-row");
    await expect.element(row).toHaveAttribute("data-layout", "single");
    await expect.element(row).toMatchTextContent("Remembered as Morgan Lee (Methods lead).");
    await expect.element(page.getByRole("link", { name: "Open review" })).toBeVisible();
  });

  test("uses split layout when multiple reviews are present", async () => {
    const second: ProjectSummary = { ...LEAD_PROJECT, id: "second-review", name: "Second review" };
    const app = mountWith("/", { projects: () => Effect.succeed([LEAD_PROJECT, second]) }, LEAD);
    unmount = app.unmount;

    await expect
      .element(page.getByTestId("review-row").first())
      .toHaveAttribute("data-layout", "split");
  });
});

describe("Workflow (Setup)", () => {
  test("joins active step to sheet, styles done steps as links, shows adjudication for both stages, and makes Watch progress primary", async () => {
    const activeProgress = makeProgress({
      stages: [
        {
          ...makeProgress().stages[0]!,
          status: {
            ...makeProgress().stages[0]!.status,
            screened: 12,
            remaining: 25,
            conflicts: 1,
          },
        },
      ],
    });
    const app = mountWith(`/p/${LEAD_PROJECT.id}/setup`, {
      progress: () => Effect.succeed(activeProgress),
    });
    unmount = app.unmount;

    // Active step ("Title and abstract") is joined to the sheet.
    const activeRow = page.getByTestId("setup-row").filter({ hasText: "Title and abstract" });
    await expect.element(activeRow.getByRole("button")).toHaveAttribute("data-joined", "true");

    // Done steps are styled as links.
    const protocolRow = page.getByTestId("setup-row").filter({ hasText: "Protocol" });
    await expect.element(protocolRow).toHaveAttribute("data-state", "done");
    const protocolTitle = protocolRow.getByText(/^Protocol/);
    await expect.element(protocolTitle).toHaveClass(/underline/);
    await expect.element(protocolTitle).toHaveClass(/text-petrol/);

    // Decided count appears in the spine, not duplicated as "Records decided" in the sheet.
    await expect.element(activeRow).toMatchTextContent("12 of 37 decided");
    await expect.element(page.getByTestId("setup-step")).not.toMatchTextContent("Records decided");

    // Conditional adjudication branch appears under both Title and abstract and Full text.
    const branches = page.getByTestId("setup-row").filter({ hasText: "Adjudication" });
    await expect.element(branches.nth(0)).toHaveAttribute("data-branch", "true");
    await expect.element(branches.nth(1)).toHaveAttribute("data-branch", "true");

    // "Watch progress" is the primary button when screening is underway.
    const watch = page.getByRole("button", { name: /Watch progress/ });
    await expect.element(watch).toBeVisible();
    await expect.element(watch).toHaveClass(/bg-petrol/);
  });
});

describe("Progress", () => {
  test("underlines linked counts, states ledger event, opens screener rows, explains reveals > records, and bolds high missed bound", async () => {
    const okLedger: LedgerSummary = {
      ok: true,
      checked_through_seq: 42,
      verify: null,
      events: 42,
      by_type: {},
    };
    const app = mountWith(`/p/${LEAD_PROJECT.id}/progress`, {
      progress: () => Effect.succeed(makeProgress()),
      ledger: () => Effect.succeed(okLedger),
      asOf: () => Effect.succeed(makeAsOf()),
      screeningTable: () => Effect.succeed(makeTable()),
    });
    unmount = app.unmount;

    // States which ledger event the figures are as of.
    await expect
      .element(page.getByTestId("progress-as-of"))
      .toMatchTextContent("Figures as of ledger event 42");

    // Linked count has persistent underline distinct from static numbers.
    const linked = page.getByRole("link", { name: "40" });
    await expect.element(linked).toHaveClass(/underline/);

    // Per-screener rows ("Who decided what") are open by default.
    const peoplePanel = page.getByTestId("people");
    await expect
      .element(peoplePanel.getByRole("button", { name: "Who decided what" }))
      .toHaveAttribute("aria-expanded", "true");
    await expect.element(peoplePanel).toMatchTextContent("Sam Okafor");

    // High missed-records bound (14 of 22) sets bound in bold and estimate in grey.
    const quality = page.getByTestId("quality");
    await expect.element(quality.getByText(/95% bound: up to 14/)).toHaveClass(/font-semibold/);
    await expect.element(quality.getByText("Estimate 0")).toHaveClass(/text-ink-2/);
    expect(
      document.querySelector('[data-testid="quality"] [data-high-bound="true"]'),
    ).not.toBeNull();

    // Reveals (38) exceeding records (37) explains why in Agreement and missed records.
    await page.getByRole("button", { name: /Agreement and missed records/ }).click();
    await expect
      .element(page.getByTestId("reveals-note"))
      .toMatchTextContent(/exceeds the 37 records screened/);
  });

  test("replaces green completion marks with neutral recorded marks on a broken ledger", async () => {
    const brokenLedger: LedgerSummary = {
      ok: false,
      checked_through_seq: 10,
      verify: {
        project_id: LEAD_PROJECT.id,
        ok: false,
        checked_through_seq: 10,
        first_bad_seq: 11,
        problem: "payload_mismatch",
        reason: "payload_mismatch",
      },
      events: 42,
      by_type: {},
    };
    const app = mountWith(`/p/${LEAD_PROJECT.id}/progress`, {
      progress: () => Effect.succeed(makeProgress()),
      ledger: () => Effect.succeed(brokenLedger),
      asOf: () => Effect.succeed(makeAsOf()),
      screeningTable: () => Effect.succeed(makeTable()),
    });
    unmount = app.unmount;

    await expect
      .element(page.getByTestId("open-work"))
      .toMatchTextContent("Nothing open as recorded (ledger unverified).");
    await expect
      .element(page.getByTestId("quality"))
      .toMatchTextContent("Recorded as correct (unverified)");
    await expect
      .element(page.getByTestId("quality"))
      .toMatchTextContent("Recorded as done (unverified)");
    // No green include-wash marks in Quality or OpenWork on a broken ledger.
    const greenMarks = document.querySelectorAll(
      '[data-testid="quality"] .bg-include-wash, [data-testid="open-work"] .bg-include-wash',
    );
    expect(greenMarks).toHaveLength(0);
  });
});

describe("Audit and header LedgerMark", () => {
  test("abbreviates hashes with Copy, left-aligns break banner, confirms checkpoint on broken chain, and refreshes header LedgerMark", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const okAudit: ChainAudit = {
      project_id: LEAD_PROJECT.id,
      ok: true,
      events: 42,
      head_seq: 42,
      verified_through_seq: 42,
      findings: [],
      checkpoints: [],
      trusted_key_id: HASH_A,
    };
    const brokenAudit: ChainAudit = {
      project_id: LEAD_PROJECT.id,
      ok: false,
      events: 42,
      head_seq: 42,
      verified_through_seq: 10,
      findings: [
        {
          seq: 11,
          check: "payload_hash",
          problem: "payload_mismatch",
          type: "screening.decided",
          reason: "payload hash does not match",
          stored: HASH_A,
          expected: HASH_B,
        },
      ],
      checkpoints: [],
      trusted_key_id: HASH_A,
    };
    let currentAudit = okAudit;
    let signCalls = 0;

    const app = mountWith(`/p/${LEAD_PROJECT.id}/audit`, {
      ledger: () =>
        Effect.succeed<LedgerSummary>({
          ok: true,
          checked_through_seq: 42,
          verify: null,
          events: 42,
          by_type: {},
        }),
      asOf: () => Effect.succeed(makeAsOf()),
      milestones: () => Effect.succeed([]),
      auditLedger: () => Effect.succeed(currentAudit),
      signCheckpoint: () => {
        signCalls += 1;
        return Effect.succeed({
          checkpoint: {
            id: "cp-1",
            project_id: LEAD_PROJECT.id,
            seq: 42,
            head_hash: HASH_A,
            signature: "sig",
            key_id: HASH_A,
            created_at: "2026-11-18T10:05:00Z",
          },
          signature: "valid",
          head_matches: true,
        });
      },
    });
    unmount = app.unmount;

    // Header initially shows Ledger verified.
    await expect.element(page.getByTestId("ledger-mark")).toMatchTextContent("Ledger verified");

    // Simulate tampering and click "Verify the chain again": header updates immediately!
    currentAudit = brokenAudit;
    await page.getByRole("button", { name: /Verify the chain again/ }).click();

    await expect.element(page.getByTestId("ledger-mark")).toMatchTextContent("Ledger break");
    await expect.element(page.getByTestId("chain-alert")).toBeVisible();

    // Banner note is left-aligned.
    const bannerNote = page.getByTestId("chain-alert").getByText(/Keep the database as it is/);
    await expect.element(bannerNote).toHaveClass(/text-left/);

    // Hashes are abbreviated to first 8 + … + last 8 with a Copy button for the full hash.
    const finding = page.getByTestId("finding");
    await expect.element(finding).toMatchTextContent("abcdef01…98765432");
    await expect.element(finding).not.toMatchTextContent(HASH_A);
    const copyBtn = finding.getByRole("button", { name: "Copy full stored hash" });
    await copyBtn.click();
    expect(writeText).toHaveBeenCalledWith(HASH_A);
    await expect.element(copyBtn).toMatchTextContent("Copied");

    // Clicking "Sign a checkpoint at the head" while broken opens confirmation instead of signing.
    await page.getByRole("button", { name: /Sign a checkpoint at the head/ }).click();
    expect(signCalls).toBe(0);
    const confirm = page.getByTestId("confirm-sign-checkpoint");
    await expect.element(confirm).toBeVisible();
    await expect.element(confirm).toMatchTextContent(/repairs nothing/);
    await confirm.getByRole("button", { name: "Sign checkpoint anyway" }).click();
    expect(signCalls).toBe(1);
  });
});

describe("Reports on a broken ledger", () => {
  test("replaces green completion marks with neutral recorded marks when the ledger breaks", async () => {
    const brokenLedger: LedgerSummary = {
      ok: false,
      checked_through_seq: 10,
      verify: {
        project_id: LEAD_PROJECT.id,
        ok: false,
        checked_through_seq: 10,
        first_bad_seq: 11,
        problem: "payload_mismatch",
        reason: "payload_mismatch",
      },
      events: 42,
      by_type: {},
    };
    const app = mountWith(`/p/${LEAD_PROJECT.id}/reports`, {
      ledger: () => Effect.succeed(brokenLedger),
      asOf: () => Effect.succeed(makeAsOf()),
      milestones: () => Effect.succeed([]),
      extractionRuns: () => Effect.succeed([]),
      appraisableReports: () => Effect.succeed([]),
    });
    unmount = app.unmount;

    const checklist = page.getByTestId("bundle-checklist");
    await expect
      .element(checklist)
      .toMatchTextContent("Nothing open as recorded (ledger unverified)");
    const greenMarks = document.querySelectorAll(
      '[data-testid="bundle-checklist"] .bg-include-wash',
    );
    expect(greenMarks).toHaveLength(0);
  });
});
