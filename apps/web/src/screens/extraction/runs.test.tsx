import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { Effect } from "effect";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, test } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { makeMockWorkbench, MOCK_RUN_ID } from "../../data/mock/index.ts";
import { PROJECTS, REVIEWER } from "../../data/mock/protocol.ts";
import type { Workbench } from "../../data/workbench.ts";
import { createAppRouter } from "../../router.tsx";
import { rememberReviewer } from "../project.tsx";
import "../../styles.css";

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
});

const mountWith = (path: string, workbench: Workbench) => {
  for (const project of PROJECTS) rememberReviewer(project.id, REVIEWER);
  const router = createAppRouter(workbench, createMemoryHistory({ initialEntries: [path] }));
  const container = document.createElement("div");
  container.style.height = "900px";
  document.body.replaceChildren(container);
  const root = createRoot(container);
  root.render(<RouterProvider router={router} />);
  return () => root.unmount();
};

describe("extraction runs and review polish", () => {
  test("keeps a field visible when another reviewer accepts it between assertions and review fetches", async () => {
    const base = makeMockWorkbench();
    // Simulate the race from #23: assertions returns empty, while extraction returns a field
    // already accepted by another reviewer.
    const workbench: Workbench = {
      ...base,
      assertions: () => Effect.succeed([]),
    };
    unmount = mountWith("/p/ivosidenib-cca/extraction", workbench);

    // The mock run has 21 fields, with field-01 already accepted in the review response.
    // None of the 21 fields may be dropped.
    await expect.element(page.getByRole("button", { name: /^All \(21\)$/ })).toBeVisible();
    await expect.element(page.getByTestId("open-value").first()).toBeVisible();
    expect(document.querySelectorAll("[data-testid=open-value]")).toHaveLength(21);
  });

  test("fills Importance cells, sizes row toggles, and marks unverified acceptances in each row", async () => {
    const base = makeMockWorkbench();
    const workbench: Workbench = {
      ...base,
      assertions: (input) =>
        Effect.map(base.extraction({ ...input, runId: MOCK_RUN_ID }), (review) => {
          const first = review.fields[0]!;
          return [
            {
              acceptance_id: first.acceptance?.id ?? "acc-1",
              run_id: MOCK_RUN_ID,
              document_hash: review.document.artifact_hash,
              layer_id: review.layer.id,
              key: first.key,
              value: first.proposals[0]?.value ?? "124",
              unit: first.spec.unit ?? null,
              policy: first.spec.policy,
              anchor_id: first.proposals[0]?.anchor_ids[0] ?? "",
              reviewer_id: REVIEWER,
              accepted_at: "2026-11-18T00:00:00Z",
              edited: false,
            },
          ];
        }),
      extraction: (input) =>
        Effect.map(base.extraction(input), (review) => ({
          ...review,
          fields: review.fields.map((f, i) =>
            i === 0
              ? {
                  ...f,
                  accepted: "janus" as const,
                  acceptance: {
                    id: f.acceptance?.id ?? "acc-1",
                    field_id: f.id,
                    run_id: MOCK_RUN_ID,
                    key: f.key,
                    path: "janus" as const,
                    value: f.proposals[0]?.value ?? "124",
                    unit: f.spec.unit ?? null,
                    edited: false,
                    anchor_id: f.proposals[0]?.anchor_ids[0] ?? "",
                    reviewer_id: REVIEWER,
                    accepted_at: "2026-11-18T00:00:00Z",
                    source_viewed_ms: 1200,
                    group: false,
                    recheck: false,
                    event_seq: 5,
                  },
                }
              : f,
          ),
        })),
      ledger: (input) =>
        Effect.succeed({
          ok: false,
          events: 10,
          checked_through_seq: 0,
          by_type: {},
          verify: {
            project_id: input.projectId,
            ok: false,
            checked: 10,
            checked_through_seq: 0,
            first_bad_seq: 1,
            reason: "tampered",
          },
        }),
    };
    unmount = mountWith("/p/ivosidenib-cca/extraction", workbench);

    await expect.element(page.getByTestId("extraction-ledger-note")).toBeVisible();
    // Each acceptance recorded after the break is marked unverified in its own row.
    await expect.element(page.getByTestId("row-unverified").first()).toBeVisible();
    // Standard importance cells are visible text, not empty.
    await expect.element(page.getByText("Standard").first()).toBeVisible();
    // Row toggle icons are at least 14px.
    const chevron = document.querySelector("tbody td button svg");
    expect(chevron).not.toBeNull();
    const box = chevron!.getBoundingClientRect();
    expect(box.width).toBeGreaterThanOrEqual(14);
    expect(box.height).toBeGreaterThanOrEqual(14);
  });

  test("review header puts model ID in hover, keeps one to-verify control, and puts Accept on open rows", async () => {
    const base = makeMockWorkbench();
    const workbench: Workbench = {
      ...base,
      extraction: (input) =>
        Effect.map(base.extraction(input), (review) => ({
          ...review,
          run: { ...review.run, model_identity: "qwen3-32b-test" },
          fields: review.fields.map((f, i) =>
            i === 1
              ? {
                  ...f,
                  agreement: "llm_only" as const,
                  spec: { ...f.spec, policy: "critical" as const },
                }
              : f,
          ),
        })),
    };
    unmount = mountWith(`/p/ivosidenib-cca/extraction/${MOCK_RUN_ID}`, workbench);

    await expect.element(page.getByText("1 of 21 accepted")).toBeVisible();
    // Model ID is not in visible header text, but is on hover.
    const header = document.querySelector("section[aria-label='Extracted fields'] header")!;
    expect(header.textContent).not.toContain("qwen3-32b-test");
    expect(header.querySelector("[title*='qwen3-32b-test']")).not.toBeNull();
    // Only one to-verify control (the filter toggle), no redundant "Next to verify" button.
    await expect
      .element(page.getByRole("button", { name: "Next to verify" }))
      .not.toBeInTheDocument();
    // Row-level Accept buttons appear on open rows.
    await expect.element(page.getByTestId("row-accept").first()).toBeVisible();
    // Critical LLM-only row uses the waits amber tone until accepted.
    const criticalLlmRow = document.querySelectorAll("[data-testid=field-row]")[1]!;
    expect(criticalLlmRow.querySelector("[data-waits=true]")).not.toBeNull();
  });
});
