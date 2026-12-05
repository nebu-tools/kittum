// Risk of bias on the mock: full RoB 2 domain names, appraiser & date per row, authors & year
// from the server, legend inside the sheet, pinned result header while questions scroll,
// title-only evidence marked on the answer chip, and "Use as evidence" on every mention row.
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import * as Effect from "effect/Effect";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, test } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { makeMockWorkbench } from "../../data/mock/index.ts";
import { PROTOCOL } from "../../data/mock/protocol.ts";
import type { Anchor, AppraisableReport, Appraisal, AppraisalScreen } from "../../data/schema.ts";
import type { Workbench } from "../../data/workbench.ts";
import { createAppRouter } from "../../router.tsx";
import { rememberReviewer } from "../project.tsx";
import "../../styles.css";

const PROJECT = "zanidatamab-btc";
const LEAD = "0192f0c4-5a10-7d1e-9c3a-0000000000ff";

const DOMAINS = [
  { id: "D1", title: "Bias arising from the randomization process" },
  { id: "D2", title: "Bias due to deviations from intended interventions" },
  { id: "D3", title: "Bias due to missing outcome data" },
  { id: "D4", title: "Bias in measurement of the outcome" },
  { id: "D5", title: "Bias in selection of the reported result" },
] as const;

const REPORTS: ReadonlyArray<AppraisableReport> = [
  {
    report_id: "rep-1",
    study_id: "st-1",
    study_label: "10.1186/s12916-026-04943-4",
    title: "Community health worker-led diabetes care: a cluster randomized trial",
    authors: ["Gerber F", "Lejone TI"],
    year: 2026,
    journal: "BMC Medicine",
    appraisals: [
      {
        id: "app-1",
        instrument: "rob2",
        result: "HbA1c at 12 months, primary analysis set",
        judgement: "some_concerns",
        overridden: false,
        domains: DOMAINS.map((d) => ({
          id: d.id,
          title: d.title,
          judgement: d.id === "D1" ? ("some_concerns" as const) : ("low" as const),
          overridden: false,
        })),
        answered: 14,
        open: 0,
        created_by: LEAD,
        created_at: "2026-11-12T10:00:00Z",
        updated_at: "2026-11-12T14:30:00Z",
      },
    ],
  },
];

// Layer text: title block ("front"), filler exceeding rankMentions' NEAR=60 window, then Methods.
const LAYER_TEXT =
  "Community health worker-led diabetes care: a cluster randomized trial\n" +
  "Background text describing the rural setting, primary care clinics, and study objectives in Lesotho.\n\n" +
  "Methods\n" +
  "Participants were randomized using a computer-generated sequence in blocks of four.";
const TITLE_START = LAYER_TEXT.indexOf("randomized");
const METHODS_START = LAYER_TEXT.indexOf("randomized", TITLE_START + 1);

const TITLE_ANCHOR: Anchor = {
  id: "anc-title",
  layer_id: "lay-1",
  quote: { exact: "randomized", prefix: "a cluster ", suffix: " trial" },
  start: TITLE_START,
  end: TITLE_START + "randomized".length,
  boxes: [{ page: 1, x0: 10, y0: 10, x1: 80, y1: 22 }],
};

const METHODS_ANCHOR: Anchor = {
  id: "anc-methods",
  layer_id: "lay-1",
  quote: {
    exact: "randomized",
    prefix: "Participants were ",
    suffix: " using a computer-generated sequence",
  },
  start: METHODS_START,
  end: METHODS_START + "randomized".length,
  boxes: [{ page: 2, x0: 10, y0: 100, x1: 80, y1: 112 }],
};

const APPRAISAL: Appraisal = {
  id: "app-1",
  project_id: PROJECT,
  report_id: "rep-1",
  study_id: "st-1",
  document_id: "doc-1",
  study_label: "10.1186/s12916-026-04943-4",
  report_title: "Community health worker-led diabetes care: a cluster randomized trial",
  instrument: "rob2",
  instrument_title: "RoB 2",
  result: "HbA1c at 12 months, primary analysis set",
  created_by: LEAD,
  created_at: "2026-11-12T10:00:00Z",
  proposed: "some_concerns",
  override: null,
  judgement: "some_concerns",
  domains: [
    {
      id: "D1",
      title: "Bias arising from the randomization process",
      proposed: "some_concerns",
      override: null,
      judgement: "some_concerns",
      questions: [
        {
          id: "1.1",
          label: "Sequence random?",
          text: "Was the allocation sequence random?",
          options: ["yes", "probably_yes", "probably_no", "no", "no_information"],
          condition: null,
          applies: "yes",
          answer: "yes",
          evidence: [
            {
              id: TITLE_ANCHOR.id,
              document_id: "doc-1",
              layer_id: TITLE_ANCHOR.layer_id,
              text_hash: "0".repeat(64),
              quote: TITLE_ANCHOR.quote,
              start: TITLE_ANCHOR.start,
              end: TITLE_ANCHOR.end,
              boxes: TITLE_ANCHOR.boxes,
              cells: [],
            },
          ],
          answered_by: LEAD,
          answered_at: "2026-11-12T14:30:00Z",
        },
        {
          id: "1.2",
          label: "Allocation concealed?",
          text: "Was the allocation sequence concealed until participants were enrolled?",
          options: ["yes", "probably_yes", "probably_no", "no", "no_information"],
          condition: null,
          applies: "yes",
          answer: null,
          evidence: [],
          answered_by: null,
          answered_at: null,
        },
      ],
    },
  ],
};

const SCREEN: AppraisalScreen = {
  appraisal: APPRAISAL,
  layer: {
    id: "lay-1",
    document_id: "doc-1",
    text: LAYER_TEXT,
    pages: [
      { page: 1, width: 612, height: 792 },
      { page: 2, width: 612, height: 792 },
    ],
  },
  mentions: [
    ["1.1", [TITLE_ANCHOR, METHODS_ANCHOR]],
    ["1.2", [METHODS_ANCHOR, TITLE_ANCHOR]],
  ],
  authors: ["Gerber F", "Lejone TI"],
  year: 2026,
};

function mountRiskOfBias() {
  const base = makeMockWorkbench();
  const workbench = {
    ...base,
    protocol: () => Effect.succeed(PROTOCOL),
    corpus: () => Effect.succeed(null),
    appraisableReports: () => Effect.succeed(REPORTS),
    appraisal: () => Effect.succeed(SCREEN),
    page: (_layer: unknown, p: number) =>
      Effect.succeed({
        page: p,
        width: 612,
        height: 792,
        image_url:
          "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=",
        words: [],
      }),
  } as unknown as Workbench;
  rememberReviewer(PROJECT, LEAD);
  const router = createAppRouter(
    workbench,
    createMemoryHistory({ initialEntries: [`/p/${PROJECT}/risk-of-bias`] }),
  );
  const container = document.createElement("div");
  container.style.width = "1280px";
  container.style.height = "900px";
  document.body.replaceChildren(container);
  const root = createRoot(container);
  root.render(<RouterProvider router={router} />);
  return { unmount: () => root.unmount() };
}

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  localStorage.clear();
});

describe("risk of bias", () => {
  test("full RoB 2 domain names, appraiser & date, legend inside sheet, pinned header, weak chip, and mention buttons", async () => {
    const app = mountRiskOfBias();
    unmount = app.unmount;

    // Full RoB 2 domain names in headers.
    const headers = page.getByTestId("rob-domain-headers");
    await expect.element(headers).toBeVisible();
    for (const d of DOMAINS) {
      expect(headers.element().textContent).toContain(d.title);
    }

    // Authors and year rendered from server AppraisableReport (corpus is null).
    await expect.element(page.getByTestId("rob-report")).toBeVisible();
    expect(page.getByTestId("rob-report").element().textContent).toContain("Gerber 2026");

    // Appraiser and date shown per result row.
    const appraiser = page.getByTestId("rob-appraiser");
    await expect.element(appraiser).toBeVisible();
    expect(appraiser.element().textContent).toContain("Morgan Lee");
    expect(appraiser.element().textContent).toContain("12 Nov 2026");

    // Legend is placed inside the sheet.
    const sheet = page.getByTestId("rob-sheet");
    await expect.element(sheet.getByRole("list", { name: "Legend" })).toBeVisible();

    // Open the appraisal view.
    await page.getByTestId("rob-appraisal").click();

    // Pinned result header sits outside the scrollable body and shows author+year from server.
    const resultHeader = page.getByTestId("rob-result-header");
    await expect.element(resultHeader).toBeVisible();
    expect(resultHeader.element().textContent).toContain("Gerber 2026, RoB 2");
    expect(resultHeader.element().textContent).toContain(
      "HbA1c at 12 months, primary analysis set",
    );
    const scrollBody = page.getByTestId("rob-scroll-body");
    await expect.element(scrollBody).toBeVisible();
    expect(scrollBody.element().contains(resultHeader.element())).toBe(false);

    // Title-only evidence is marked on the answer chip for 1.1.
    await expect.element(page.getByTestId("rob-weak-chip-1.1")).toBeVisible();

    // Switch to 1.2 where neither mention is adopted yet: every mention row visibly offers "Use as evidence".
    await page.getByRole("button", { name: /^1\.2/ }).click();
    await expect
      .poll(() => page.getByRole("button", { name: "Use as evidence" }).elements().length)
      .toBe(2);
    const useButtons = page.getByRole("button", { name: "Use as evidence" }).elements();
    for (const btn of useButtons) {
      expect(btn.className).not.toContain("opacity-0");
    }
  });
});
