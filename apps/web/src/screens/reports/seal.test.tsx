import { createRoot } from "react-dom/client";
import type { Root } from "react-dom/client";
import { afterEach, describe, expect, test } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "../../styles.css";
import type { SealRefusal } from "../../data/schema.ts";
import { SealRefused } from "./Reports.tsx";

const HASH = "13a505afcc5414b5081a6b61e4bab97dfbf6b68fabc7f1144658abfe5389373e";

// The server's words for a search export the scan refused, as `explain_seal_refusal` writes them.
const ARTIFACT: SealRefusal = {
  file: `artifacts/${HASH}`,
  artifact: HASH,
  about: "Raw response, from ledger event 3: Morgan searched Lists and retrieved 3 records",
  reason: "uses the filter RunLengthDecode, which the scan cannot decode",
  message:
    `The bundle was not sealed. The file artifacts/${HASH} (Raw response, from ledger event 3:` +
    " Morgan searched Lists and retrieved 3 records) cannot be scanned for private values: it" +
    " uses the filter RunLengthDecode, which the scan cannot decode. To seal without it, seal" +
    " again and leave this file out with a reason.",
};

const LEDGER_COPY: SealRefusal = {
  file: "kittum.sqlite",
  artifact: null,
  about: null,
  reason: "holds a configured private value (the contact address, a key, or a password)",
  message:
    "The bundle was not sealed. The file kittum.sqlite holds a configured private value (the" +
    " contact address, a key, or a password). Kittum writes this file from the review's" +
    " records, so it cannot be left out.",
};

let root: Root | undefined;
afterEach(() => root?.unmount());

const show = (refusal: SealRefusal) => {
  const sealed: Array<[string, string]> = [];
  const container = document.createElement("div");
  document.body.replaceChildren(container);
  root = createRoot(container);
  root.render(
    <SealRefused
      refusal={refusal}
      leftOut={0}
      busy={false}
      onSealWithout={(artifact, reason) => sealed.push([artifact, reason])}
    />,
  );
  return sealed;
};

describe("a refused seal", () => {
  test("names the file, what it is, and why, and seals again without it once there is a reason", async () => {
    const sealed = show(ARTIFACT);
    const panel = page.getByTestId("seal-refused");
    await expect.element(panel).toMatchTextContent(ARTIFACT.file);
    await expect.element(panel).toMatchTextContent("Morgan searched Lists");
    await expect.element(panel).toMatchTextContent("RunLengthDecode");
    const leaveOut = page.getByRole("button", { name: "Seal without this file" });
    // Leaving a file out needs a reason, which the bundle lists beside its hash.
    await expect.element(leaveOut).toBeDisabled();
    await userEvent.fill(page.getByTestId("seal-withhold-reason"), "  the scan cannot read it ");
    await userEvent.click(leaveOut);
    expect(sealed).toEqual([[HASH, "the scan cannot read it"]]);
  });

  test("offers no way round a file Kittum writes itself", async () => {
    show(LEDGER_COPY);
    const panel = page.getByTestId("seal-refused");
    await expect.element(panel).toMatchTextContent("kittum.sqlite");
    await expect.element(panel).toMatchTextContent("cannot be left out");
    expect(page.getByRole("button", { name: "Seal without this file" }).query()).toBeNull();
  });
});
