import { describe, expect, test } from "vite-plus/test";

import { isRegistryOnly, studyLabel } from "./labels.ts";

describe("studyLabel", () => {
  test("names a study by its first author's surname and the year, whatever the author format", () => {
    expect(studyLabel(["Free C, Knight R"], 2011)).toBe("Free 2011");
    expect(studyLabel(["Free, Caroline"], 2011)).toBe("Free 2011");
    expect(studyLabel(["van der Berg JM"], 2025)).toBe("van der Berg 2025");
    expect(studyLabel(["López-Durán A"], 2025)).toBe("López-Durán 2025");
    expect(studyLabel(["Bricker JB, et al."], 2020)).toBe("Bricker 2020");
    expect(studyLabel([], 2020)).toBe("2020");
    expect(studyLabel(null, null)).toBeNull();
  });
});

describe("isRegistryOnly", () => {
  test("identifies trial registry entries without a DOI and excludes articles", () => {
    expect(isRegistryOnly({ doi: null, registry_ids: ["NCT05596773"], journal: null })).toBe(true);
    expect(isRegistryOnly({ doi: null, registry_ids: ["ISRCTN12345678"], journal: null })).toBe(
      true,
    );
    expect(isRegistryOnly({ doi: null, registry_ids: [], journal: "ClinicalTrials.gov" })).toBe(
      true,
    );
    expect(
      isRegistryOnly({
        doi: "10.1000/example",
        registry_ids: ["NCT05596773"],
        journal: "ClinicalTrials.gov",
      }),
    ).toBe(false);
    expect(
      isRegistryOnly({ doi: null, registry_ids: ["UNKNOWN-1"], journal: "Lancet Oncology" }),
    ).toBe(false);
  });
});
