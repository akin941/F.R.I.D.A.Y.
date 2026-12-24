import { describe, expect, it } from "vitest";
import { activeNavHref, NAV_GROUPS, visibleNavGroups } from "@/components/shell/nav";

describe("visibleNavGroups (Phase 7 D12)", () => {
  const hrefs = (groups: typeof NAV_GROUPS) => groups.flatMap((g) => g.items.map((i) => i.href));

  it("hides a pack's item unless its probe said it is on", () => {
    expect(hrefs(NAV_GROUPS)).toContain("/workshop");
    expect(hrefs(visibleNavGroups({}))).not.toContain("/workshop");
    expect(hrefs(visibleNavGroups({ workshop: false }))).not.toContain("/workshop");
    expect(hrefs(visibleNavGroups({ workshop: true }))).toContain("/workshop");
  });

  it("keeps every kernel item regardless", () => {
    const kernel = hrefs(NAV_GROUPS).filter((href) => href !== "/workshop");
    expect(hrefs(visibleNavGroups({}))).toEqual(kernel);
  });
});

describe("activeNavHref (Phase 8A branch 6)", () => {
  it("lists the sessions page and the morning card", () => {
    const hrefs = NAV_GROUPS.flatMap((g) => g.items.map((i) => i.href));
    expect(hrefs).toContain("/sessions");
    expect(hrefs).toContain("/memory/learning");
    expect(hrefs).toContain("/memory/graph");
    expect(hrefs).toContain("/kurulum");
    expect(activeNavHref("/memory/graph")).toBe("/memory/graph");
  });

  it("marks only the most specific matching item", () => {
    expect(activeNavHref("/memory/learning")).toBe("/memory/learning");
    expect(activeNavHref("/memory")).toBe("/memory");
    expect(activeNavHref("/memory/ingestion")).toBe("/memory");
    expect(activeNavHref("/harness/jobs/1")).toBe("/harness");
    expect(activeNavHref("/nowhere")).toBeNull();
  });
});
