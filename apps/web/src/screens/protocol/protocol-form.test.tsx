import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import * as Effect from "effect/Effect";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, test } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import { makeMockWorkbench } from "../../data/mock/index.ts";
import { PROJECTS } from "../../data/mock/protocol.ts";
import type { ProtocolRevision } from "../../data/schema.ts";
import { createAppRouter } from "../../router.tsx";
import { rememberReviewer } from "../project.tsx";
import { blankDoc, forSaving, toDoc } from "./document.ts";
import "../../styles.css";

const PROJECT = PROJECTS[0]!;
const LEAD = PROJECT.members.find((m) => m.roles.includes("lead"))!.actor_id;

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  unmount = undefined;
});

const bilingualRevision = (): ProtocolRevision => {
  const base = blankDoc();
  return {
    id: "rev-bilingual",
    project_id: PROJECT.id,
    seq: 1,
    parent_id: null,
    kind: "edit",
    document: {
      ...base,
      title: { en: "Bilingual review" },
      questions: [
        {
          id: "q1",
          label: { en: "Primary question" },
          population: { en: "Adults" },
          intervention: { en: "Treatment" },
          comparators: [{ id: "c1", text: { en: "Placebo" } }],
        },
      ],
      outcomes: [
        {
          id: "o1",
          category: "primary",
          name: { en: "Overall survival" },
          definition: { en: "Time from randomisation to death" },
        },
      ],
      search_topics: [
        {
          ...base.search_topics[0]!,
          criteria: [
            {
              id: "C1",
              slot: "population",
              polarity: "include",
              text: { en: "Adults aged 18 or older", de: "Erwachsene ab 18 Jahren" },
              decidable_at: ["title_abstract", "full_text"],
              applies_to: ["studies"],
            },
          ],
        },
      ],
    } as unknown as ProtocolRevision["document"],
    content_hash: "0".repeat(64),
    actor_id: LEAD,
    model: null,
    suggestion: null,
    accepted: null,
    ai_parts: [],
    warnings: [],
    note: null,
    created_at: "2026-10-29T09:00:00Z",
  };
};

describe("protocol form", () => {
  test("preserves outcome definitions, effect modifiers, and reference sets through toDoc and forSaving", () => {
    const raw = {
      ...blankDoc(),
      outcomes: [
        {
          id: "o1",
          category: "primary",
          name: { en: "Abstinence" },
          definition: { en: "6-month biochemically validated abstinence" },
          rationale: { en: "Standard clinical endpoint" },
        },
      ],
      effect_modifiers: [
        {
          id: "em1",
          label: { en: "Age group" },
          categories: ["<65", ">=65"],
        },
      ],
      search_topics: [
        {
          ...blankDoc().search_topics[0]!,
          reference_set: {
            development: [{ kind: "pmid", value: "12345678", note: "Key trial" }],
            validation: [{ kind: "doi", value: "10.1000/val", note: null }],
            press: {
              status: "done",
              reviewer: "Information specialist",
              reviewed_on: "2026-10-01",
            },
          },
        },
      ],
    };
    const parsed = toDoc(raw);
    expect("doc" in parsed).toBe(true);
    if (!("doc" in parsed)) return;
    const saved = forSaving(parsed.doc) as Record<string, unknown>;
    const outcomes = saved["outcomes"] as Array<Record<string, unknown>>;
    expect(outcomes[0]?.["definition"]).toEqual({
      en: "6-month biochemically validated abstinence",
    });
    expect(outcomes[0]?.["rationale"]).toEqual({ en: "Standard clinical endpoint" });
    const modifiers = saved["effect_modifiers"] as Array<Record<string, unknown>>;
    expect(modifiers[0]?.["categories"]).toEqual(["<65", ">=65"]);
    const topics = saved["search_topics"] as Array<Record<string, unknown>>;
    expect(topics[0]?.["reference_set"]).toEqual({
      development: [{ kind: "pmid", value: "12345678", note: "Key trial" }],
      validation: [{ kind: "doi", value: "10.1000/val" }],
      press: { status: "done", reviewer: "Information specialist", reviewed_on: "2026-10-01" },
    });
  });

  test("adds search topics, edits outcome definitions, effect modifiers, reference sets, and flags stale translations", async () => {
    const rev = bilingualRevision();
    const base = makeMockWorkbench();
    const workbench = {
      ...base,
      assistRevisions: () => Effect.succeed([rev]),
    };
    rememberReviewer(PROJECT.id, LEAD);
    const router = createAppRouter(
      workbench,
      createMemoryHistory({ initialEntries: [`/p/${PROJECT.id}/protocol`] }),
    );
    const container = document.createElement("div");
    container.style.height = "900px";
    document.body.replaceChildren(container);
    const root = createRoot(container);
    root.render(<RouterProvider router={router} />);
    unmount = () => root.unmount();

    await page.getByRole("button", { name: /Write a new version/i }).click();
    await expect.element(page.getByRole("button", { name: "Add a search topic" })).toBeVisible();

    // 1. Add a second search topic directly in the form, then remove it.
    expect(document.querySelectorAll("[data-testid=topic]")).toHaveLength(1);
    await page.getByRole("button", { name: "Add a search topic" }).click();
    await expect.poll(() => document.querySelectorAll("[data-testid=topic]").length).toBe(2);
    await page.getByRole("button", { name: /Remove search topic Topic 2/i }).click();
    await expect.poll(() => document.querySelectorAll("[data-testid=topic]").length).toBe(1);

    // 2. Edit outcome definition, add an effect modifier, type comma-separated subgroup categories,
    //    and add a reference set record.
    const defField = page.getByLabelText("Definition").first();
    await defField.fill("Updated survival definition");
    await page.getByRole("button", { name: "Add an effect modifier" }).click();
    await expect.element(page.getByTestId("effect-modifier")).toBeVisible();
    const catInput = page.getByLabelText("Subgroup categories (comma-separated)");
    await catInput.click();
    await userEvent.keyboard("young, old");
    await expect.element(catInput).toHaveValue("young, old");
    await page.getByRole("button", { name: "Add development record" }).click();
    await expect.element(page.getByLabelText("Development set identifier value 1")).toBeVisible();

    // 3. Editing a bilingual criterion's default-language text warns about stale translations
    //    and offers to clear them.
    const critInput = page.getByLabelText("Text of the criterion").first();
    await critInput.fill("Adults aged 21 or older");
    await expect.element(page.getByTestId("stale-translation-warning")).toBeVisible();
    await expect
      .element(page.getByTestId("stale-translation-warning"))
      .toMatchTextContent("translations (de) may be out of date");
    await page.getByRole("button", { name: "Clear stale translations" }).click();
    await expect
      .poll(() => document.querySelector("[data-testid=stale-translation-warning]"))
      .toBeNull();
  });

  test("rejects malformed reference_set YAML in toDoc instead of throwing on save", () => {
    const base = blankDoc();
    const malformed = {
      ...base,
      search_topics: [{ ...base.search_topics[0], reference_set: { development: "1234" } }],
    };
    const result = toDoc(malformed);
    expect("problem" in result).toBe(true);
    if ("problem" in result) {
      expect(result.problem).toContain("reference_set.development must be a list");
    }

    const valid = toDoc({
      ...base,
      search_topics: [
        {
          ...base.search_topics[0],
          reference_set: {
            development: [{ kind: "pmid", value: "12345678", note: "seed" }],
            validation: [],
          },
        },
      ],
    });
    expect("doc" in valid).toBe(true);
    if ("doc" in valid) {
      expect(() => forSaving(valid.doc)).not.toThrow();
    }
  });
});
