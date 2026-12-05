// Retrieval on the mock: reconciled header counts, Upload PDF alignment, Fetch/Export scope
// counts, journal case preservation, authors & PMID on every report, manual retrieval statuses,
// and attempt dates.
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import * as Effect from "effect/Effect";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, test } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { makeMockWorkbench } from "../../data/mock/index.ts";
import { PROTOCOL } from "../../data/mock/protocol.ts";
import type { OpenAccessRun, RetrievalItem, RetrievalStatus } from "../../data/schema.ts";
import type { Workbench } from "../../data/workbench.ts";
import { createAppRouter } from "../../router.tsx";
import { rememberReviewer } from "../project.tsx";
import "../../styles.css";

const PROJECT = "zanidatamab-btc";
const LEAD = "0192f0c4-5a10-7d1e-9c3a-0000000000ff";

const ITEMS: ReadonlyArray<RetrievalItem> = [
  {
    item_ref: "rep-1",
    report_id: "rep-1",
    study_id: "st-1",
    title: "Nicotine patch in primary care",
    authors: ["Free C", "Knight R"],
    year: 2024,
    journal: "BMJ",
    doi: "10.1136/bmj-2024-000001",
    pmid: "38000001",
    registry_ids: [],
    outcomes: { "nrt-vs-control": { title_abstract: "include" } },
    full_text: {
      item_ref: "rep-1",
      document_id: "doc-1",
      layer_id: "lay-1",
      page_count: 10,
      licence: "cc-by-4.0",
    },
  },
  {
    item_ref: "rep-2",
    report_id: "rep-2",
    study_id: "st-2",
    title: "Combined NRT for heavy smokers",
    authors: ["López-Durán A"],
    year: 2025,
    journal: "PLoS ONE",
    doi: "10.1371/journal.pone.0000002",
    pmid: "39000002",
    registry_ids: [],
    outcomes: { "nrt-vs-control": { title_abstract: "include" } },
    full_text: null,
  },
  {
    item_ref: "rep-3",
    report_id: "rep-3",
    study_id: "st-3",
    title: "Smoking cessation clinic trial",
    authors: ["Hartmann L"],
    year: 2025,
    journal: "Nicotine & Tobacco Research",
    doi: "10.1093/ntr/ntae003",
    pmid: "39000003",
    registry_ids: [],
    outcomes: { "nrt-vs-control": { title_abstract: "include" } },
    full_text: null,
  },
  {
    item_ref: "rep-4",
    report_id: "rep-4",
    study_id: "st-4",
    title: "Unpublished trial registry entry",
    authors: [],
    year: 2026,
    journal: "ClinicalTrials.gov",
    doi: null,
    pmid: null,
    registry_ids: ["NCT05596773"],
    outcomes: { "nrt-vs-control": { title_abstract: "include" } },
    full_text: null,
  },
];

const OPEN_ACCESS: OpenAccessRun = {
  id: "oa-1",
  trigger: "requested",
  status: "done",
  requested_by: LEAD,
  requested_at: "2026-11-10T10:00:00Z",
  finished_at: "2026-11-10T10:02:00Z",
  reports: [
    {
      report_id: "rep-2",
      title: "Combined NRT for heavy smokers",
      outcome: "not_acquired",
      last_attempted_at: "2026-11-10T10:01:30Z",
      attempts: [
        {
          kind: "fetch",
          source: "europepmc",
          url: "https://europepmc.org/pdf/2",
          host: "europepmc.org",
          status: 403,
          outcome: "http_error",
          licence: "cc-by",
          attempted_at: "2026-11-10T10:01:30Z",
        },
      ],
    },
  ],
  earlier: [
    {
      report_id: "rep-3",
      title: "Smoking cessation clinic trial",
      outcome: "no_location",
      last_attempted_at: "2026-11-09T09:00:00Z",
      attempts: [],
    },
  ],
};

function mountRetrieval() {
  const fetched: Array<ReadonlyArray<string> | undefined> = [];
  const statusUpdates: Array<{ reportId: string; status: RetrievalStatus | null }> = [];
  const base = makeMockWorkbench();
  const workbench = {
    ...base,
    projects: () =>
      base.projects().pipe(
        Effect.map((list) =>
          list.map((p) =>
            p.id === PROJECT
              ? {
                  ...p,
                  protocol: {
                    version_id: PROTOCOL.version_id,
                    version_label: PROTOCOL.protocol.version_label,
                    content_hash: PROTOCOL.content_hash,
                  },
                }
              : p,
          ),
        ),
      ),
    protocol: () => Effect.succeed(PROTOCOL),
    fullTexts: () => Effect.succeed(ITEMS),
    openAccess: () => Effect.succeed(OPEN_ACCESS),
    startOpenAccess: ({ reportIds }: { reportIds?: ReadonlyArray<string> }) => {
      fetched.push(reportIds);
      return Effect.succeed(OPEN_ACCESS);
    },
    setRetrievalStatus: ({
      reportId,
      status,
    }: {
      reportId: string;
      status: RetrievalStatus | null;
    }) => {
      statusUpdates.push({ reportId, status });
      return Effect.succeed(
        status ? { status, note: null, actor_id: LEAD, recorded_at: "2026-11-11T12:00:00Z" } : null,
      );
    },
  } as unknown as Workbench;
  rememberReviewer(PROJECT, LEAD);
  const router = createAppRouter(
    workbench,
    createMemoryHistory({ initialEntries: [`/p/${PROJECT}/retrieval`] }),
  );
  const container = document.createElement("div");
  container.style.width = "1280px";
  container.style.height = "1000px";
  document.body.replaceChildren(container);
  const root = createRoot(container);
  root.render(<RouterProvider router={router} />);
  return { fetched, statusUpdates, unmount: () => root.unmount() };
}

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  localStorage.clear();
});

describe("retrieval", () => {
  test("reconciled counts, aligned uploads, scoped fetch/export, journal case, statuses, and attempt dates", async () => {
    const app = mountRetrieval();
    unmount = app.unmount;

    // Reconciled header counts in one line.
    await expect
      .element(page.getByTestId("retrieval-counts"))
      .toHaveTextContent("4 sought = 1 with PDF + 2 without + 1 registry record");

    // Fetch and Export state their scope with counts.
    const fetchBtn = page.getByRole("button", { name: "Fetch open-access PDFs (3)" });
    await expect.element(fetchBtn).toBeVisible();
    await expect
      .element(page.getByRole("button", { name: "Export 3 reports without a PDF" }))
      .toBeVisible();

    // Upload buttons line up at one consistent x position across selected & unselected rows.
    const uploadButtons = page.getByRole("button", { name: /Upload PDF/ }).elements();
    expect(uploadButtons.length).toBe(2);
    const lefts = uploadButtons.map((el) => Math.round(el.getBoundingClientRect().left));
    expect(lefts[0]).toBe(lefts[1]);

    // Journal names keep their own case; authors and PMID show directly.
    const journals = page
      .getByTestId("retrieval-journal")
      .elements()
      .map((el) => el.textContent);
    expect(journals).toContain("PLoS ONE");
    expect(journals).toContain("Nicotine & Tobacco Research");
    expect(document.body.textContent).toContain("López-Durán 2025");
    expect(document.body.textContent).toContain("39000002");

    // Earlier run shows its actual date (not "Earlier run"), and History shows attempt dates.
    const dates = page
      .getByTestId("last-tried")
      .elements()
      .map((el) => el.textContent);
    expect(dates).not.toContain("Earlier run");
    await page.getByRole("button", { name: "Show retrieval history" }).first().click();
    await expect.element(page.getByTestId("attempt-date").first()).toHaveTextContent("10 Nov 2026");

    // Setting a manual retrieval status calls setRetrievalStatus.
    await page
      .getByLabelText("Retrieval status for Combined NRT for heavy smokers")
      .selectOptions("requested");
    await expect
      .poll(() => app.statusUpdates)
      .toEqual([{ reportId: "rep-2", status: "requested" }]);

    // Fetch sends the report IDs of the reports without a PDF.
    await fetchBtn.click();
    await expect.poll(() => app.fetched).toEqual([["rep-2", "rep-3", "rep-4"]]);

    // Under "All", even the report WITH a PDF shows its journal ("BMJ"), PMID ("38000001"),
    // and the lead-only "Replace PDF" action with its warning dialog.
    await page.getByRole("button", { name: /^All 4/ }).click();
    expect(document.body.textContent).toContain("BMJ");
    expect(document.body.textContent).toContain("38000001");
    const replaceBtn = page.getByTestId("replace-pdf");
    await expect.element(replaceBtn).toBeVisible();
    await replaceBtn.click();
    await expect
      .element(page.getByRole("alert"))
      .toHaveTextContent(
        "Replacing this PDF will void any full-text screening decisions made on the old document in every affected stage and return the report to reviewers' queues. All prior decisions stay on record in the ledger.",
      );
  });
});
