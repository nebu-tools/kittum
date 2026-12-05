// Writing the protocol in a form (DESIGN.md, "Protocol"). The lead fills in the questions, the
// criteria, the sources and their queries in place, or asks a model for a draft of the whole
// protocol or for changes to one part. Every save, draft, suggestion, accepted selection, and
// restore is a revision in one history, with its author: a person or a model. `,` and `.` step
// through the history without changing anything; `r` restores the revision on screen as a new
// one. Fields a model wrote carry an AI mark that names the model until a person changes them, and
// the publication records them for the AI disclosure. Hit counts run no search.
import { useRouteContext, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ReactNode } from "react";

import type {
  AiMark,
  AssistModel,
  AssistOutcome,
  ProtocolDiff,
  ProtocolIssue,
  ProtocolRevision,
  QueryCount,
  QueryDialect,
  SuggestedChange,
} from "../../data/schema.ts";
import { run, WorkbenchError } from "../../data/workbench.ts";
import { MODE_LABELS } from "../../lib/labels.ts";
import { formatTime } from "../../lib/format.ts";
import { Button } from "../../ui/Button.tsx";
import { Field, Select, TextArea, failure } from "../../ui/Form.tsx";
import { Instructions } from "./Instructions.tsx";
import { Key } from "../../ui/Key.tsx";
import { useKeys } from "../../ui/keys.ts";
import { useProject } from "../project.tsx";
import {
  blankDoc,
  CTGOV,
  dialectOf,
  docOf,
  forSaving,
  freshId,
  marksOn,
  partName,
  PRESETS,
  presetOf,
  PUBMED,
  SOURCE_NAME,
  strategyPath,
  toDoc,
  valueAt,
  withPreset,
} from "./document.ts";
import type { Draft } from "./draft.ts";
import type { Preset } from "./document.ts";
import type {
  Criterion,
  Doc,
  EffectModifier,
  IdentifierKind,
  KnownInclude,
  Localized,
  Outcome,
  Question,
  ReferenceSet,
  Source,
  Topic,
} from "./document.ts";

/** An unsaved protocol in the form: edited from `base`, or new when `base` is null. */
export interface Working {
  readonly doc: Doc;
  readonly base: ProtocolRevision | null;
}

/** Where the form was: its unsaved protocol, if any, and the revision on screen. */
export interface Handover {
  readonly working: Working | null;
  readonly selected: string | null;
  /** The revision `working` was edited from, by ID, when only the ID is known, as for the open
   * draft the server holds; the form finds it in the history. */
  readonly baseId?: string | null;
}

/** What the form shows, and whether it may hand over to YAML: not while it loads its revisions,
 * saves, or waits for a draft, since what it shows is about to change. */
export type FormState = Handover & { readonly shown: Working | null; readonly ready: boolean };

const KIND: Record<ProtocolRevision["kind"], string> = {
  draft: "Draft",
  suggestion: "Suggested changes",
  accepted: "Changes accepted",
  edit: "Written by hand",
  restore: "Restored",
};

const SLOTS: Record<string, string> = {
  population: "Population",
  intervention: "Intervention",
  comparator: "Comparator",
  outcome: "Outcome",
  study_type: "Study type",
  other: "Other",
};

const STAGES: ReadonlyArray<readonly [string, string]> = [
  ["title_abstract", "Title and abstract"],
  ["full_text", "Full text"],
];

/** The screening modes, in the order a lead weighs them. */
const MODES = ["M1", "M2", "M3", "S"] as const;

/** "45 s", "2 min 5 s". */
const elapsed = (seconds: number) =>
  seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;

function useElapsed(running: boolean) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!running) return;
    const started = Date.now();
    const timer = window.setInterval(
      () => setSeconds(Math.floor((Date.now() - started) / 1000)),
      500,
    );
    return () => {
      window.clearInterval(timer);
      setSeconds(0);
    };
  }, [running]);
  return seconds;
}

/** Who wrote a revision: its model, or the person who saved it. */
const authorOf = (r: ProtocolRevision, people: ReadonlyMap<string, string>) =>
  r.model ? r.model.recipe_id : (people.get(r.actor_id) ?? "Someone");

/** A problem the server found, in the words a person reads. */
const plainIssue = (message: string) =>
  /at least 1 character|needs text in the default language/.test(message)
    ? "This field is empty."
    : message;

/** Where a problem is, in the form's words: "Question 1, population", "Criterion C2". */
const whereIn = (doc: Doc, path: string) => {
  const q =
    /^questions\[(\d+)\](?:\.(label|short_label|population|intervention|comparators\[(\d+)\]))?/.exec(
      path,
    );
  if (q) {
    const n = Number(q[1]) + 1;
    if (q[3] !== undefined) return `Question ${n}, comparator ${Number(q[3]) + 1}`;
    const part = q[2] === "label" ? "question" : q[2] === "short_label" ? "short label" : q[2];
    return part ? `Question ${n}, ${part}` : `Question ${n}`;
  }
  const o = /^outcomes\[(\d+)\]/.exec(path);
  if (o) return `Outcome ${Number(o[1]) + 1}`;
  const t =
    /^search_topics\[(\d+)\](?:\.(criteria|source_plan\.sources)\[(\d+)\](?:\.(\w+))?)?/.exec(path);
  const topic = t ? doc.search_topics[Number(t[1])] : undefined;
  if (t && topic) {
    if (t[2] === "criteria")
      return `Criterion ${topic.criteria[Number(t[3])]?.id ?? Number(t[3]) + 1}`;
    if (t[2]) {
      const source = topic.source_plan.sources[Number(t[3])];
      const name = source?.name || `source ${Number(t[3]) + 1}`;
      return t[4] === "strategy" ? `${name}, query` : name;
    }
    return path.includes(".criteria") ? "Eligibility criteria" : "Search topic";
  }
  return path === "title" || path.startsWith("title.") ? "Title" : path || "The protocol";
};

/** The issues at a field, by the index path the compiler gives them (`questions[0].label.en`). */
const issuesAt = (issues: ReadonlyArray<ProtocolIssue>, at: string) =>
  issues.filter((i) => i.path === at || i.path.startsWith(`${at}.`) || i.path.startsWith(`${at}[`));

type Counted =
  | { readonly state: "counting" }
  | { readonly state: "done"; readonly count: QueryCount }
  | { readonly state: "failed"; readonly message: string };

type Mutable<T> = { -readonly [K in keyof T]: T[K] };

export function Assistant({
  barSlot,
  handover,
  paused,
  draft,
  onCurrent,
  onPublished,
}: {
  /** Where the revision bar goes: the screen's toolbar, outside the form's scroll. */
  barSlot: HTMLElement | null;
  /** True while the screen switches to YAML: the form's keys wait, so none acts on what it hands
   * over. */
  paused: boolean;
  /** Where to open: the form as the lead left it, or a protocol from the YAML view. */
  handover: Handover | null;
  /** The project's open draft, which every change to the form is saved to. */
  draft: Draft;
  /** Where the form is and what it shows, so the YAML view opens the same protocol and the
   * form comes back to the same place. */
  onCurrent: (current: FormState) => void;
  onPublished: (message: string) => void;
}) {
  const { workbench } = useRouteContext({ from: "/p/$projectId" });
  const router = useRouter();
  const { project, me, protocol } = useProject();
  const caller = useMemo(
    () => ({ projectId: project.id, as: me.actor_id }),
    [project.id, me.actor_id],
  );
  const people = useMemo(
    () => new Map(project.members.map((m) => [m.actor_id, m.display_name])),
    [project.members],
  );
  const [revisions, setRevisions] = useState<ReadonlyArray<ProtocolRevision> | null>(null);
  const [at, setAt] = useState(0);
  const [working, setWorking] = useState<Working | null>(handover?.working ?? null);
  const [selected] = useState(handover?.selected ?? null);
  const [baseId] = useState(handover?.baseId ?? null);
  const [issues, setIssues] = useState<ReadonlyArray<ProtocolIssue>>([]);
  const [saving, setSaving] = useState(false);
  const [model, setModel] = useState<AssistModel | null>(null);
  const [drafting, setDrafting] = useState(false);
  const [describing, setDescribing] = useState(false);
  const [failed, setFailed] = useState<AssistOutcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [counts, setCounts] = useState<ReadonlyMap<string, Counted>>(new Map());
  const [publishReason, setPublishReason] = useState("");

  const reload = useCallback(
    async (select?: string) => {
      const found = await run(workbench.assistRevisions(caller));
      setRevisions(found);
      const index = select ? found.findIndex((r) => r.id === select) : found.length - 1;
      setAt(Math.max(0, index));
    },
    [workbench, caller],
  );

  useEffect(() => {
    let live = true;
    run(workbench.assistRevisions(caller)).then(
      (found) => {
        if (!live) return;
        setRevisions(found);
        const index = selected ? found.findIndex((r) => r.id === selected) : -1;
        setAt(index >= 0 ? index : Math.max(0, found.length - 1));
        const base = baseId ? found.find((r) => r.id === baseId) : undefined;
        if (base) setWorking((w) => (w && !w.base ? { ...w, base } : w));
      },
      (e) => live && setError(failure(e, "Kittum could not load the revisions.")),
    );
    run(workbench.assistModel(caller)).then(
      (found) => live && setModel(found),
      () => live && setModel({ configured: false }),
    );
    return () => {
      live = false;
    };
  }, [workbench, caller, selected, baseId]);

  const count = useCallback(
    (dialect: QueryDialect, strategy: string) => {
      const key = `${dialect}|${strategy}`;
      setCounts((c) => new Map(c).set(key, { state: "counting" }));
      run(workbench.countHits({ ...caller, dialect, strategy })).then(
        (found) => setCounts((c) => new Map(c).set(key, { state: "done", count: found })),
        (e) =>
          setCounts((c) =>
            new Map(c).set(key, {
              state: "failed",
              message:
                e instanceof WorkbenchError && e.message
                  ? e.message
                  : `Kittum could not count the hits in ${SOURCE_NAME[dialect]}.`,
            }),
          ),
      );
    },
    [workbench, caller],
  );
  const countOf = (dialect: QueryDialect, strategy: string) => counts.get(`${dialect}|${strategy}`);

  const current = revisions?.[at] ?? null;
  const newest = revisions ? at === revisions.length - 1 : true;
  const shown: Working | null =
    working ?? (current ? { doc: docOf(current), base: current } : null);
  useEffect(
    () =>
      onCurrent({
        working,
        selected: current?.id ?? null,
        shown: working ?? (current ? { doc: docOf(current), base: current } : null),
        // An open draft box or a failed draft holds the lead's description; a switch would drop it.
        ready: revisions !== null && !saving && !drafting && !describing && failed === null,
      }),
    [onCurrent, working, current, revisions, saving, drafting, describing, failed],
  );

  const step = (by: number) => {
    if (!revisions?.length || working) return;
    setAt((i) => Math.min(revisions.length - 1, Math.max(0, i + by)));
    setError(null);
  };

  const act = async (work: () => Promise<string | undefined>, what: string) => {
    setError(null);
    try {
      const select = await work();
      await reload(select);
    } catch (e) {
      setError(failure(e, what));
    }
  };

  const restore = () =>
    current &&
    act(
      async () => (await run(workbench.restoreRevision({ ...caller, revisionId: current.id }))).id,
      "Kittum could not restore the revision.",
    );

  // The first change starts the unsaved protocol from the revision shown. Every change goes to
  // the open draft, so another lead, or this one after a reload, finds it.
  const edit = (doc: Doc) => {
    const base = working ? working.base : current;
    setWorking({ doc, base });
    draft.change(JSON.stringify(forSaving(doc)), base?.id ?? null);
  };

  /** The unsaved protocol is gone from the form: saved as a revision, replaced, or dropped. */
  const closeDraft = () =>
    draft.discard().catch((e) => setError(failure(e, "Kittum could not discard the draft.")));

  const save = async () => {
    if (!working || saving) return;
    const source = forSaving(working.doc);
    setSaving(true);
    setError(null);
    try {
      const report = await run(workbench.validateProtocol(source));
      if (!report.ok) {
        setIssues(report.issues ?? []);
        return;
      }
      const saved = await run(
        workbench.saveRevision({ ...caller, source, baseId: working.base?.id ?? null }),
      );
      setWorking(null);
      setIssues([]);
      await closeDraft();
      await reload(saved.id);
    } catch (e) {
      setError(failure(e, "Kittum could not save the revision."));
    } finally {
      setSaving(false);
    }
  };

  const discard = () => {
    setWorking(null);
    setIssues([]);
    setError(null);
    void closeDraft();
  };

  // Ctrl+Enter saves the form from anywhere on the screen, a field included.
  const onSaveKey = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || !working) return;
    if (drafting || describing || paused) return; // the description's Ctrl+Enter asks for the draft
    event.preventDefault();
    void save();
  });
  useEffect(() => {
    window.addEventListener("keydown", onSaveKey);
    return () => window.removeEventListener("keydown", onSaveKey);
  }, []);

  useKeys((event) => {
    if (paused || drafting || describing || !current || working) return false;
    if (event.key === ",") return (step(-1), true);
    if (event.key === ".") return (step(1), true);
    if (event.key === "r" && !newest) return (void restore(), true);
    return false;
  });

  const askForDraft = async (description: string) => {
    setDrafting(true);
    setFailed(null);
    setError(null);
    try {
      const outcome = await run(workbench.draftProtocol({ ...caller, description }));
      if (outcome.revision) {
        setDescribing(false);
        setWorking(null);
        await closeDraft();
        await reload(outcome.revision.id);
      } else setFailed(outcome);
    } catch (e) {
      setError(failure(e, "The model did not answer."));
    } finally {
      setDrafting(false);
    }
  };

  const fromPublished = async () => {
    setError(null);
    try {
      const parsed = await run(
        workbench.parseProtocol(await run(workbench.protocolSource(project.id))),
      );
      const read = parsed.source ? toDoc(parsed.source) : null;
      if (read && "doc" in read) setWorking({ doc: read.doc, base: null });
      else setError(read?.problem ?? "Kittum could not read the published version.");
    } catch (e) {
      setError(failure(e, "Kittum could not load the published version."));
    }
  };

  if (revisions === null) {
    return <p className="p-8 text-sm text-ink-2">{error ?? "Loading the revisions."}</p>;
  }
  if (drafting || failed || describing) {
    return (
      <DraftPrompt
        busy={drafting}
        failed={failed}
        error={error}
        model={model}
        onDraft={askForDraft}
        onCancel={() => {
          setFailed(null);
          setDescribing(false);
        }}
      />
    );
  }
  if (!shown) {
    return (
      <Start
        model={model}
        published={protocol !== null}
        error={error}
        onBlank={() => setWorking({ doc: blankDoc(), base: null })}
        onPublished={() => void fromPublished()}
        onDescribe={() => setDescribing(true)}
      />
    );
  }

  return (
    // The form at about 880px with its revision panel beside it, in the lead pages' column; one
    // scroll for the page, the revision bar and the panel stay in view. The history is a list
    // that opens from the revision bar.
    <div className="h-full min-h-0 overflow-y-auto bg-paper" data-form-scroll>
      {/* The page's top edge fades, so a field that scrolls out reads as scrolled, not cut. */}
      <div
        aria-hidden="true"
        data-form-cover
        className="pointer-events-none sticky top-0 z-20 -mb-5 h-5 bg-linear-to-b from-paper to-transparent"
      />
      <div className="mx-auto grid max-w-[1616px] grid-cols-[minmax(0,1000px)_380px] items-start gap-8 px-8 pt-5 pb-12">
        <FormView
          barSlot={barSlot}
          at={at}
          onSelect={(i) => {
            if (working) return;
            setAt(i);
            setError(null);
          }}
          onDescribe={model?.configured ? () => setDescribing(true) : null}
          key={working?.base?.id ?? current?.id ?? "new"}
          working={working}
          shown={shown}
          revisions={revisions}
          current={current}
          newest={newest}
          people={people}
          model={model}
          issues={issues}
          saving={saving}
          countOf={countOf}
          onCount={count}
          onEdit={edit}
          onSave={() => void save()}
          onDiscard={discard}
          onStep={step}
          onRestore={() => void restore()}
          onNewest={() => setAt(revisions.length - 1)}
          onImproved={(outcome) => {
            if (outcome.revision) return reload(outcome.revision.id);
            setError(
              outcome.unchanged
                ? "The model suggests no change to this part."
                : `The model's answer still had problems after ${outcome.attempts} tries. ${(outcome.issues ?? []).map((i) => `${i.path}: ${i.message}`).join(". ")}`,
            );
            return Promise.resolve();
          }}
          onError={setError}
        />
        <aside
          className="sticky top-5 max-h-[calc(100vh-9rem)] overflow-y-auto pr-1"
          aria-label="Revision details"
        >
          {error ? (
            <p
              role="alert"
              className="mb-4 border-l-2 border-exclude pl-3 text-sm text-exclude"
              data-testid="assist-error"
            >
              {error}
            </p>
          ) : null}
          {working ? (
            <Unsaved
              working={working}
              next={revisions.length + 1}
              issues={issues}
              saving={saving}
              drafts={Boolean(model?.configured)}
              onSave={() => void save()}
              onDiscard={discard}
            >
              <Publish
                versionLabel={protocol?.next_label ?? working.doc.version_label}
                inForce={protocol?.protocol.version_label ?? null}
                reason={publishReason}
                onReasonChange={setPublishReason}
                before={[
                  ...(issues.length
                    ? [
                        `Fix the ${issues.length === 1 ? "problem" : `${issues.length} problems`} the form marks in red.`,
                      ]
                    : []),
                  `Save your changes as revision ${revisions.length + 1}.`,
                ]}
              />
            </Unsaved>
          ) : current?.kind === "suggestion" && current.suggestion && current.parent_id ? (
            <>
              <SuggestionReview
                key={current.id}
                revision={current}
                base={revisions.find((r) => r.id === current.parent_id) ?? null}
                countOf={countOf}
                onCount={count}
                onAccept={(ids) =>
                  act(
                    async () =>
                      (
                        await run(
                          workbench.acceptChanges({
                            ...caller,
                            suggestionId: current.id,
                            changeIds: ids,
                          }),
                        )
                      ).id,
                    "Kittum could not accept the changes.",
                  )
                }
                onReject={() => setAt(revisions.findIndex((r) => r.id === current.parent_id))}
              />
              <Publish
                versionLabel={protocol?.next_label ?? docOf(current).version_label}
                inForce={protocol?.protocol.version_label ?? null}
                reason={publishReason}
                onReasonChange={setPublishReason}
                before={["Accept the suggested changes you want, or leave them all."]}
              />
            </>
          ) : current ? (
            <>
              {/* Context beside the sheet: recessed into the desk, not raised. */}
              <div className="rounded-[4px] bg-sheet-2 px-4 py-4">
                <Provenance revision={current} revisions={revisions} people={people} />
                <Publish
                  versionLabel={protocol?.next_label ?? docOf(current).version_label}
                  inForce={protocol?.protocol.version_label ?? null}
                  reason={publishReason}
                  onReasonChange={setPublishReason}
                  onPublish={async (reason) => {
                    const stored = await run(
                      workbench.publishRevision({ ...caller, revisionId: current.id, reason }),
                    );
                    setPublishReason("");
                    await router.invalidate();
                    const written = current.ai_parts?.length ?? 0;
                    onPublished(
                      `Published version ${stored.version.protocol.version_label} from revision ${current.seq}. The ledger records your approval` +
                        (written
                          ? ` and the ${written} ${written === 1 ? "field" : "fields"} a model wrote.`
                          : "."),
                    );
                  }}
                />
              </div>
            </>
          ) : null}
          {working || current ? <FormLinks doc={shown.doc} /> : null}
          {!working && current && current.kind !== "suggestion" ? (
            <Compare key={current.id} revision={current} revisions={revisions} />
          ) : null}
        </aside>
      </div>
    </div>
  );
}

function Start({
  model,
  published,
  error,
  onBlank,
  onPublished,
  onDescribe,
}: {
  model: AssistModel | null;
  published: boolean;
  error: string | null;
  onBlank: () => void;
  onPublished: () => void;
  onDescribe: () => void;
}) {
  const choice =
    "grid w-full gap-1 rounded-[3px] border border-rule-strong bg-sheet px-4 py-3 text-left hover:border-petrol focus-visible:border-petrol";
  return (
    <section className="h-full overflow-y-auto bg-paper">
      <div className="mx-auto max-w-[720px] px-8 pt-12 pb-16">
        <h1 className="text-xl font-semibold">Write the protocol</h1>
        <p className="mt-2 max-w-[62ch] text-md text-ink-2">
          Each time you save, Kittum adds a revision to the history with your name on it. You
          publish the revision you want.
        </p>
        <div className="mt-6 grid gap-3" data-testid="start">
          <button type="button" className={choice} onClick={onBlank}>
            <span className="font-semibold">Fill in the form</span>
            <span className="text-sm text-ink-2">
              Start with empty fields for the question, the criteria, and a PubMed query.
            </span>
          </button>
          {published ? (
            <button type="button" className={choice} onClick={onPublished}>
              <span className="font-semibold">Start from the published version</span>
              <span className="text-sm text-ink-2">
                Change the version every decision reads now.
              </span>
            </button>
          ) : null}
          {model?.configured ? (
            <button type="button" className={choice} onClick={onDescribe}>
              <span className="font-semibold">Ask {model.recipe_id} for a draft</span>
              <span className="text-sm text-ink-2">
                Describe the review in a few sentences. The model drafts every field, and you check
                each one.
              </span>
            </button>
          ) : model ? (
            <p
              className="text-sm text-ink-2"
              title="The server reads the model from KITTUM_ASSIST_MODEL."
            >
              No model is set up for drafts. Whoever runs the server can set one up.
            </p>
          ) : null}
        </div>
        {error ? (
          <p role="alert" className="mt-5 text-sm text-exclude">
            {error}
          </p>
        ) : null}
      </div>
    </section>
  );
}

const hostOf = (url: string) => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

/** What Kittum waits for while a model writes, and for how long so far. */
function Waiting({
  seconds,
  model,
  what,
}: {
  seconds: number;
  model: AssistModel | null;
  what: string;
}) {
  const name = model?.recipe_id ?? "the model";
  return (
    <div
      role="status"
      className="border-l-2 border-petrol bg-petrol-wash/40 py-2 pr-3 pl-3 text-sm"
      data-testid="waiting"
    >
      <p>
        Waiting for {name}
        {model?.endpoint ? ` at ${hostOf(model.endpoint)}` : ""} to write {what}.{" "}
        <span className="font-semibold tabular-nums" data-testid="waited">
          {elapsed(seconds)}
        </span>{" "}
        so far.
      </p>
      <p className="mt-0.5 text-xs text-ink-2">
        {model?.timeout_seconds
          ? `Kittum waits up to ${Math.round(model.timeout_seconds / 60)} minutes for each answer. `
          : ""}
        Kittum checks the answer and sends any problems back to the model, at most twice. You can
        leave this page open and wait.
      </p>
    </div>
  );
}

function DraftPrompt({
  busy,
  failed,
  error,
  model,
  onDraft,
  onCancel,
}: {
  busy: boolean;
  failed: AssistOutcome | null;
  error: string | null;
  model: AssistModel | null;
  onDraft: (description: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState("");
  const seconds = useElapsed(busy);
  const issues = failed?.issues ?? [];
  return (
    <section className="h-full overflow-y-auto bg-paper">
      <div className="mx-auto max-w-[760px] px-8 pt-12 pb-16">
        <h1 className="text-xl font-semibold">Describe the review</h1>
        <p className="mt-2 max-w-[64ch] text-md text-ink-2">
          Write a few sentences about the question, the people studied, and what is compared with
          what. Name the outcomes, study designs, languages, and dates that count. The model drafts
          the protocol with a PubMed query and a ClinicalTrials.gov query. You check and change
          every field before anyone screens with it.
        </p>
        <form
          className="mt-6 grid gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy && text.trim()) onDraft(text);
          }}
        >
          <TextArea
            aria-label="Description of the review"
            value={text}
            rows={9}
            disabled={busy}
            onChange={(e) => setText(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && text.trim() && !busy) {
                e.preventDefault();
                onDraft(text);
              }
            }}
            placeholder="Does nicotine replacement therapy help adults who smoke to stop, compared with placebo or no treatment? …"
            className="!px-4 !py-3 text-md leading-[25px]"
          />
          <div className="flex items-center gap-4">
            <Button
              kind="primary"
              type="submit"
              disabled={busy || !text.trim()}
              keys={["Ctrl", "Enter"]}
            >
              {busy ? "Drafting" : "Draft the protocol"}
            </Button>
            {!busy ? (
              <button
                type="button"
                onClick={onCancel}
                className="ml-auto text-sm text-ink-2 hover:text-ink"
              >
                Back
              </button>
            ) : null}
          </div>
          {busy ? <Waiting seconds={seconds} model={model} what="a draft of the protocol" /> : null}
        </form>
        {error ? (
          <p role="alert" className="mt-5 text-sm text-exclude">
            {error}
          </p>
        ) : null}
        {failed ? (
          <div className="mt-8 border-t border-rule-strong pt-4" data-testid="draft-failed">
            <h2 className="text-md font-semibold text-exclude">
              The model's answer still had {issues.length}{" "}
              {issues.length === 1 ? "problem" : "problems"} after {failed.attempts} tries
            </h2>
            <p className="mt-1 text-sm text-ink-2">
              Kittum saved no revision. The ledger records each try for the AI disclosure.
            </p>
            <Issues issues={issues} />
            {failed.raw_answer ? (
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer text-ink-2">The model's last answer</summary>
                <pre className="mt-2 max-h-[320px] overflow-auto bg-sheet p-3 text-[12px] leading-[18px] whitespace-pre-wrap">
                  {failed.raw_answer}
                </pre>
              </details>
            ) : null}
          </div>
        ) : null}
      </div>
    </section>
  );
}

function Issues({ issues, doc }: { issues: ReadonlyArray<ProtocolIssue>; doc?: Doc }) {
  return (
    <ol className="mt-3 grid gap-2.5">
      {issues.map((issue, i) => (
        <li key={i} className="border-l-2 border-exclude pl-3 text-sm" data-testid="protocol-issue">
          {issue.path ? (
            <span className="block text-xs font-semibold break-words text-ink-2">
              {doc ? whereIn(doc, issue.path) : issue.path}
            </span>
          ) : null}
          {plainIssue(issue.message)}
        </li>
      ))}
    </ol>
  );
}

/** The small solid mark on what a model wrote. Pointing at it or focusing it names the model. */
function AiTag({ label }: { label: string }) {
  return (
    <button
      type="button"
      aria-label={label}
      data-testid="ai-mark"
      className="group/ai relative inline-flex cursor-help rounded-[2px] bg-petrol px-1 text-[10.5px] leading-[15px] font-semibold tracking-[0.02em] text-petrol-ink outline-offset-2 focus-visible:outline-2 focus-visible:outline-petrol"
    >
      AI
      <span
        role="tooltip"
        className="pointer-events-none invisible absolute top-full left-0 z-20 mt-1 w-max max-w-[300px] rounded-[3px] border border-rule-strong bg-sheet px-2 py-1 text-xs font-normal tracking-normal text-ink shadow-[0_6px_16px_rgb(0_0_0/0.14)] group-hover/ai:visible group-focus/ai:visible"
      >
        {label}
      </span>
    </button>
  );
}

/** The AI mark beside a choice a model made, while its value is still the model's. */
const Mark = ({ text }: { text: string | null }) => (text ? <AiTag label={text} /> : null);

/** Who wrote a field, as the AI mark says it: the model, and the person who accepted it. */
function useMarkLabel(
  revisions: ReadonlyArray<ProtocolRevision>,
  people: ReadonlyMap<string, string>,
) {
  return (marks: ReadonlyArray<AiMark>) => {
    const mark = marks[0];
    if (!mark) return null;
    const by = revisions.find((r) => r.id === mark.revision_id);
    const kept = mark.accepted_in ? revisions.find((r) => r.id === mark.accepted_in) : null;
    if (by?.kind === "suggestion" && kept)
      return `Suggested by ${mark.recipe_id} in revision ${by.seq}. Accepted by ${people.get(kept.actor_id) ?? "a person"} in revision ${kept.seq}.`;
    return `Written by ${mark.recipe_id}${by ? ` in revision ${by.seq}` : ""}.`;
  };
}

/** The revision history, opened from the revision bar. The list stays in the page while closed,
 * so the newest revision and its author can be read without opening it. */
function History({
  revisions,
  at,
  people,
  locked,
  onSelect,
}: {
  revisions: ReadonlyArray<ProtocolRevision>;
  at: number;
  people: ReadonlyMap<string, string>;
  locked: boolean;
  onSelect: (index: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const seqOf = (id: string | null | undefined) => revisions.find((r) => r.id === id)?.seq;
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!(event.target instanceof Node) || !root.current?.contains(event.target)) setOpen(false);
    };
    // Escape closes the list and goes no further, so it does not also leave a suggestion.
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
    };
    window.addEventListener("pointerdown", outside);
    window.addEventListener("keydown", escape, { capture: true });
    return () => {
      window.removeEventListener("pointerdown", outside);
      window.removeEventListener("keydown", escape, { capture: true });
    };
  }, [open]);
  return (
    <div className="relative" ref={root}>
      <Button
        kind="secondary"
        size="sm"
        aria-expanded={open}
        aria-controls="revision-list"
        onClick={() => setOpen((o) => !o)}
      >
        History, {revisions.length} {revisions.length === 1 ? "revision" : "revisions"}
      </Button>
      <nav
        id="revision-list"
        aria-label="Revisions"
        hidden={!open}
        className="absolute top-full left-0 z-30 mt-1 w-[340px] rounded-[4px] border border-rule-strong bg-sheet py-1 shadow-[0_10px_28px_rgb(0_0_0/0.16)]"
      >
        <ol className="max-h-[60vh] overflow-y-auto" data-testid="revision-rail">
          {revisions.length === 0 ? (
            <li className="px-3 py-1.5 text-sm text-ink-2">
              No revisions yet. Save to add the first.
            </li>
          ) : null}
          {[...revisions].reverse().map((r) => {
            const index = revisions.indexOf(r);
            const selected = index === at;
            return (
              <li key={r.id}>
                <button
                  type="button"
                  onClick={() => {
                    onSelect(index);
                    setOpen(false);
                  }}
                  disabled={locked && !selected}
                  aria-current={selected ? "true" : undefined}
                  data-testid="revision"
                  className={`grid w-full grid-cols-[2rem_1fr] px-3 py-2 text-left text-sm disabled:opacity-60 ${selected ? "bg-petrol-wash" : "hover:bg-sheet-2"}`}
                >
                  <span
                    className={`tabular-nums ${selected ? "font-semibold text-ink" : "text-ink-2"}`}
                  >
                    {r.seq}
                  </span>
                  <span className="min-w-0">
                    <span className="block font-medium">
                      {KIND[r.kind]}
                      {r.kind === "restore" ? ` ${seqOf(r.parent_id)}` : ""}
                    </span>
                    <span
                      className="flex items-center gap-1 text-xs text-ink-2"
                      data-testid="author"
                    >
                      {r.model ? <AiTag label={`Written by ${r.model.recipe_id}`} /> : null}
                      <span className="truncate">
                        {authorOf(r, people)}, {formatTime(r.created_at)}
                      </span>
                    </span>
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
        <p className="border-t border-rule px-3 pt-1.5 pb-1 text-xs text-ink-2">
          <Key k="," /> and <Key k="." /> step through the history without changing it.
        </p>
      </nav>
    </div>
  );
}

function FormView({
  barSlot,
  at,
  onSelect,
  onDescribe,
  working,
  shown,
  revisions,
  current,
  newest,
  people,
  model,
  issues,
  saving,
  countOf,
  onCount,
  onEdit,
  onSave,
  onDiscard,
  onStep,
  onRestore,
  onNewest,
  onImproved,
  onError,
}: {
  barSlot: HTMLElement | null;
  at: number;
  onSelect: (index: number) => void;
  onDescribe: (() => void) | null;
  working: Working | null;
  shown: Working;
  revisions: ReadonlyArray<ProtocolRevision>;
  current: ProtocolRevision | null;
  newest: boolean;
  people: ReadonlyMap<string, string>;
  model: AssistModel | null;
  issues: ReadonlyArray<ProtocolIssue>;
  saving: boolean;
  countOf: (dialect: QueryDialect, strategy: string) => Counted | undefined;
  onCount: (dialect: QueryDialect, strategy: string) => void;
  onEdit: (doc: Doc) => void;
  onSave: () => void;
  onDiscard: () => void;
  onStep: (by: number) => void;
  onRestore: () => void;
  onNewest: () => void;
  onImproved: (outcome: AssistOutcome) => Promise<void>;
  onError: (message: string | null) => void;
}) {
  const { workbench } = useRouteContext({ from: "/p/$projectId" });
  const { project, me } = useProject();
  const [improving, setImproving] = useState<string | null>(null);
  const [staleTranslations, setStaleTranslations] = useState<
    Readonly<Record<string, ReadonlyArray<string>>>
  >({});
  const [rawCategories, setRawCategories] = useState<Readonly<Record<string, string>>>({});
  const parseCategories = (raw: string) =>
    raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  const seconds = useElapsed(improving !== null);
  const d = shown.doc;
  const base = shown.base;
  const lang = d.default_language || "en";
  const t = (text: Localized | undefined) =>
    text ? (text[lang] ?? Object.values(text)[0] ?? "") : "";
  const label = useMarkLabel(revisions, people);
  const latest = revisions.at(-1);
  const viewing = !working && current !== null;
  const suggestion = current?.kind === "suggestion" && !working;
  const canAsk = Boolean(model?.configured) && !working && !suggestion;

  /** The model's marks on a field, while it still says what the model wrote. */
  const marks = (part: string) =>
    base && JSON.stringify(valueAt(d, part)) === JSON.stringify(valueAt(docOf(base), part))
      ? marksOn(base.ai_parts ?? [], part)
      : [];

  const change = (fn: (doc: Mutable<Doc> & Record<string, unknown>) => void) => {
    if (suggestion) return;
    const next = structuredClone(d) as Mutable<Doc> & Record<string, unknown>;
    fn(next);
    onEdit(next);
  };
  const localized = (value: Localized, text: string): Localized => ({ ...value, [lang]: text });
  const topicAt = (doc: Mutable<Doc>, ti: number) => doc.search_topics[ti] as Mutable<Topic>;
  const allCriteria = d.search_topics.flatMap((x) => x.criteria.map((c) => c.id));
  const scopeIds = [...d.questions.map((q) => q.id), ...d.search_topics.map((x) => x.id)];

  const improve = async (part: string) => {
    if (!current) return;
    setImproving(part);
    onError(null);
    try {
      const outcome = await run(
        workbench.improvePart({
          projectId: project.id,
          as: me.actor_id,
          revisionId: current.id,
          part,
        }),
      );
      await onImproved(outcome);
    } catch (e) {
      onError(failure(e, "The model did not answer."));
    } finally {
      setImproving(null);
    }
  };

  const ask = (part: string, name: string) =>
    canAsk ? (
      <button
        type="button"
        disabled={improving !== null}
        onClick={() => void improve(part)}
        aria-label={`Ask the model to improve the ${name}`}
        className="shrink-0 rounded-[3px] border border-rule-strong bg-sheet px-2 py-0.5 text-xs text-ink-2 hover:border-petrol hover:text-petrol disabled:cursor-not-allowed disabled:opacity-50"
      >
        {improving === part ? "Asking the model" : "Suggest changes"}
      </button>
    ) : null;

  const field = (props: {
    id: string;
    label: string;
    part: string;
    at: string;
    value: string;
    onChange: (text: string) => void;
    onBlur?: () => void;
    multiline?: boolean;
    mono?: boolean;
    placeholder?: string;
    big?: boolean;
    rows?: number;
    after?: ReactNode;
  }) => (
    <FormField
      key={props.id}
      {...props}
      mark={label(marks(props.part))}
      model={marks(props.part)[0]?.recipe_id ?? null}
      issues={issuesAt(issues, props.at)}
      readOnly={suggestion}
    />
  );

  return (
    // The sheet on the desk: the one raised surface of the screen. Its parts are flat groups.
    <section className="rounded-[6px] bg-raised shadow-raised" aria-label="Protocol form">
      {barSlot
        ? createPortal(
            <>
              <span className="h-5 w-px flex-none bg-rule-strong" aria-hidden="true" />
              {revisions.length ? (
                <History
                  revisions={revisions}
                  at={at}
                  people={people}
                  locked={working !== null}
                  onSelect={onSelect}
                />
              ) : null}
              {working ? (
                <>
                  <span className="font-semibold" data-testid="unsaved">
                    {base
                      ? `Your changes to revision ${base.seq}, not saved as a revision`
                      : "A new protocol, not saved as a revision"}
                  </span>
                  <span className="ml-auto flex items-center gap-2">
                    <Button
                      kind="primary"
                      onClick={onSave}
                      disabled={saving}
                      keys={["Ctrl", "Enter"]}
                    >
                      {saving ? "Saving" : `Save as revision ${revisions.length + 1}`}
                    </Button>
                    <Button kind="quiet" onClick={onDiscard}>
                      Discard
                    </Button>
                  </span>
                </>
              ) : current ? (
                <>
                  <span className="font-semibold">
                    Draft revision {current.seq} of {revisions.length}
                  </span>
                  {/* Who wrote it and how is in the panel beside the form, said once. */}
                  <span className="ml-auto flex items-center gap-1">
                    {/* The keys are , and . (the History list says so); the buttons name them on hover. */}
                    <Button
                      kind="quiet"
                      size="sm"
                      aria-label="Previous revision"
                      title="Previous revision (,)"
                      disabled={at === 0}
                      onClick={() => onStep(-1)}
                    >
                      ‹ Previous
                    </Button>
                    <Button
                      kind="quiet"
                      size="sm"
                      aria-label="Next revision"
                      title="Next revision (.)"
                      disabled={newest}
                      onClick={() => onStep(1)}
                    >
                      Next ›
                    </Button>
                  </span>
                </>
              ) : null}
              {onDescribe && !working ? (
                <Button kind="quiet" size="sm" onClick={onDescribe}>
                  Ask the model for a new draft
                </Button>
              ) : null}
            </>,
            barSlot,
          )
        : null}
      <header className="overflow-hidden rounded-t-[6px]">
        {viewing && !newest && latest ? (
          <div
            className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-unclear/40 bg-unclear-wash px-8 py-2.5 text-sm"
            data-testid="older-revision"
          >
            <p className="max-w-[60ch]">
              You are looking at revision {current.seq}. Looking does not change anything. Revision{" "}
              {latest.seq} stays the newest, and the history keeps every revision.
            </p>
            <span className="ml-auto flex items-center gap-3">
              <Button onClick={onRestore} keys={["r"]}>
                Restore this revision
              </Button>
              <Button kind="quiet" onClick={onNewest}>
                Go to revision {latest.seq}
              </Button>
            </span>
            <p className="w-full text-xs text-ink-2">
              Restoring saves a copy of revision {current.seq} as revision {latest.seq + 1}, under
              your name. To change revision {current.seq} instead, edit any field and save.
            </p>
          </div>
        ) : null}
        {improving ? (
          <div className="px-8 pb-2.5">
            <Waiting
              seconds={seconds}
              model={model}
              what={`suggestions for the ${partName(d, improving)}`}
            />
          </div>
        ) : null}
      </header>

      <article className="max-w-[944px] px-8 pt-6 pb-16" data-testid="revision-view">
        {field({
          id: "title",
          label: "Title",
          part: "title",
          at: "title",
          value: t(d.title),
          big: true,
          placeholder: "The title of the review",
          onChange: (v) => change((x) => (x.title = localized(x.title, v))),
        })}
        <div className="mt-3 max-w-[260px]">
          {field({
            id: "version-label",
            label: "Version label",
            part: "version_label",
            at: "version_label",
            value: d.version_label,
            placeholder: "1.2",
            onChange: (v) => change((x) => (x.version_label = v)),
          })}
        </div>

        {/* The criteria first, as the published protocol shows them. */}
        {d.search_topics.map((topic, ti) => {
          const tat = `search_topics[${ti}]`;
          const editTopic = (fn: (x: Mutable<Topic>) => void) => change((x) => fn(topicAt(x, ti)));
          return (
            <section key={`criteria-${topic.id}`}>
              <SectionHead
                id={`form-criteria-${topic.id}`}
                title={
                  d.search_topics.length > 1
                    ? `Eligibility criteria: ${t(topic.label)}`
                    : "Eligibility criteria"
                }
              />
              <ul className="mt-2 grid gap-4">
                {topic.criteria.map((c, ci) => {
                  const part = `search_topics[${topic.id}].criteria[${c.id}]`;
                  const cat = `${tat}.criteria[${ci}]`;
                  const editCriterion = (fn: (x: Mutable<Criterion>) => void) =>
                    editTopic((x) => {
                      x.criteria = x.criteria.map((y, i) => {
                        if (i !== ci) return y;
                        const next = { ...y } as Mutable<Criterion>;
                        fn(next);
                        return next;
                      });
                    });
                  return (
                    <li
                      key={c.id}
                      className="grid gap-1.5"
                      data-testid="criterion"
                      data-criterion={c.id}
                    >
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                        <span className="text-sm font-semibold text-ink" title={c.id}>
                          Criterion {ci + 1}
                        </span>
                        <Select
                          aria-label={`Kind of criterion ${c.id}`}
                          value={c.polarity}
                          disabled={suggestion}
                          onChange={(e) => {
                            const v = e.currentTarget.value;
                            editCriterion((x) => (x.polarity = v));
                          }}
                          className="!w-auto !py-0.5 !text-xs"
                        >
                          <option value="include">Inclusion</option>
                          <option value="exclude">Exclusion</option>
                        </Select>
                        <Mark text={label(marks(`${part}.polarity`))} />
                        <Select
                          aria-label={`Part of the question for criterion ${c.id}`}
                          value={c.slot ?? ""}
                          disabled={suggestion}
                          onChange={(e) => {
                            const v = e.currentTarget.value;
                            editCriterion((x) => (x.slot = v));
                          }}
                          className="!w-auto !py-0.5 !text-xs"
                        >
                          {c.slot ? null : <option value="">Choose a part</option>}
                          {Object.entries(SLOTS).map(([value, text]) => (
                            <option key={value} value={value}>
                              {text}
                            </option>
                          ))}
                        </Select>
                        <Mark text={label(marks(`${part}.slot`))} />
                        <span className="text-ink-2">Decided at</span>
                        {STAGES.map(([stage, text]) => (
                          <label key={stage} className="inline-flex items-center gap-1">
                            <input
                              type="checkbox"
                              disabled={suggestion}
                              checked={c.decidable_at.includes(stage)}
                              onChange={(e) => {
                                const on = e.currentTarget.checked;
                                editCriterion(
                                  (x) =>
                                    (x.decidable_at = STAGES.map(([s]) => s).filter((s) =>
                                      s === stage ? on : x.decidable_at.includes(s),
                                    )),
                                );
                              }}
                              className="accent-[var(--petrol)]"
                            />
                            {text}
                          </label>
                        ))}
                        <Mark text={label(marks(`${part}.decidable_at`))} />
                        <span className="ml-auto flex items-center gap-2">
                          {ask(part, `criterion ${c.id}`)}
                          {suggestion || topic.criteria.length < 2 ? null : (
                            <RemoveButton
                              label={`Remove criterion ${c.id}`}
                              onClick={() =>
                                editTopic(
                                  (x) => (x.criteria = x.criteria.filter((_, i) => i !== ci)),
                                )
                              }
                            />
                          )}
                        </span>
                      </div>
                      <FieldIssues
                        issues={issuesAt(issues, `${cat}.decidable_at`).concat(
                          issuesAt(issues, `${cat}.applies_to`),
                        )}
                      />
                      {field({
                        id: `${c.id}-text`,
                        label: "Text of the criterion",
                        part: `${part}.text`,
                        at: `${cat}.text`,
                        value: t(c.text),
                        multiline: true,
                        placeholder:
                          c.polarity === "include"
                            ? "What a record must show to stay in, in one sentence"
                            : "What makes a record go out, in one sentence",
                        onChange: (v) => {
                          const otherLangs = Object.keys(c.text).filter((k) => k !== lang);
                          if (otherLangs.length > 0 && v !== (c.text[lang] ?? "")) {
                            const key = `${topic.id}:${c.id}`;
                            setStaleTranslations((prev) => ({
                              ...prev,
                              [key]: [...new Set([...(prev[key] ?? []), ...otherLangs])],
                            }));
                          }
                          editCriterion((x) => (x.text = localized(x.text, v)));
                        },
                      })}
                      {(() => {
                        const key = `${topic.id}:${c.id}`;
                        const otherLangs = Object.keys(c.text).filter((k) => k !== lang);
                        const baseText = base
                          ? (valueAt(docOf(base), `${part}.text`) as Localized | undefined)
                          : undefined;
                        const drifted =
                          baseText && (baseText[lang] ?? "") !== (c.text[lang] ?? "")
                            ? otherLangs.filter(
                                (k) => baseText[k] !== undefined && baseText[k] === c.text[k],
                              )
                            : [];
                        const stale = [
                          ...new Set([...(staleTranslations[key] ?? []), ...drifted]),
                        ].filter((k) => k !== lang && k in c.text);
                        if (stale.length === 0) return null;
                        return (
                          <div
                            data-testid="stale-translation-warning"
                            className="grid gap-2 rounded-[4px] border border-unclear bg-sheet-2 px-3 py-2 text-xs"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-medium text-ink">
                                Default wording changed: translations ({stale.join(", ")}) may be
                                out of date.
                              </span>
                              {suggestion ? null : (
                                <button
                                  type="button"
                                  onClick={() => {
                                    editCriterion((x) => {
                                      const next: Record<string, string> = { ...x.text };
                                      for (const k of stale) delete next[k];
                                      x.text = next;
                                    });
                                    setStaleTranslations((prev) => {
                                      const next = { ...prev };
                                      delete next[key];
                                      return next;
                                    });
                                  }}
                                  className="ml-auto text-petrol underline hover:text-ink"
                                >
                                  Clear stale translations
                                </button>
                              )}
                            </div>
                            {stale.map((trLang) => (
                              <div key={trLang} className="grid gap-1">
                                <label
                                  htmlFor={`${c.id}-text-${trLang}`}
                                  className="text-xs text-ink-2"
                                >
                                  Translation ({trLang})
                                </label>
                                <TextArea
                                  id={`${c.id}-text-${trLang}`}
                                  rows={2}
                                  disabled={suggestion}
                                  value={c.text[trLang] ?? ""}
                                  onChange={(e) => {
                                    const nextVal = e.currentTarget.value;
                                    editCriterion((x) => {
                                      x.text = { ...x.text, [trLang]: nextVal };
                                    });
                                    setStaleTranslations((prev) => ({
                                      ...prev,
                                      [key]: (prev[key] ?? []).filter((k) => k !== trLang),
                                    }));
                                  }}
                                />
                              </div>
                            ))}
                          </div>
                        );
                      })()}
                      {field({
                        id: `${c.id}-short`,
                        label: "Short label on the screening strip",
                        part: `${part}.short_label`,
                        at: `${cat}.short_label`,
                        value: c.short_label ?? "",
                        placeholder: "A word or two, such as Adults or RCT",
                        onChange: (v) =>
                          editCriterion((x) => {
                            if (v.trim()) x.short_label = v;
                            else delete x.short_label;
                          }),
                      })}
                      {field({
                        id: `${c.id}-exclusion-reason`,
                        label: "Exclusion reason in the flow diagram",
                        part: `${part}.exclusion_reason`,
                        at: `${cat}.exclusion_reason`,
                        value: c.exclusion_reason ?? "",
                        placeholder: "e.g. Not a randomised controlled trial",
                        onChange: (v) =>
                          editCriterion((x) => {
                            // Left out while empty; compiling the draft fills in null.
                            if (v.trim()) x.exclusion_reason = v;
                            else delete x.exclusion_reason;
                          }),
                      })}
                    </li>
                  );
                })}
              </ul>
              <FieldIssues issues={issues.filter((i) => i.path === `${tat}.criteria`)} />
              {suggestion ? null : (
                <AddButton
                  onClick={() =>
                    editTopic((x) => {
                      x.criteria = [
                        ...x.criteria,
                        {
                          id: freshId("C", allCriteria),
                          slot: "other",
                          polarity: "include",
                          text: { [lang]: "" },
                          decidable_at: ["title_abstract", "full_text"],
                          applies_to: [topic.id],
                        },
                      ];
                    })
                  }
                >
                  Add a criterion
                </AddButton>
              )}
            </section>
          );
        })}

        <SectionHead id="form-questions" title="Questions" />
        <ol className="grid gap-6">
          {d.questions.map((q, qi) => {
            const part = `questions[${q.id}]`;
            const at = `questions[${qi}]`;
            return (
              <li key={q.id} className="grid gap-2" data-testid="question">
                <div className="flex items-baseline gap-3">
                  <span className="text-xs text-ink-3">Question {qi + 1}</span>
                  <span className="ml-auto flex items-center gap-2">
                    {ask(part, `question ${q.id}`)}
                    {d.questions.length > 1 && !suggestion ? (
                      <RemoveButton
                        label={`Remove question ${qi + 1}`}
                        onClick={() =>
                          change((x) => {
                            x.questions = x.questions.filter((y) => y.id !== q.id);
                            x.search_topics = x.search_topics.map((tp) => ({
                              ...tp,
                              scopes: tp.scopes.filter(
                                (s) => (typeof s === "string" ? s : s.id) !== q.id,
                              ),
                              criteria: tp.criteria.map((c) => {
                                const left = c.applies_to.filter((a) => a !== q.id);
                                return { ...c, applies_to: left.length ? left : [tp.id] };
                              }),
                            }));
                          })
                        }
                      />
                    ) : null}
                  </span>
                </div>
                {field({
                  id: `${q.id}-label`,
                  label: "Question",
                  part: `${part}.label`,
                  at: `${at}.label`,
                  value: t(q.label),
                  placeholder: "The question as the review asks it",
                  onChange: (v) =>
                    change((x) => {
                      const y = x.questions[qi] as Mutable<Question>;
                      y.label = localized(y.label, v);
                    }),
                })}
                {field({
                  id: `${q.id}-short`,
                  label: "Short label",
                  part: `${part}.short_label`,
                  at: `${at}.short_label`,
                  value: q.short_label ?? "",
                  placeholder:
                    "A few words that name it on every screen, such as Phone support vs usual care",
                  onChange: (v) =>
                    change((x) => {
                      const y = x.questions[qi] as Mutable<Question>;
                      // Left out while empty, so the protocol's hash stays as it was.
                      if (v.trim()) y.short_label = v;
                      else delete y.short_label;
                    }),
                })}
                {(["population", "intervention"] as const).map((k) =>
                  field({
                    id: `${q.id}-${k}`,
                    label: SLOTS[k]!,
                    part: `${part}.${k}`,
                    at: `${at}.${k}`,
                    value: t(q[k]),
                    multiline: true,
                    onChange: (v) =>
                      change((x) => {
                        const y = x.questions[qi] as Mutable<Question>;
                        y[k] = localized(y[k], v);
                      }),
                  }),
                )}
                {q.comparators.map((c, ci) =>
                  field({
                    id: `${q.id}-${c.id}`,
                    label: `Comparator ${ci + 1}`,
                    part: `${part}.comparators[${c.id}]`,
                    at: `${at}.comparators[${ci}]`,
                    value: t(c.text),
                    onChange: (v) =>
                      change((x) => {
                        const y = x.questions[qi] as Mutable<Question>;
                        y.comparators = y.comparators.map((z) =>
                          z.id === c.id ? { ...z, text: localized(z.text, v) } : z,
                        );
                      }),
                    after: suggestion ? null : (
                      <RemoveButton
                        label={`Remove comparator ${ci + 1}`}
                        onClick={() =>
                          change((x) => {
                            const y = x.questions[qi] as Mutable<Question>;
                            y.comparators = y.comparators.filter((z) => z.id !== c.id);
                          })
                        }
                      />
                    ),
                  }),
                )}
                {suggestion ? null : (
                  <AddButton
                    onClick={() =>
                      change((x) => {
                        const y = x.questions[qi] as Mutable<Question>;
                        const id = freshId(
                          "c",
                          y.comparators.map((z) => z.id),
                        );
                        y.comparators = [...y.comparators, { id, text: { [lang]: "" } }];
                      })
                    }
                  >
                    Add a comparator
                  </AddButton>
                )}
              </li>
            );
          })}
        </ol>
        {suggestion ? null : (
          <AddButton
            onClick={() =>
              change((x) => {
                const id = freshId("q", scopeIds);
                x.questions = [
                  ...x.questions,
                  {
                    id,
                    label: { [lang]: "" },
                    population: { [lang]: "" },
                    intervention: { [lang]: "" },
                    comparators: [],
                  },
                ];
                const first = x.search_topics[0] as Mutable<Topic> | undefined;
                if (first) first.scopes = [...first.scopes, id];
              })
            }
          >
            Add a question
          </AddButton>
        )}

        <SectionHead id="form-outcomes" title="Outcomes" />
        <ul className="grid gap-4">
          {d.outcomes.map((o, oi) => {
            const editOutcome = (fn: (x: Mutable<Outcome>) => void) =>
              change((x) => {
                x.outcomes = x.outcomes.map((y) => {
                  if (y.id !== o.id) return y;
                  const next = { ...y } as Mutable<Outcome>;
                  fn(next);
                  return next;
                });
              });
            return (
              <li key={o.id} data-testid="outcome" className="grid gap-2">
                {field({
                  id: `outcome-${o.id}`,
                  label: outcomeLabel(d.outcomes, oi),
                  part: `outcomes[${o.id}].name`,
                  at: `outcomes[${oi}]`,
                  value: t(o.name),
                  onChange: (v) => editOutcome((x) => (x.name = localized(x.name, v))),
                  after: (
                    <span className="flex items-center gap-2">
                      <Select
                        aria-label={`Category of outcome ${oi + 1}`}
                        value={o.category}
                        disabled={suggestion}
                        onChange={(e) => {
                          const v = e.currentTarget.value;
                          editOutcome((x) => (x.category = v));
                        }}
                        className="!w-auto !py-0.5 !text-xs"
                      >
                        <option value="primary">Primary</option>
                        <option value="secondary">Secondary</option>
                      </Select>
                      {suggestion || d.outcomes.length < 2 ? null : (
                        <RemoveButton
                          label={`Remove outcome ${oi + 1}`}
                          onClick={() =>
                            change((x) => {
                              x.outcomes = x.outcomes.filter((y) => y.id !== o.id);
                              x.questions = x.questions.map((y) =>
                                y.outcomes
                                  ? { ...y, outcomes: y.outcomes.filter((z) => z !== o.id) }
                                  : y,
                              );
                            })
                          }
                        />
                      )}
                    </span>
                  ),
                })}
                {field({
                  id: `outcome-${o.id}-definition`,
                  label: "Definition",
                  part: `outcomes[${o.id}].definition`,
                  at: `outcomes[${oi}].definition`,
                  value: t(o.definition ?? undefined),
                  multiline: true,
                  rows: 2,
                  placeholder: "How the outcome is measured and at what time point (optional)",
                  onChange: (v) =>
                    editOutcome((x) => {
                      if (v.trim()) x.definition = localized(x.definition ?? {}, v);
                      else delete x.definition;
                    }),
                })}
                {field({
                  id: `outcome-${o.id}-rationale`,
                  label: "Rationale",
                  part: `outcomes[${o.id}].rationale`,
                  at: `outcomes[${oi}].rationale`,
                  value: t(o.rationale ?? undefined),
                  placeholder: "Why this outcome is included (optional)",
                  onChange: (v) =>
                    editOutcome((x) => {
                      if (v.trim()) x.rationale = localized(x.rationale ?? {}, v);
                      else delete x.rationale;
                    }),
                })}
              </li>
            );
          })}
        </ul>
        {suggestion ? null : (
          <AddButton
            onClick={() =>
              change((x) => {
                const id = freshId(
                  "o",
                  x.outcomes.map((y) => y.id),
                );
                x.outcomes = [...x.outcomes, { id, category: "secondary", name: { [lang]: "" } }];
              })
            }
          >
            Add an outcome
          </AddButton>
        )}

        <SectionHead id="form-effect-modifiers" title="Effect modifiers" />
        {(d.effect_modifiers ?? []).length > 0 ? (
          <ul className="grid gap-3" data-testid="effect-modifiers">
            {(d.effect_modifiers ?? []).map((mod, mi) => {
              const editModifier = (fn: (x: Mutable<EffectModifier>) => void) =>
                change((x) => {
                  x.effect_modifiers = (x.effect_modifiers ?? []).map((y, i) => {
                    if (i !== mi) return y;
                    const next = { ...y } as Mutable<EffectModifier>;
                    fn(next);
                    return next;
                  });
                });
              return (
                <li key={mod.id} data-testid="effect-modifier" className="grid gap-2">
                  {field({
                    id: `modifier-${mod.id}-label`,
                    label: `Effect modifier ${mi + 1}`,
                    part: `effect_modifiers[${mod.id}].label`,
                    at: `effect_modifiers[${mi}].label`,
                    value: t(mod.label),
                    placeholder: "e.g. Age group or baseline severity",
                    onChange: (v) => editModifier((x) => (x.label = localized(x.label, v))),
                    after: suggestion ? null : (
                      <RemoveButton
                        label={`Remove effect modifier ${mi + 1}`}
                        onClick={() =>
                          change((x) => {
                            x.effect_modifiers = (x.effect_modifiers ?? []).filter(
                              (_, i) => i !== mi,
                            );
                          })
                        }
                      />
                    ),
                  })}
                  {field({
                    id: `modifier-${mod.id}-categories`,
                    label: "Subgroup categories (comma-separated)",
                    part: `effect_modifiers[${mod.id}].categories`,
                    at: `effect_modifiers[${mi}].categories`,
                    value:
                      rawCategories[mod.id] !== undefined &&
                      JSON.stringify(parseCategories(rawCategories[mod.id]!)) ===
                        JSON.stringify(mod.categories)
                        ? rawCategories[mod.id]!
                        : mod.categories.join(", "),
                    placeholder: "e.g. <65 years, >=65 years",
                    onChange: (v) => {
                      setRawCategories((prev) => ({ ...prev, [mod.id]: v }));
                      editModifier((x) => {
                        x.categories = parseCategories(v);
                      });
                    },
                    onBlur: () =>
                      setRawCategories((prev) => {
                        if (!(mod.id in prev)) return prev;
                        const next = { ...prev };
                        delete next[mod.id];
                        return next;
                      }),
                  })}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="text-sm text-ink-2">
            No effect modifiers defined. Add subgroups or covariates planned for analysis.
          </p>
        )}
        {suggestion ? null : (
          <AddButton
            onClick={() =>
              change((x) => {
                const list = x.effect_modifiers ?? [];
                const id = freshId(
                  "em",
                  list.map((m) => m.id),
                );
                x.effect_modifiers = [...list, { id, label: { [lang]: "" }, categories: [] }];
              })
            }
          >
            Add an effect modifier
          </AddButton>
        )}

        {d.search_topics.map((topic, ti) => {
          const tat = `search_topics[${ti}]`;
          const editTopic = (fn: (x: Mutable<Topic>) => void) => change((x) => fn(topicAt(x, ti)));
          const topicScopeIds = topic.scopes.map((s) => (typeof s === "string" ? s : s.id));
          return (
            <section key={topic.id} data-testid="topic">
              <div className="mt-10 mb-3 flex items-baseline gap-3">
                <h2 className="text-lg font-semibold">
                  Search topic: {t(topic.label) || topic.id}
                </h2>
                {suggestion || d.search_topics.length < 2 ? null : (
                  <span className="ml-auto">
                    <RemoveButton
                      label={`Remove search topic ${t(topic.label) || topic.id}`}
                      onClick={() =>
                        change((x) => {
                          x.search_topics = x.search_topics.filter((_, i) => i !== ti);
                        })
                      }
                    />
                  </span>
                )}
              </div>
              {field({
                id: `${topic.id}-label`,
                label: "Name of the search topic",
                part: `search_topics[${topic.id}].label`,
                at: `${tat}.label`,
                value: t(topic.label),
                onChange: (v) => editTopic((x) => (x.label = localized(x.label, v))),
              })}
              {d.questions.length > 0 ? (
                <fieldset className="mt-3 grid gap-1 text-sm">
                  <legend className="text-xs font-medium text-ink-2">
                    Questions covered by this search topic
                  </legend>
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    {d.questions.map((q, qi) => (
                      <label key={q.id} className="inline-flex items-center gap-1.5">
                        <input
                          type="checkbox"
                          disabled={suggestion}
                          checked={topicScopeIds.includes(q.id)}
                          onChange={(e) => {
                            const on = e.currentTarget.checked;
                            editTopic((x) => {
                              const currentIds = x.scopes.map((s) =>
                                typeof s === "string" ? s : s.id,
                              );
                              x.scopes = on
                                ? [...new Set([...currentIds, q.id])]
                                : currentIds.filter((id) => id !== q.id);
                            });
                          }}
                          className="accent-[var(--petrol)]"
                        />
                        <span>{q.short_label || t(q.label) || `Question ${qi + 1}`}</span>
                      </label>
                    ))}
                  </div>
                  <FieldIssues issues={issuesAt(issues, `${tat}.scopes`)} />
                </fieldset>
              ) : null}
              <div id={`form-mode-${topic.id}`} className="mt-5 grid gap-2.5" data-testid="mode">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                  <span className="flex items-center gap-1.5">
                    <span id={`mode-${topic.id}`} className="text-md font-semibold">
                      Screening mode
                    </span>
                    <Mark text={label(marks(`search_topics[${topic.id}].mode`))} />
                  </span>
                  {suggestion ? null : (
                    <div
                      className="ml-auto flex items-center gap-2 text-sm"
                      role="group"
                      aria-label="Preset"
                    >
                      <span className="text-ink-2">Preset</span>
                      <span className="inline-flex rounded-[4px] border border-rule-strong bg-sheet-2 p-0.5">
                        {(Object.keys(PRESETS) as Preset[]).map((preset) => {
                          const on = presetOf(topic) === preset;
                          return (
                            <button
                              key={preset}
                              type="button"
                              aria-pressed={on}
                              title={PRESETS[preset].description}
                              onClick={() =>
                                change((x) => {
                                  x.search_topics = x.search_topics.map((y, i) =>
                                    i === ti ? withPreset(y, preset) : y,
                                  );
                                })
                              }
                              className={`inline-flex items-center gap-1.5 rounded-[3px] px-2.5 py-1 ${on ? "bg-petrol font-semibold text-petrol-ink" : "text-ink-2 hover:bg-sheet hover:text-ink"}`}
                            >
                              {on ? (
                                <svg width="11" height="9" viewBox="0 0 12 10" aria-hidden="true">
                                  <path
                                    d="M1 5.2l3.4 3.3L11 1.5"
                                    fill="none"
                                    stroke="currentColor"
                                    strokeWidth="1.8"
                                  />
                                </svg>
                              ) : null}
                              {PRESETS[preset].label}
                            </button>
                          );
                        })}
                        {presetOf(topic) === null ? (
                          <span
                            className="inline-flex items-center rounded-[3px] bg-sheet px-2.5 py-1 font-semibold text-ink shadow-[inset_0_0_0_1px_var(--rule-strong)]"
                            data-testid="preset-custom"
                            title="The mode or the audit plan differs from both presets."
                          >
                            Custom
                          </span>
                        ) : null}
                      </span>
                    </div>
                  )}
                </div>
                {suggestion ? null : (
                  <p className="max-w-[80ch] text-sm text-ink-2" data-testid="preset-sets">
                    {(() => {
                      const preset = presetOf(topic);
                      return preset
                        ? `The preset ${PRESETS[preset].label} chose the mode below and its audit plan: ${PRESETS[preset].sets}.`
                        : "Custom: the mode below or its audit plan matches neither preset. A preset chooses a mode and its audit plan in one step.";
                    })()}
                  </p>
                )}
                <ModeChoice
                  topic={topic}
                  labelledBy={`mode-${topic.id}`}
                  disabled={suggestion}
                  onMode={(mode) => editTopic((x) => (x.mode = mode))}
                />
                <FieldIssues
                  issues={issuesAt(issues, `${tat}.mode`).concat(
                    issuesAt(issues, `${tat}.validation_pack`),
                    issuesAt(issues, `${tat}.stopping`),
                    issuesAt(issues, `${tat}.audit.sentinel_percent`),
                    issuesAt(issues, `${tat}.audit.random_audit_percent`),
                  )}
                />
                {topic.mode && topic.mode !== "M1"
                  ? field({
                      id: `${topic.id}-mode-rationale`,
                      label: "Why this mode",
                      multiline: true,
                      rows: 3,
                      part: `search_topics[${topic.id}].mode_rationale`,
                      at: `${tat}.mode_rationale`,
                      value: t(topic.mode_rationale ?? undefined),
                      ...(topic.mode === "S"
                        ? {
                            placeholder: "A confounder search for our own model, not a submission",
                          }
                        : {}),
                      onChange: (v) =>
                        editTopic(
                          (x) =>
                            (x.mode_rationale = v.trim()
                              ? localized(x.mode_rationale ?? {}, v)
                              : null),
                        ),
                    })
                  : null}
              </div>

              <Instructions
                topic={topic}
                disabled={suggestion}
                source={() => forSaving(d)}
                onChange={({ strictness, guidance, system_prompt, user_template }) =>
                  editTopic((x) => {
                    const text = guidance.trim() ? guidance : null;
                    // The form leaves the defaults out; compiling the draft fills them in.
                    if (strictness === "conservative" && !text && !system_prompt && !user_template)
                      delete x.judge;
                    else
                      x.judge = {
                        strictness,
                        ...(text ? { guidance } : {}),
                        ...(system_prompt ? { system_prompt } : {}),
                        ...(user_template ? { user_template } : {}),
                      };
                  })
                }
              />

              <h3 id={`form-sources-${topic.id}`} className="mt-6 text-md font-semibold">
                Sources and their queries
              </h3>
              <ul className="mt-2 grid gap-5">
                {topic.source_plan.sources.map((s, si) => {
                  const dialect = dialectOf(s);
                  const part = strategyPath(topic, s);
                  const sat = `${tat}.source_plan.sources[${si}]`;
                  const query = s.strategy ?? "";
                  const counted = dialect && query.trim() ? countOf(dialect, query) : undefined;
                  const notes = [
                    ...(!working && current
                      ? (current.warnings ?? [])
                          .filter((w) => w.path === `${sat}.strategy`)
                          .map((w) => w.message)
                      : []),
                    ...(counted?.state === "done" ? (counted.count.warnings ?? []) : []),
                  ];
                  const editSource = (fn: (x: Mutable<Source>) => void) =>
                    editTopic((x) => {
                      x.source_plan = {
                        ...x.source_plan,
                        sources: x.source_plan.sources.map((y, i) => {
                          if (i !== si) return y;
                          const next = { ...y } as Mutable<Source>;
                          fn(next);
                          return next;
                        }),
                      };
                    });
                  return (
                    <li key={s.id} data-testid="source" data-source={s.id} className="grid gap-2">
                      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-start gap-3">
                        {field({
                          id: `${s.id}-name`,
                          label: "Source",
                          part: `search_topics[${topic.id}].source_plan.sources[${s.id}].name`,
                          at: `${sat}.name`,
                          value: s.name,
                          onChange: (v) => editSource((x) => (x.name = v)),
                        })}
                        {field({
                          id: `${s.id}-platform`,
                          label: "Platform",
                          part: `search_topics[${topic.id}].source_plan.sources[${s.id}].platform`,
                          at: `${sat}.platform`,
                          value: s.platform ?? "",
                          placeholder: "PubMed, Ovid, the registry's site",
                          onChange: (v) => editSource((x) => (x.platform = v || null)),
                        })}
                        {suggestion || topic.source_plan.sources.length < 2 ? (
                          <span />
                        ) : (
                          <span className="pt-5">
                            <RemoveButton
                              label={`Remove the source ${s.name || si + 1}`}
                              onClick={() =>
                                editTopic((x) => {
                                  x.source_plan = {
                                    ...x.source_plan,
                                    sources: x.source_plan.sources.filter((_, i) => i !== si),
                                  };
                                })
                              }
                            />
                          </span>
                        )}
                      </div>
                      {field({
                        id: `${s.id}-query`,
                        label: dialect ? `Query in ${SOURCE_NAME[dialect]}'s syntax` : "Query",
                        part,
                        at: `${sat}.strategy`,
                        value: query,
                        multiline: true,
                        mono: true,
                        placeholder: dialect
                          ? dialect === "pubmed"
                            ? 'For example "nicotine replacement"[tiab] AND "smoking cessation"[tiab]'
                            : 'For example "nicotine replacement" AND "smoking cessation"'
                          : "Leave it empty if you search this source on its own site.",
                        onChange: (v) => editSource((x) => (x.strategy = v)),
                        after: (
                          <span className="flex w-[190px] shrink-0 flex-col items-end gap-1.5">
                            {dialect && query.trim() ? (
                              <CountButton
                                counted={counted}
                                onCount={() => onCount(dialect, query)}
                                dialect={dialect}
                              />
                            ) : null}
                            {query.trim() ? ask(part, `${s.name} query`) : null}
                          </span>
                        ),
                      })}
                      {dialect ? <CountResult counted={counted} dialect={dialect} /> : null}
                      <Notes notes={notes} />
                    </li>
                  );
                })}
              </ul>
              {suggestion ? null : (
                <div className="mt-2 flex gap-4">
                  {(
                    [
                      [
                        "Add PubMed",
                        (ids: string[]) =>
                          PUBMED(ids.includes("medline") ? freshId("medline", ids) : "medline"),
                      ],
                      [
                        "Add ClinicalTrials.gov",
                        (ids: string[]) =>
                          CTGOV(
                            ids.includes("clinicaltrials_gov")
                              ? freshId("clinicaltrials_gov", ids)
                              : "clinicaltrials_gov",
                          ),
                      ],
                      [
                        "Add another source",
                        (ids: string[]) => ({
                          id: freshId("source", ids),
                          kind: "bibliographic",
                          name: "",
                        }),
                      ],
                    ] as const
                  ).map(([text, make]) => (
                    <AddButton
                      key={text}
                      onClick={() =>
                        editTopic((x) => {
                          const ids = x.source_plan.sources.map((y) => y.id);
                          x.source_plan = {
                            ...x.source_plan,
                            sources: [...x.source_plan.sources, make(ids)],
                          };
                        })
                      }
                    >
                      {text}
                    </AddButton>
                  ))}
                </div>
              )}
              <ReferenceSetEditor
                topic={topic}
                disabled={suggestion}
                onChange={(next) => editTopic((x) => (x.reference_set = next))}
              />
            </section>
          );
        })}
        {suggestion ? null : (
          <div className="mt-6">
            <AddButton
              onClick={() =>
                change((x) => {
                  const id = freshId(
                    "topic",
                    x.search_topics.map((tp) => tp.id),
                  );
                  const cId = freshId(
                    "C",
                    x.search_topics.flatMap((tp) => tp.criteria.map((c) => c.id)),
                  );
                  x.search_topics = [
                    ...x.search_topics,
                    {
                      id,
                      label: { [lang]: `Topic ${x.search_topics.length + 1}` },
                      mode: "M1",
                      scopes: x.questions.length ? [x.questions[0]!.id] : [],
                      audit: { sentinel_percent: "1", random_audit_percent: "10" },
                      freshness: { max_age_months: 12 },
                      source_plan: { sources: [PUBMED("medline")] },
                      criteria: [
                        {
                          id: cId,
                          slot: "population",
                          polarity: "include",
                          text: { [lang]: "" },
                          decidable_at: ["title_abstract", "full_text"],
                          applies_to: [id],
                        },
                      ],
                    },
                  ];
                })
              }
            >
              Add a search topic
            </AddButton>
          </div>
        )}
      </article>
    </section>
  );
}

const IDENTIFIER_KINDS: ReadonlyArray<readonly [IdentifierKind, string]> = [
  ["doi", "DOI"],
  ["pmid", "PMID"],
  ["nct", "NCT"],
  ["isrctn", "ISRCTN"],
  ["eudract", "EudraCT"],
  ["euct", "EUCT"],
];

function ReferenceSetEditor({
  topic,
  disabled,
  onChange,
}: {
  topic: Topic;
  disabled: boolean;
  onChange: (next: ReferenceSet) => void;
}) {
  const ref = topic.reference_set ?? {};
  const dev = ref.development ?? [];
  const val = ref.validation ?? [];
  const press = ref.press ?? null;

  const updateList = (key: "development" | "validation", nextList: ReadonlyArray<KnownInclude>) => {
    onChange({ ...ref, [key]: nextList });
  };

  const renderList = (
    key: "development" | "validation",
    title: string,
    items: ReadonlyArray<KnownInclude>,
  ) => (
    <div className="grid gap-2">
      <h4 className="text-xs font-semibold text-ink-2">{title}</h4>
      {items.length > 0 ? (
        <ul className="grid gap-2">
          {items.map((item, i) => (
            <li
              key={`${key}-${i}`}
              className="grid grid-cols-[6.5rem_minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-2"
            >
              <Select
                aria-label={`${title} identifier kind ${i + 1}`}
                value={item.kind}
                disabled={disabled}
                onChange={(e) => {
                  const kind = e.currentTarget.value as IdentifierKind;
                  updateList(
                    key,
                    items.map((x, idx) => (idx === i ? { ...x, kind } : x)),
                  );
                }}
                className="!py-1 !text-xs"
              >
                {IDENTIFIER_KINDS.map(([k, label]) => (
                  <option key={k} value={k}>
                    {label}
                  </option>
                ))}
              </Select>
              <input
                type="text"
                aria-label={`${title} identifier value ${i + 1}`}
                disabled={disabled}
                value={item.value}
                placeholder="e.g. 10.1056/NEJMoa123 or 12345678"
                onChange={(e) => {
                  const value = e.currentTarget.value;
                  updateList(
                    key,
                    items.map((x, idx) => (idx === i ? { ...x, value } : x)),
                  );
                }}
                className="w-full rounded-[4px] border border-rule-strong bg-sheet px-2.5 py-1 text-sm text-ink placeholder:text-ink-3"
              />
              <input
                type="text"
                aria-label={`${title} note ${i + 1}`}
                disabled={disabled}
                value={item.note ?? ""}
                placeholder="Note (optional)"
                onChange={(e) => {
                  const note = e.currentTarget.value;
                  updateList(
                    key,
                    items.map((x, idx) => (idx === i ? { ...x, note: note || null } : x)),
                  );
                }}
                className="w-full rounded-[4px] border border-rule-strong bg-sheet px-2.5 py-1 text-sm text-ink placeholder:text-ink-3"
              />
              {disabled ? null : (
                <RemoveButton
                  label={`Remove ${title.toLowerCase()} record ${i + 1}`}
                  onClick={() =>
                    updateList(
                      key,
                      items.filter((_, idx) => idx !== i),
                    )
                  }
                />
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {disabled ? null : (
        <AddButton
          onClick={() => updateList(key, [...items, { kind: "pmid", value: "", note: null }])}
        >
          Add {key === "development" ? "development" : "validation"} record
        </AddButton>
      )}
    </div>
  );

  return (
    <div
      id={`form-reference-set-${topic.id}`}
      data-testid="reference-set"
      className="mt-6 grid gap-3"
    >
      <h3 className="text-md font-semibold">Reference set</h3>
      {renderList("development", "Development set", dev)}
      {renderList("validation", "Validation set", val)}
      <div className="grid gap-2">
        <h4 className="text-xs font-semibold text-ink-2">PRESS peer review</h4>
        <div className="grid grid-cols-[8rem_minmax(0,1fr)_10rem] items-center gap-2">
          <Select
            aria-label={`PRESS review status for ${topic.id}`}
            value={press?.status ?? ""}
            disabled={disabled}
            onChange={(e) => {
              const status = e.currentTarget.value;
              if (status === "planned" || status === "done") {
                onChange({
                  ...ref,
                  press: {
                    status,
                    reviewer: press?.reviewer ?? null,
                    reviewed_on: press?.reviewed_on ?? null,
                  },
                });
              } else {
                onChange({ ...ref, press: null });
              }
            }}
            className="!py-1 !text-xs"
          >
            <option value="">Not recorded</option>
            <option value="planned">Planned</option>
            <option value="done">Done</option>
          </Select>
          {press ? (
            <>
              <input
                type="text"
                aria-label={`PRESS reviewer for ${topic.id}`}
                disabled={disabled}
                value={press.reviewer ?? ""}
                placeholder="Reviewer (optional)"
                onChange={(e) =>
                  onChange({
                    ...ref,
                    press: { ...press, reviewer: e.currentTarget.value || null },
                  })
                }
                className="w-full rounded-[4px] border border-rule-strong bg-sheet px-2.5 py-1 text-sm text-ink placeholder:text-ink-3"
              />
              <input
                type="date"
                aria-label={`PRESS review date for ${topic.id}`}
                disabled={disabled}
                value={press.reviewed_on ?? ""}
                onChange={(e) =>
                  onChange({
                    ...ref,
                    press: { ...press, reviewed_on: e.currentTarget.value || null },
                  })
                }
                className="w-full rounded-[4px] border border-rule-strong bg-sheet px-2.5 py-1 text-sm text-ink"
              />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** "Primary outcome" or "Secondary outcome 2": numbered within its category when the category
 * has more than one. */
const outcomeLabel = (outcomes: Doc["outcomes"], index: number) => {
  const o = outcomes[index]!;
  const kind = o.category === "primary" ? "Primary outcome" : "Secondary outcome";
  const same = outcomes.filter((y) => y.category === o.category);
  return same.length > 1 ? `${kind} ${same.indexOf(o) + 1}` : kind;
};

function SectionHead({ id, title }: { id?: string; title: string }) {
  return (
    <h2 id={id} className="mt-10 mb-3 text-lg font-semibold">
      {title}
    </h2>
  );
}

function AddButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="mt-1 justify-self-start text-sm text-petrol hover:underline"
    >
      {children}
    </button>
  );
}

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="rounded-[3px] px-1.5 text-sm text-ink-3 hover:bg-exclude-wash hover:text-exclude"
    >
      Remove
    </button>
  );
}

function FieldIssues({ issues }: { issues: ReadonlyArray<ProtocolIssue> }) {
  if (!issues.length) return null;
  return (
    <ul className="grid gap-0.5 text-xs text-exclude" data-testid="field-issues">
      {issues.map((i, n) => (
        <li key={n}>{plainIssue(i.message)}</li>
      ))}
    </ul>
  );
}

/** One field of the form, edited in place. A field a model wrote has a dashed rule and an AI mark
 * beside its label. `multiline` lets Enter start a new line. */
function FormField({
  id,
  label,
  value,
  onChange,
  onBlur,
  multiline,
  mono,
  placeholder,
  big,
  rows,
  after,
  mark,
  model,
  issues,
  readOnly,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (text: string) => void;
  onBlur?: (() => void) | undefined;
  multiline?: boolean;
  mono?: boolean;
  placeholder?: string;
  big?: boolean;
  /** At least this many lines, for a text a person writes in sentences. */
  rows?: number | undefined;
  after?: ReactNode;
  mark: string | null;
  model: string | null;
  issues: ReadonlyArray<ProtocolIssue>;
  readOnly: boolean;
}) {
  const control = `w-full rounded-[3px] border bg-transparent px-2 py-1 text-ink outline-none placeholder:font-normal placeholder:text-ink-3 hover:border-rule-strong focus:border-petrol focus:bg-sheet ${
    issues.length ? "border-exclude" : "border-rule"
  } ${mono ? "font-mono text-[12.5px] leading-[19px]" : big ? "text-xl font-semibold" : "text-sm"} [field-sizing:content] resize-none read-only:hover:border-transparent`;
  const inputId = `field-${id}`;
  return (
    <div
      className={`grid gap-0.5 ${mark ? "border-l-2 border-dashed border-petrol pl-2.5" : "pl-3"}`}
      data-testid={mark ? "ai-written" : "field"}
      data-model={model ?? undefined}
    >
      <span className="flex items-center gap-1.5 pl-2">
        <label htmlFor={inputId} className="text-xs font-semibold text-ink-2">
          {label}
        </label>
        {mark ? <AiTag label={mark} /> : null}
      </span>
      <span className="flex items-start gap-3">
        {/* A textarea for every field, so a long value wraps instead of hiding. Enter adds a line
        only where a line break means something. */}
        <textarea
          id={inputId}
          value={value}
          readOnly={readOnly}
          rows={rows ?? 1}
          spellCheck={!mono}
          placeholder={placeholder}
          onChange={(e) => onChange(e.currentTarget.value)}
          onBlur={onBlur}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !multiline && !e.ctrlKey && !e.metaKey) e.preventDefault();
          }}
          className={`${control} min-w-0 ${rows && rows > 1 ? "min-h-[72px]" : "min-h-[30px]"}`}
        />
        {after}
      </span>
      <span className="pl-2">
        <FieldIssues issues={issues} />
      </span>
    </div>
  );
}

/** What a source or the compiler said about a query: a word PubMed found nowhere, a field tag it
 * does not know. Usually a typo. Nothing stops on them. */
function Notes({ notes }: { notes: ReadonlyArray<string> }) {
  if (!notes.length) return null;
  return (
    <ul className="grid gap-0.5 pl-5 text-xs text-unclear" data-testid="strategy-notes">
      {notes.map((n) => (
        <li key={n} className="border-l-2 border-unclear pl-2">
          {n}
        </li>
      ))}
    </ul>
  );
}

function CountButton({
  counted,
  onCount,
  dialect,
}: {
  counted: Counted | undefined;
  onCount: () => void;
  dialect: QueryDialect;
}) {
  return (
    <button
      type="button"
      onClick={onCount}
      disabled={counted?.state === "counting"}
      className="rounded-[3px] border border-rule-strong bg-sheet px-2 py-0.5 text-xs whitespace-nowrap text-ink-2 hover:border-petrol hover:text-petrol disabled:opacity-50"
    >
      {counted?.state === "counting"
        ? `Asking ${SOURCE_NAME[dialect]}`
        : counted?.state === "failed"
          ? "Retry"
          : `Count hits in ${SOURCE_NAME[dialect]}`}
    </button>
  );
}

/** What the last count of a query found, or why it found nothing, under the query. */
function CountResult({
  counted,
  dialect,
}: {
  counted: Counted | undefined;
  dialect: QueryDialect;
}) {
  if (counted?.state === "done")
    return (
      <p
        className="pl-5 text-xs text-ink-2"
        data-testid="hit-count"
        title={counted.count.query_translation ?? undefined}
      >
        <span className="text-sm font-semibold text-ink">
          {counted.count.count.toLocaleString("en-GB")}
        </span>{" "}
        hits in {SOURCE_NAME[dialect]} today
      </p>
    );
  if (counted?.state === "failed")
    return (
      <p
        className="pl-5 text-xs [overflow-wrap:anywhere] text-exclude"
        role="alert"
        data-testid="count-failed"
      >
        {counted.message} Use Retry to ask again.
      </p>
    );
  return null;
}

function Unsaved({
  working,
  next,
  issues,
  saving,
  drafts,
  onSave,
  onDiscard,
  children,
}: {
  working: Working;
  next: number;
  issues: ReadonlyArray<ProtocolIssue>;
  saving: boolean;
  /** A model is set up: a new draft waits until the changes are saved or discarded. */
  drafts: boolean;
  onSave: () => void;
  onDiscard: () => void;
  /** The publish step, shown under the save step it waits for. */
  children: ReactNode;
}) {
  const { me } = useProject();
  return (
    <section data-testid="unsaved-panel" className="rounded-[4px] bg-sheet-2 px-4 py-4">
      <h2 className="text-md font-semibold">Not saved as a revision</h2>
      <p className="mt-1 text-sm text-ink-2">
        {working.base
          ? `You are changing revision ${working.base.seq}.`
          : "You are writing a new protocol."}{" "}
        Saving adds revision {next} to the history, written by {me.display_name}. You can count a
        query's hits before you save.
      </p>
      {issues.length ? (
        <>
          <h3 className="mt-4 text-sm font-semibold text-exclude">
            Fix {issues.length} {issues.length === 1 ? "problem" : "problems"} before you save
          </h3>
          <p className="mt-0.5 text-xs text-ink-2">The form marks each one in red at its field.</p>
          <Issues issues={issues} doc={working.doc} />
        </>
      ) : null}
      <div className="mt-4 flex items-center gap-3">
        <Button kind="primary" onClick={onSave} disabled={saving}>
          {saving ? "Saving" : `Save as revision ${next}`}
        </Button>
        <Button onClick={onDiscard}>Discard</Button>
      </div>
      {drafts ? (
        <p className="mt-3 text-xs text-ink-2" data-testid="draft-locked">
          Save or discard your changes before you ask the model for a new draft.
        </p>
      ) : null}
      {children}
    </section>
  );
}

/** The query as a proofreader marks it: each change at its place, numbered, with the chosen ones
 * struck and inserted and the others left as they are. */
function StrategyMarkup({
  strategy,
  changes,
  chosen,
}: {
  strategy: string;
  changes: ReadonlyArray<SuggestedChange>;
  chosen: ReadonlySet<string>;
}) {
  const parts: ReactNode[] = [];
  let at = 0;
  const ordered = [...changes].sort((a, b) => (a.start ?? 0) - (b.start ?? 0));
  for (const [n, c] of ordered.entries()) {
    const start = c.start ?? 0;
    const before = String(c.before ?? "");
    parts.push(strategy.slice(at, start));
    const on = chosen.has(c.id);
    parts.push(
      <span key={c.id} data-change={c.id}>
        <sup className="mr-0.5 font-sans text-[10px] font-semibold text-petrol">{n + 1}</sup>
        <del className={on ? "text-exclude decoration-exclude" : "no-underline"}>{before}</del>
        {on ? (
          <ins className="bg-include-wash text-include underline decoration-include decoration-1 underline-offset-2">
            {String(c.after ?? "")}
          </ins>
        ) : null}
      </span>,
    );
    at = start + before.length;
  }
  parts.push(strategy.slice(at));
  return (
    <pre
      className="text-[12.5px] leading-[21px] whitespace-pre-wrap [&_del]:no-underline [&_del.text-exclude]:line-through"
      data-testid="strategy-markup"
    >
      {parts}
    </pre>
  );
}

const applyChosen = (
  strategy: string,
  changes: ReadonlyArray<SuggestedChange>,
  chosen: ReadonlySet<string>,
) =>
  [...changes]
    .filter((c) => chosen.has(c.id))
    .sort((a, b) => (b.start ?? 0) - (a.start ?? 0))
    .reduce((text, c) => {
      const start = c.start ?? 0;
      return (
        text.slice(0, start) +
        String(c.after ?? "") +
        text.slice(start + String(c.before ?? "").length)
      );
    }, strategy);

const show = (value: unknown) =>
  value === null || value === undefined
    ? "Nothing"
    : typeof value === "string"
      ? value
      : JSON.stringify(value);

function SuggestionReview({
  revision,
  base,
  countOf,
  onCount,
  onAccept,
  onReject,
}: {
  revision: ProtocolRevision;
  base: ProtocolRevision | null;
  countOf: (dialect: QueryDialect, strategy: string) => Counted | undefined;
  onCount: (dialect: QueryDialect, strategy: string) => void;
  onAccept: (ids: ReadonlyArray<string>) => Promise<void>;
  onReject: () => void;
}) {
  const suggestion = revision.suggestion;
  const changes = suggestion?.changes ?? [];
  const [chosen, setChosen] = useState<ReadonlySet<string>>(
    () => new Set(changes.map((c) => c.id)),
  );
  const [busy, setBusy] = useState(false);
  const toggle = (id: string) =>
    setChosen((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const accept = async () => {
    if (!chosen.size || busy) return;
    setBusy(true);
    try {
      await onAccept(changes.filter((c) => chosen.has(c.id)).map((c) => c.id));
    } finally {
      setBusy(false);
    }
  };
  useKeys((event) => {
    const n = Number(event.key);
    if (Number.isInteger(n) && n >= 1 && n <= changes.length)
      return (toggle(changes[n - 1]!.id), true);
    if (event.key === "a") return (void accept(), true);
    if (event.key === "Escape") return (onReject(), true);
    return false;
  });
  if (!suggestion || !base) return null;

  const strategySource = (() => {
    if (suggestion.kind !== "strategy") return null;
    for (const t of docOf(base).search_topics)
      for (const s of t.source_plan.sources) if (strategyPath(t, s) === suggestion.part) return s;
    return null;
  })();
  const dialect = strategySource ? dialectOf(strategySource) : null;
  const before = strategySource?.strategy ?? "";
  // The test IDs stay as they were: count-Now, count-change, count-choice.
  const variants: ReadonlyArray<readonly [string, string, string]> = strategySource
    ? [
        ["As it is now", "Now", before],
        [
          "With all suggestions",
          "change",
          applyChosen(before, changes, new Set(changes.map((c) => c.id))),
        ],
        ["With your selection", "choice", applyChosen(before, changes, chosen)],
      ]
    : [];
  const unreached = dialect
    ? variants.map(([, , s]) => countOf(dialect, s)).find((c) => c?.state === "failed")
    : undefined;
  const model = revision.model;

  return (
    <div data-testid="suggestion">
      <h2 className="text-md font-semibold">
        {changes.length} suggested {changes.length === 1 ? "change" : "changes"} to the{" "}
        {partName(docOf(base), suggestion.part)}
      </h2>
      <p className="mt-1 text-xs text-ink-2">
        Suggested by {model?.recipe_id}
        {model?.model_identity && model.model_identity !== model.recipe_id
          ? ` (${model.model_identity})`
          : ""}
        {model?.endpoint ? ` at ${model.endpoint}` : ""}. Tick the changes you want and accept them.
        Kittum saves them as a new revision under your name.
      </p>

      {strategySource ? (
        <div className="mt-4 border-y border-rule bg-sheet px-3 py-2.5">
          <StrategyMarkup strategy={before} changes={changes} chosen={chosen} />
        </div>
      ) : null}

      <ol className="mt-4 grid gap-3">
        {changes.map((c, i) => (
          <li key={c.id}>
            <label
              className="grid cursor-pointer grid-cols-[auto_1fr] gap-x-2.5 text-sm"
              data-testid="change"
            >
              <input
                type="checkbox"
                checked={chosen.has(c.id)}
                onChange={() => toggle(c.id)}
                className="mt-[3px] accent-[var(--petrol)]"
                aria-label={`Change ${i + 1}`}
              />
              <span>
                <span className="font-semibold text-petrol">{i + 1}</span>{" "}
                {c.rationale || "The model gave no reason."}
                {suggestion.kind !== "strategy" ? (
                  <span className="mt-1 block text-xs">
                    <span className="block text-ink-2">{c.field}</span>
                    <span className="block text-ink-3 line-through decoration-rule-strong">
                      {show(c.before)}
                    </span>
                    <span className="block">{show(c.after)}</span>
                  </span>
                ) : null}
              </span>
              <span />
              <span className="text-2xs text-ink-3">
                Press <Key k={String(i + 1)} /> to tick or untick it
              </span>
            </label>
          </li>
        ))}
      </ol>

      {dialect ? (
        <div className="mt-5" data-testid="counts">
          <h3 className="text-sm font-semibold">How many hits each version of the query finds</h3>
          <p className="mt-0.5 text-xs text-ink-2">
            Kittum asks {SOURCE_NAME[dialect]} how many records match today. A count runs no search
            and adds nothing to the ledger.
          </p>
          <table className="mt-2 w-full text-sm">
            <tbody>
              {variants.map(([label, testId, s]) => {
                const counted = countOf(dialect, s);
                const notes = counted?.state === "done" ? (counted.count.warnings ?? []) : [];
                return (
                  <tr key={label} className="border-b border-rule align-baseline">
                    <td className="py-1 text-ink-2">
                      {label}
                      <Notes notes={notes} />
                    </td>
                    <td className="py-1 text-right font-semibold" data-testid={`count-${testId}`}>
                      {counted?.state === "done" ? (
                        counted.count.count.toLocaleString("en-GB")
                      ) : counted?.state === "counting" ? (
                        <span className="font-normal text-ink-3">Counting</span>
                      ) : counted?.state === "failed" ? (
                        <span className="font-normal text-exclude" title={counted.message}>
                          Not reached.{" "}
                          <button
                            type="button"
                            onClick={() => onCount(dialect, s)}
                            className="text-petrol underline"
                          >
                            Retry
                          </button>
                        </span>
                      ) : (
                        ""
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {unreached?.state === "failed" ? (
            <p className="mt-1 text-xs text-exclude" data-testid="count-failed">
              {unreached.message}
            </p>
          ) : null}
          <Button
            onClick={() => variants.forEach(([, , s]) => onCount(dialect, s))}
            className="mt-2"
          >
            Count the hits of all three versions
          </Button>
        </div>
      ) : null}

      <div className="mt-5 flex items-center gap-3">
        <Button
          kind="primary"
          onClick={() => void accept()}
          disabled={!chosen.size || busy}
          keys={["a"]}
        >
          {busy ? "Accepting" : `Accept ${chosen.size} of ${changes.length}`}
        </Button>
        <Button onClick={onReject} keys={["Escape"]}>
          Leave all
        </Button>
      </div>
    </div>
  );
}

/** Links to the parts of the form, so a long protocol is a click from each part. */
function FormLinks({ doc }: { doc: Doc }) {
  // The published protocol's order: criteria first, then the questions, the outcomes, and each
  // search topic's screening settings.
  const many = doc.search_topics.length > 1;
  const named = (t: Topic) =>
    many ? `, ${t.label[doc.default_language] ?? Object.values(t.label)[0] ?? ""}` : "";
  const links: ReadonlyArray<readonly [string, string]> = [
    ...doc.search_topics.map(
      (t) => [`form-criteria-${t.id}`, `Eligibility criteria${named(t)}`] as const,
    ),
    ["form-questions", "Questions"],
    ["form-outcomes", "Outcomes"],
    ["form-effect-modifiers", "Effect modifiers"],
    ...doc.search_topics.flatMap(
      (t) =>
        [
          [`form-mode-${t.id}`, `Screening mode${named(t)}`],
          [`form-instructions-${t.id}`, `Instructions for the AI${named(t)}`],
          [`bench-${t.id}`, `Test bench${named(t)}`],
          [`form-sources-${t.id}`, `Sources and queries${named(t)}`],
          [`form-reference-set-${t.id}`, `Reference set${named(t)}`],
        ] as const,
    ),
  ];
  // The part in view: the last one whose top has passed the reading line. A part the lead
  // jumped to stays the current one until the form scrolls again: near the end of the form a
  // part cannot reach the top, and the reading line would name the part before it.
  const [active, setActive] = useState<string | null>(null);
  const jumped = useRef<{ readonly id: string; readonly at: number } | null>(null);
  const ids = links.map(([id]) => id).join(" ");
  useEffect(() => {
    const scroller = document.querySelector("[data-form-scroll]");
    if (!scroller) return;
    const find = () => {
      const pinned = jumped.current;
      if (pinned && Math.abs(scroller.scrollTop - pinned.at) < 2) return setActive(pinned.id);
      jumped.current = null;
      // The reading line: about a third down the visible form, where a person reads.
      const box = scroller.getBoundingClientRect();
      const top = box.top + box.height * 0.35;
      let found: string | null = null;
      for (const id of ids.split(" ")) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= top) found = id;
      }
      setActive(found);
    };
    find();
    scroller.addEventListener("scroll", find, { passive: true });
    return () => scroller.removeEventListener("scroll", find);
  }, [ids]);
  return (
    <nav aria-label="Parts of the form" className="mt-5 text-sm">
      <h3 className="text-xs font-semibold text-ink-2">On this form</h3>
      <ul className="mt-1.5 grid gap-0.5 border-l border-rule">
        {links.map(([id, name]) => (
          <li key={id}>
            <a
              href={`#${id}`}
              aria-current={active === id ? "location" : undefined}
              onClick={(e) => {
                // The form scrolls in its own pane; scroll there instead of changing the URL.
                e.preventDefault();
                const at = jumpTo(id);
                if (at === null) return;
                jumped.current = { id, at };
                setActive(id);
              }}
              className={`-ml-px block border-l-2 py-0.5 pl-3 hover:underline ${active === id ? "border-petrol font-semibold text-ink" : "border-transparent text-petrol"}`}
            >
              {name}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** Room between the form's top edge and the part a link jumps to. */
const JUMP_GAP = 12;

/**
 * Scrolls the form so the part `id` starts just below everything that lies over the form's top:
 * the pane's own edge and whatever sticks to it (the fade, `data-form-cover`). It measures the
 * pane and the cover as they are laid out now, so a taller toolbar or cover never hides the
 * part's first label. Returns where the pane scrolled to, or null when the part is not there.
 */
const jumpTo = (id: string): number | null => {
  const scroller = document.querySelector("[data-form-scroll]");
  const target = document.getElementById(id);
  if (!scroller || !target) return null;
  const covers = [scroller, ...scroller.querySelectorAll("[data-form-cover]")];
  const edge = Math.max(
    scroller.getBoundingClientRect().top,
    ...covers.slice(1).map((c) => c.getBoundingClientRect().bottom),
  );
  scroller.scrollTop += target.getBoundingClientRect().top - edge - JUMP_GAP;
  return scroller.scrollTop;
};

/** The topic's screening mode: the chosen one with what it means, and the others one click away
 * under "Change screening mode", so the form shows a decision, not four options. */
function ModeChoice({
  topic,
  labelledBy,
  disabled,
  onMode,
}: {
  topic: Topic;
  labelledBy: string;
  disabled: boolean;
  onMode: (mode: Topic["mode"]) => void;
}) {
  const [changing, setChanging] = useState(false);
  const chosen = topic.mode ? MODE_LABELS[topic.mode] : undefined;
  const open = changing || !chosen;
  return (
    <div className="grid gap-2">
      {chosen ? (
        <div
          className="rounded-[4px] border border-petrol bg-petrol-wash px-3 py-2 text-sm"
          data-testid="mode-chosen"
          title={`Mode ${topic.mode}`}
        >
          <p className="font-semibold">{chosen.short}</p>
          <p className="max-w-[80ch] text-ink-2">{chosen.long}</p>
        </div>
      ) : null}
      {chosen && !disabled ? (
        <button
          type="button"
          aria-expanded={changing}
          onClick={() => setChanging((c) => !c)}
          className="flex items-center gap-1.5 justify-self-start text-sm text-petrol hover:underline"
        >
          <span aria-hidden="true" className={`inline-block ${changing ? "rotate-90" : ""}`}>
            ›
          </span>
          Change screening mode
        </button>
      ) : null}
      {open && !disabled ? (
        <div role="radiogroup" aria-labelledby={labelledBy} className="grid grid-cols-2 gap-2">
          {MODES.map((mode) => {
            const on = topic.mode === mode;
            return (
              <label
                key={mode}
                title={`Mode ${mode}`}
                className={`grid cursor-pointer gap-0.5 rounded-[4px] border px-3 py-2 text-sm ${on ? "border-petrol" : "border-rule-strong hover:border-ink-3"}`}
              >
                <span className="flex items-center gap-2 font-semibold">
                  <input
                    type="radio"
                    name={`mode-${topic.id}`}
                    value={mode}
                    checked={on}
                    onChange={() => {
                      onMode(mode);
                      setChanging(false);
                    }}
                    className="accent-[var(--petrol)]"
                  />
                  {MODE_LABELS[mode]!.short}
                </span>
                <span className="pl-[21px] text-sm text-ink-2">{MODE_LABELS[mode]!.long}</span>
              </label>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function Provenance({
  revision,
  revisions,
  people,
}: {
  revision: ProtocolRevision;
  revisions: ReadonlyArray<ProtocolRevision>;
  people: ReadonlyMap<string, string>;
}) {
  const seqOf = (id: string | null | undefined) => revisions.find((r) => r.id === id)?.seq;
  const model = revision.model;
  const written = revision.ai_parts ?? [];
  const person = people.get(revision.actor_id) ?? "Someone";
  const n = revision.accepted?.change_ids.length ?? 0;
  return (
    <section data-testid="provenance">
      <h2 className="text-md font-semibold" title={`Content hash ${revision.content_hash}`}>
        Draft revision {revision.seq}
      </h2>
      <p className="mt-1 text-sm text-ink-2">
        {revision.kind === "draft"
          ? `${model?.recipe_id ?? "A model"} drafted this protocol from the description ${person} wrote.`
          : revision.kind === "accepted" && revision.accepted
            ? `${person} accepted ${n} ${n === 1 ? "change" : "changes"} from revision ${seqOf(revision.accepted.suggestion_id)} into revision ${seqOf(revision.parent_id)}.`
            : revision.kind === "edit"
              ? `${person} wrote this revision by hand${revision.parent_id ? `, starting from revision ${seqOf(revision.parent_id)}` : ""}.`
              : revision.kind === "restore"
                ? `${person} restored revision ${seqOf(revision.parent_id)}. This revision is a copy of it.`
                : `${model?.recipe_id ?? "A model"} suggested these changes.`}
      </p>
      {model ? (
        <dl className="mt-3 grid grid-cols-[6.5rem_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
          <dt className="text-ink-3">Model</dt>
          <dd>
            {model.recipe_id}
            {model.model_identity ? (
              <span className="block text-ink-3">{model.model_identity}</span>
            ) : null}
          </dd>
          <dt className="text-ink-3">Where</dt>
          <dd>
            {model.endpoint
              ? `${model.serving} at ${model.endpoint}`
              : "Recorded answers, replayed"}
          </dd>
          <dt className="text-ink-3">Prompt</dt>
          <dd title={model.prompt_hash}>
            {model.prompt_version}, SHA-256 {model.prompt_hash.slice(0, 12)}
          </dd>
          <dt className="text-ink-3">Tries</dt>
          <dd>
            <ol className="grid gap-1">
              {model.attempts.map((a, i) => (
                <li key={i} data-testid="attempt">
                  {(a.issues ?? []).length ? (
                    <span className="text-exclude">
                      {i + 1}. Sent back. {(a.issues ?? []).map((x) => x.message).join(". ")}
                    </span>
                  ) : (
                    <span className="text-include">{i + 1}. Compiled.</span>
                  )}
                  <span className="block text-ink-3" title={a.raw_response_hash ?? undefined}>
                    Raw answer {a.raw_response_hash?.slice(0, 12) ?? "missing"}
                  </span>
                </li>
              ))}
            </ol>
          </dd>
        </dl>
      ) : null}
      {/* A revision written by hand with no model's field says so once, in the line above. */}
      {written.length || revision.kind !== "edit" ? (
        <p
          className="mt-2 flex items-center gap-1.5 text-xs text-ink-2"
          data-testid="written-count"
        >
          {written.length ? (
            <>
              <AiTag label="Written by a model" />
              {written.length} {written.length === 1 ? "field was" : "fields were"} written by a
              model. Point at a mark to see which.
            </>
          ) : (
            "A person wrote every field."
          )}
        </p>
      ) : null}
    </section>
  );
}

function Compare({
  revision,
  revisions,
}: {
  revision: ProtocolRevision;
  revisions: ReadonlyArray<ProtocolRevision>;
}) {
  const { workbench } = useRouteContext({ from: "/p/$projectId" });
  const { project, me } = useProject();
  const others = revisions.filter((r) => r.id !== revision.id);
  const [other, setOther] = useState(revision.parent_id ?? others.at(-1)?.id ?? "");
  const [diff, setDiff] = useState<ProtocolDiff | null>(null);
  useEffect(() => {
    if (!other) return;
    let live = true;
    run(
      workbench.compareRevisions({
        projectId: project.id,
        as: me.actor_id,
        from: other,
        to: revision.id,
      }),
    ).then(
      (d) => live && setDiff(d),
      () => live && setDiff(null),
    );
    return () => {
      live = false;
    };
  }, [workbench, project.id, me.actor_id, other, revision.id]);
  if (!others.length) return null;
  const changes = diff?.changes ?? [];
  return (
    <section className="mt-6 border-t border-rule-strong pt-4">
      <Field label="Compare with">
        <Select
          value={other}
          onChange={(e) => setOther(e.currentTarget.value)}
          aria-label="Compare with revision"
        >
          {others.map((r) => (
            <option key={r.id} value={r.id}>
              Revision {r.seq}, {KIND[r.kind].toLowerCase()}
            </option>
          ))}
        </Select>
      </Field>
      <ol className="mt-3 grid gap-2 text-sm" data-testid="revision-diff">
        {changes.length === 0 ? (
          <li className="text-ink-2">The two revisions are the same.</li>
        ) : null}
        {changes.slice(0, 40).map((c) => (
          <li
            key={c.path}
            className="border-l-2 border-rule-strong pl-3"
            data-testid="revision-change"
          >
            <span className="block text-xs font-semibold break-words text-ink-2">{c.path}</span>
            {typeof c.before === "string" && typeof c.after === "string" ? (
              <WordDiff before={c.before} after={c.after} />
            ) : (
              <>
                <span className="block text-ink-3 line-through decoration-rule-strong break-words">
                  {show(c.before)}
                </span>
                <span className="block break-words">{show(c.after)}</span>
              </>
            )}
          </li>
        ))}
        {changes.length > 40 ? (
          <li className="text-ink-2">{changes.length - 40} more changes</li>
        ) : null}
      </ol>
    </section>
  );
}

/** Two texts as one, word by word: removed words struck, added ones underlined. */
function WordDiff({ before, after }: { before: string; after: string }) {
  const a = before.split(/(\s+)/);
  const b = after.split(/(\s+)/);
  // The longest common subsequence of the tokens, filled from the end.
  const lcs = Array.from({ length: a.length + 1 }, () =>
    Array.from({ length: b.length + 1 }, () => 0),
  );
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      lcs[i]![j] =
        a[i] === b[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
    }
  }
  const out: ReactNode[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      out.push(a[i]);
      i++;
      j++;
    } else if (j < b.length && (i === a.length || lcs[i]![j + 1]! >= lcs[i + 1]![j]!)) {
      out.push(
        <ins key={`b${j}`} className="bg-include-wash text-include no-underline">
          {b[j]}
        </ins>,
      );
      j++;
    } else {
      out.push(
        <del key={`a${i}`} className="text-exclude">
          {a[i]}
        </del>,
      );
      i++;
    }
  }
  return <span className="block break-words whitespace-pre-wrap">{out}</span>;
}

/** Publishing the revision on screen, and what stands in the way of it. The button is always
 * there; while it is disabled the steps that enable it are listed beside it, in the order to
 * take them. `before` names the steps that come before the reason: a revision has to be saved
 * and free of problems before it can be published. */
function Publish({
  versionLabel,
  inForce,
  reason,
  onReasonChange,
  before = [],
  onPublish,
}: {
  /** The label Kittum publishes the revision under: the one after the version in force, or the
   * revision's own before the first publication. */
  versionLabel: string;
  /** The label of the version in force, or null before the first publication. */
  inForce: string | null;
  /** Draft approval reason kept in the parent so saving a revision does not clear it. */
  reason: string;
  onReasonChange: (value: string) => void;
  /** What to do before this draft can be published at all, in order. */
  before?: ReadonlyArray<string>;
  onPublish?: (reason: string | null) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const steps = [...before, ...(reason.trim() ? [] : ["Write the reason for this version."])];
  const blocked = busy || steps.length > 0 || !onPublish;
  return (
    <form
      className="mt-4 grid gap-2.5 border-t border-rule pt-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (blocked) return;
        setBusy(true);
        setError(null);
        onPublish(reason.trim() || null)
          .catch((x) => setError(failure(x, "Kittum could not publish the protocol.")))
          .finally(() => setBusy(false));
      }}
    >
      <Field
        label="Reason (required)"
        hint="Why this version, in a sentence. The ledger keeps it with your approval."
      >
        <TextArea
          rows={2}
          value={reason}
          onChange={(e) => onReasonChange(e.currentTarget.value)}
          className="resize-y"
        />
      </Field>
      <p className="text-sm text-ink-2" data-testid="publishes-as">
        Publishing makes this draft protocol version {versionLabel}
        {inForce ? `, after version ${inForce}` : ""}. Every decision reads it from then on.
      </p>
      <div className="grid gap-2">
        <Button
          kind="primary"
          type="submit"
          disabled={blocked}
          aria-describedby={steps.length ? "publish-blockers" : undefined}
          className="justify-self-start"
        >
          {busy ? "Publishing" : `Publish version ${versionLabel}`}
        </Button>
        {steps.length ? (
          <div id="publish-blockers" data-testid="publish-blockers" className="text-sm">
            <p className="font-semibold">Before you can publish</p>
            <ol className="mt-0.5 grid list-decimal gap-0.5 pl-5 text-ink-2">
              {steps.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          </div>
        ) : null}
      </div>
      {error ? (
        <p role="alert" className="text-sm text-exclude" data-testid="form-error">
          {error}
        </p>
      ) : null}
    </form>
  );
}
