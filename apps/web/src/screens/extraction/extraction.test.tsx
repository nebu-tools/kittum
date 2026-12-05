import { afterEach, describe, expect, test } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { MOCK_RUN_ID } from "../../data/mock/index.ts";
import { ManualClock, mount, press } from "../../test/app.tsx";
import { VIEW_MS } from "./ExtractionReview.tsx";

// The screen counts on-screen time on a clock these tests move by hand, so whether an accept is
// refused never depends on how fast the machine runs. A test moves the clock only once the page
// has been told what is in view, and the browser's reports still decide what is.
const RUN = `/p/ivosidenib-cca/extraction/${MOCK_RUN_ID}`;

let unmount: (() => void) | undefined;
afterEach(() => {
  release();
  unmount?.();
});

const notice = () => page.getByTestId("extraction-notice");
/** A group accept lists its fields first; a second a applies it. */
const groupAccept = async () => {
  await press("a");
  await expect.element(page.getByTestId("group-confirm")).toBeVisible();
  await press("a");
};
const selected = () =>
  document.querySelector("[data-testid=field-row][aria-selected=true]")?.textContent ?? "";
const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const frames = async (n: number) => {
  for (let i = 0; i < n; i++) await new Promise((resolve) => requestAnimationFrame(resolve));
};
// Room for the page images and the scroll under a full `pnpm check` (see the multi-line test).
const settle = { timeout: 15_000 };

/**
 * Holds back every IntersectionObserver report while `held` is set, as a browser may when the page
 * comes back from a hidden tab; `release` delivers them in order. The reports are the browser's own.
 */
let held: Array<() => void> | null = null;
// What each live observer last told the page about each element it observes: the share in view,
// or null before its first report. An element the observer stops observing is dropped, so a
// report from before a re-observe never counts.
const told = new Map<IntersectionObserver, Map<Element, number | null>>();
/** Whether some observer the page still uses has told it that `element` is in view, at least
 * `share` of it. */
const toldInView = (element: Element, share: number) =>
  [...told.values()].some((seen) => (seen.get(element) ?? -1) >= share);
/** Whether some observer the page still uses has told it that less than `share` is in view. */
const toldOutOfView = (element: Element, share: number) =>
  [...told.values()].some((seen) => {
    const ratio = seen.get(element);
    return ratio !== undefined && ratio !== null && ratio < share;
  });
const RealObserver = window.IntersectionObserver;
window.IntersectionObserver = class extends RealObserver {
  constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
    super((entries, observer) => {
      const deliver = () => {
        callback(entries, observer);
        const seen = told.get(observer);
        for (const e of entries) {
          if (seen?.has(e.target)) seen.set(e.target, e.isIntersecting ? e.intersectionRatio : 0);
        }
      };
      if (held) held.push(deliver);
      else deliver();
    }, options);
    told.set(this, new Map());
  }
  override observe(target: Element) {
    told.get(this)?.set(target, null);
    super.observe(target);
  }
  override unobserve(target: Element) {
    told.get(this)?.delete(target);
    super.unobserve(target);
  }
  override disconnect() {
    told.delete(this);
    super.disconnect();
  }
};
const highlights = () => [
  ...document.querySelectorAll<HTMLElement>("[data-testid=source-highlight]"),
];
/** Waits until the page has been told that every box of the selected source is in view, as the
 * viewer counts it (90% of each box). */
const sourceInView = () =>
  expect
    .poll(() => {
      const boxes = highlights();
      return boxes.length > 0 && boxes.every((b) => toldInView(b, 0.9));
    }, settle)
    .toBe(true);
/** The two agreeing standard fields a group accept takes, at the end of the mock list. */
const groupRows = () =>
  [...document.querySelectorAll<HTMLElement>("[data-testid=field-row]")].filter(
    (r) =>
      r.querySelector("[data-policy=standard]") !== null && r.textContent?.includes("Both agree"),
  );
/** Scrolls the group's rows into view and waits until the page has been told each one wholly is. */
const showGroupRows = async () => {
  const rows = groupRows();
  expect(rows).toHaveLength(2);
  rows.at(-1)!.scrollIntoView({ block: "end" });
  await expect.poll(() => rows.every((r) => toldInView(r, 0.99)), settle).toBe(true);
  return rows;
};
const HIDDEN_MS = 2500;
// These tests wait on the page several times; the default 15 s budget would cut them short.
const BUDGET = 60_000;
const hold = () => {
  held = [];
};
const release = () => {
  const queued = held ?? [];
  held = null;
  for (const deliver of queued) deliver();
};

/** Hides or shows the page as switching tabs does, for the page's own visibility checks. */
const setHidden = (hidden: boolean) => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (hidden ? "hidden" : "visible"),
  });
  document.dispatchEvent(new Event("visibilitychange"));
};

// Every test waits on page images and the scroll; a loaded machine can take longer than 15 s.
describe("extraction review", { timeout: BUDGET }, () => {
  test("accepts a value only after its source was on screen, and makes the reviewer pick between paths", async () => {
    const accepted: Array<{ fieldId: string; path: string; sourceViewedMs: number }> = [];
    const clock = new ManualClock();
    const app = mount(RUN, {
      clock,
      log: (call, detail) => {
        if (call === "accept") accepted.push(detail as (typeof accepted)[number]);
      },
    });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted")).toBeVisible();

    await press("Tab"); // patients randomised to ASC alone
    expect(selected()).toContain("Patients randomised");
    await press("Enter");
    await expect
      .element(notice())
      .toMatchTextContent("Look at the highlighted source before accepting");
    await sourceInView();
    clock.advance(VIEW_MS - 1);
    await press("Enter");
    await expect.element(notice()).toMatchTextContent("Look at the highlighted source");
    clock.advance(1);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted")).toBeVisible();
    expect(accepted).toHaveLength(1);
    expect(accepted[0]?.sourceViewedMs).toBe(VIEW_MS);

    // The hazard ratio: Janus read 0.69, the LLM path the post-hoc 0.68.
    for (let i = 0; i < 6; i++) await press("Tab"); // accepting moved on by one
    expect(selected()).toContain("Adjusted hazard ratio");
    await sourceInView();
    clock.advance(VIEW_MS + 200);
    await press("Enter");
    await expect.element(notice()).toMatchTextContent("The paths disagree");
    await press("1");
    await sourceInView();
    clock.advance(VIEW_MS + 200);
    await press("Enter");
    await expect.element(page.getByText("3 of 21 accepted")).toBeVisible();
    expect(accepted.at(-1)).toEqual(expect.objectContaining({ path: "janus" }));
  });

  test("accepts as a group only the agreeing standard fields that were on screen, for as long as they were", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    // The two agreeing standard fields are last in the list, below the fold: a group accept
    // now would take values the reviewer never saw, however long the screen has been open.
    clock.advance(VIEW_MS + 300);
    // The batch names its fields before it applies.
    await press("a");
    await expect
      .element(page.getByTestId("group-confirm"))
      .toMatchTextContent(/Patients with any adverse event.*Patients with any adverse event/);
    await press("a");
    await expect.element(notice(), settle).toMatchTextContent("has been on screen long enough");
    expect(app.workbench.groupAccepts).toHaveLength(0);

    const rows = await showGroupRows();
    expect(rows.map((r) => r.textContent)).toEqual([
      expect.stringContaining("Patients with any adverse event"),
      expect.stringContaining("Patients with any adverse event"),
    ]);
    clock.advance(VIEW_MS + 300);
    await groupAccept();
    await expect.element(page.getByText("3 of 21 accepted"), settle).toBeVisible();
    const [group] = app.workbench.groupAccepts;
    expect(group?.fieldIds).toEqual(rows.map((r) => r.dataset["fieldId"]));
    // The time they were on screen, not the time since the screen opened.
    expect(group?.listViewedMs).toBe(VIEW_MS + 300);
  });

  test("does not count the time the tab was hidden towards a group accept", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    // The rows come into view as the page goes to another tab: the browser's reports reach the
    // page while it is hidden, and no time may run then.
    const rows = groupRows();
    expect(rows).toHaveLength(2);
    hold();
    rows.at(-1)!.scrollIntoView({ block: "end" });
    await expect.poll(() => (held?.length ?? 0) > 0, settle).toBe(true);
    setHidden(true);
    release();
    clock.advance(HIDDEN_MS);
    // Back, the fresh reports wait: nothing has been on screen since the return.
    hold();
    setHidden(false);
    await groupAccept();
    await expect.element(notice(), settle).toMatchTextContent("has been on screen long enough");
    expect(app.workbench.groupAccepts).toHaveLength(0);
    // Their time runs once the page has said they are in view again. A browser need not send a
    // fresh report for rows that never left the screen, so scroll them off and back on.
    release();
    const list = document.querySelector<HTMLElement>("[data-testid=fields]")!;
    list.scrollTop = 0;
    await expect
      .poll(
        () => rows[0]!.getBoundingClientRect().top > list.getBoundingClientRect().bottom,
        settle,
      )
      .toBe(true);
    await frames(2); // the browser has seen the rows leave before they come back
    await showGroupRows();
    clock.advance(VIEW_MS + 100);
    await groupAccept();
    await expect.element(page.getByText("3 of 21 accepted"), settle).toBeVisible();
    expect(app.workbench.groupAccepts[0]?.listViewedMs).toBe(VIEW_MS + 100);
  });

  test("does not count the time the tab was hidden towards a source's view", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    // Its reports wait until the page has drawn.
    hold();
    await press("Tab"); // patients randomised to ASC alone, on page 6
    await expect
      .poll(() => document.querySelector<HTMLImageElement>("[data-page='6'] img")?.complete, settle)
      .toBe(true);
    await expect.element(page.getByTestId("source-highlight").first(), settle).toBeVisible();
    // A glance at the source, a while in another tab, and back: not a look at it.
    release();
    setHidden(true);
    clock.advance(HIDDEN_MS);
    setHidden(false);
    await press("Enter");
    await expect.element(notice(), settle).toMatchTextContent("Look at the highlighted source");
    expect(app.workbench.acceptances).toHaveLength(0);
    // Its time runs again once the page is back and has been told the source is in view.
    await sourceInView();
    clock.advance(VIEW_MS + 200);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted"), settle).toBeVisible();
    expect(app.workbench.acceptances[0]?.sourceViewedMs).toBe(VIEW_MS + 200);
  });

  test("does not resume a group's time on return until a fresh report says the rows are in view", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    const list = document.querySelector<HTMLElement>("[data-testid=fields]")!;
    const rows = await showGroupRows();
    // Away, the list scrolls off the two rows; back, the observer is slow to say so.
    setHidden(true);
    hold();
    list.scrollTop = 0;
    await expect
      .poll(
        () => rows[0]!.getBoundingClientRect().top > list.getBoundingClientRect().bottom,
        settle,
      )
      .toBe(true);
    setHidden(false);
    clock.advance(VIEW_MS + 200);
    await groupAccept();
    await expect.element(notice(), settle).toMatchTextContent("has been on screen long enough");
    expect(app.workbench.groupAccepts).toHaveLength(0);
    // Once the reports arrive, the rows count only when they are in view again.
    release();
    await expect.poll(() => rows.every((r) => toldOutOfView(r, 0.99)), settle).toBe(true);
    clock.advance(VIEW_MS + 200);
    await groupAccept();
    await expect.element(notice(), settle).toMatchTextContent("has been on screen long enough");
    await showGroupRows();
    clock.advance(VIEW_MS + 100);
    await groupAccept();
    await expect.element(page.getByText("3 of 21 accepted"), settle).toBeVisible();
  });

  test("does not resume a source's time on return until a fresh report says it is in view", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    hold(); // as above: the glance starts when the reports are let through
    await press("Tab"); // patients randomised to ASC alone, on page 6
    await expect
      .poll(() => document.querySelector<HTMLImageElement>("[data-page='6'] img")?.complete, settle)
      .toBe(true);
    const box = page.getByTestId("source-highlight").first();
    await expect.element(box, settle).toBeVisible();
    release();
    // Away, the viewer scrolls the source out of view, its page still drawn; back, the observer
    // is slow to say so.
    const highlight = document.querySelector<HTMLElement>("[data-testid=source-highlight]")!;
    const scroller = scrollParent(highlight);
    // The pages above give the viewer the height to scroll the source below its bottom edge.
    // Until their images load, the scroll stops short.
    await expect
      .poll(
        () =>
          [...document.querySelectorAll<HTMLImageElement>("[data-page] img")].every(
            (i) => i.complete,
          ),
        settle,
      )
      .toBe(true);
    setHidden(true);
    hold();
    // Scroll until the source sits below the bottom edge; a scroll that stops short fails here.
    await expect
      .poll(() => {
        const below =
          highlight.getBoundingClientRect().top - scroller.getBoundingClientRect().bottom;
        if (below <= 40) scroller.scrollTop -= 40 - below;
        return below > 0;
      }, settle)
      .toBe(true);
    await pause(300);
    setHidden(false);
    clock.advance(VIEW_MS + 200);
    expect(highlight.getBoundingClientRect().top).toBeGreaterThan(
      scroller.getBoundingClientRect().bottom,
    );
    await press("Enter");
    await expect.element(notice(), settle).toMatchTextContent("Look at the highlighted source");
    expect(app.workbench.acceptances).toHaveLength(0);
    // The refusal brings the source back; once the reports arrive, its time runs again.
    release();
    await sourceInView();
    clock.advance(VIEW_MS);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted"), settle).toBeVisible();
  });

  test("does not count time before the page image has drawn", async () => {
    const clock = new ManualClock();
    // The pages arrive only when the test lets them.
    let arrive = () => {};
    const pagesUntil = new Promise<void>((resolve) => (arrive = resolve));
    const app = mount(RUN, { clock, pagesUntil });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    await press("Tab"); // patients randomised to ASC alone, on page 6
    clock.advance(VIEW_MS + 300);
    expect(document.querySelector("[data-page='6'] img")).toBeNull();
    await press("Enter");
    await expect.element(notice()).toMatchTextContent("Look at the highlighted source");
    arrive();

    await expect
      .poll(() => document.querySelector<HTMLImageElement>("[data-page='6'] img")?.complete, settle)
      .toBe(true);
    await sourceInView();
    clock.advance(VIEW_MS);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted")).toBeVisible();
  });

  test("never accepts a value whose page image failed to load", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock, brokenPages: [6] });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted")).toBeVisible();
    await press("Tab");
    await expect.element(page.getByText("Page 6 could not load.")).toBeVisible();
    clock.advance(VIEW_MS + 300);
    await press("Enter");
    await expect.element(notice()).toMatchTextContent("Look at the highlighted source");
    expect(app.workbench.acceptances).toHaveLength(0);
  });

  test("time on one path's source does not count for the other path's", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted")).toBeVisible();
    for (let i = 0; i < 8; i++) await press("Tab");
    expect(selected()).toContain("Adjusted hazard ratio");
    await press("1"); // Janus: 0.69 from the primary analysis
    await sourceInView();
    clock.advance(VIEW_MS + 300);
    await press("2"); // LLM: 0.68 from the sensitivity analysis, a different sentence
    await press("Enter");
    await expect.element(notice()).toMatchTextContent("Look at the highlighted source");
    expect(app.workbench.acceptances).toHaveLength(0);

    await sourceInView();
    clock.advance(VIEW_MS);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted")).toBeVisible();
    expect(app.workbench.acceptances.at(-1)).toEqual(
      expect.objectContaining({ fieldId: "field-09", path: "llm", edit: null }),
    );
  });

  test("accepting an edited value keeps the edit and the span it came from", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    await expect.element(page.getByText("1 of 21 accepted")).toBeVisible();
    for (let i = 0; i < 3; i++) await press("Tab");
    expect(selected()).toContain("Median follow-up");

    // Select the number on the page, as a drag over the text layer would.
    await expect.poll(() => wordSpan("21·7")).toBeTruthy();
    const word = wordSpan("21·7")!;
    const range = document.createRange();
    range.selectNodeContents(word);
    getSelection()?.removeAllRanges();
    getSelection()?.addRange(range);
    word.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));

    await press("e");
    await expect.element(notice()).toMatchTextContent("Edited to “21·7”");
    await sourceInView();
    clock.advance(VIEW_MS);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted")).toBeVisible();
    const accepted = app.workbench.acceptances.at(-1);
    expect(accepted?.edit).toEqual({
      value: "21·7",
      start: Number(word.dataset["s"]),
      end: Number(word.dataset["e"]),
      quote: "21·7",
      boxes: [expect.objectContaining({ page: 6 })],
    });
  });

  test("needs every line of a multi-line source on screen, not only the first", async () => {
    const clock = new ManualClock();
    const app = mount(RUN, { clock });
    unmount = app.unmount;
    // `expect.poll` and `expect.element` give up after 1 s by default; under a full
    // `pnpm check` the page images and the scroll can take longer than that, so the waits get room.
    await expect.element(page.getByText("1 of 21 accepted"), settle).toBeVisible();
    await press("Tab"); // "randomly assigned to ASC alone (n=81)" breaks over two lines
    await expect
      .poll(
        () => document.querySelectorAll("[data-page='6'] [data-testid=source-highlight]").length,
        settle,
      )
      .toBe(2);
    // Every page image, not only page 6: the pages below give the viewer the height to scroll
    // the source down to its bottom edge. Until they load, the scroll stops short.
    await expect
      .poll(
        () =>
          [...document.querySelectorAll<HTMLImageElement>("[data-page] img")].every(
            (i) => i.complete,
          ),
        settle,
      )
      .toBe(true);
    const [first, second] = [
      ...document.querySelectorAll<HTMLElement>("[data-page='6'] [data-testid=source-highlight]"),
    ];
    const scroller = scrollParent(first!);

    // The first line sits just above the bottom edge; at most a sliver of the second shows.
    const bottom = scroller.getBoundingClientRect().bottom;
    // Scroll until the line lands there; a scroll that stops short fails here, not below.
    await expect
      .poll(() => {
        scroller.scrollTop += first!.getBoundingClientRect().bottom - bottom + 2;
        const gap = bottom - first!.getBoundingClientRect().bottom;
        return gap >= 0 && gap < 4;
      }, settle)
      .toBe(true);
    const rest = second!.getBoundingClientRect();
    expect((bottom - rest.top) / rest.height).toBeLessThan(0.5);
    // The page has been told the second line is out of view before any time passes.
    await expect.poll(() => toldOutOfView(second!, 0.9), settle).toBe(true);
    clock.advance(VIEW_MS + 300);
    await press("Enter");
    await expect.element(notice(), settle).toMatchTextContent("Look at the highlighted source");
    expect(app.workbench.acceptances).toHaveLength(0);

    // The refusal brought the source back into view; centre it to be sure, and the gate opens.
    first!.scrollIntoView({ block: "center" });
    await sourceInView();
    clock.advance(VIEW_MS);
    await press("Enter");
    await expect.element(page.getByText("2 of 21 accepted"), settle).toBeVisible();
  });
});

const scrollParent = (element: HTMLElement): HTMLElement => {
  let node = element.parentElement;
  while (
    node &&
    !(node.scrollHeight > node.clientHeight && getComputedStyle(node).overflowY !== "visible")
  ) {
    node = node.parentElement;
  }
  if (!node) throw new Error("no scrolling ancestor");
  return node;
};

const wordSpan = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("[data-page='6'] .text-layer > span")].find(
    (span) => span.textContent === text,
  );
