import { describe, expect, it } from "vitest";
import { chatLine, countChars, withLine } from "@/components/intro/every-chat";

const LEAD = "Ad:";

describe("one line in the preferences block", () => {
  it("is always one line", () => {
    expect(chatLine(LEAD, " kısa\n\nve  net ")).toBe("Ad: kısa ve net");
  });

  it("goes to the end and changes nothing else", () => {
    expect(withLine("", LEAD, "Ad: A")).toEqual({ content: "Ad: A", replaces: null });
    expect(withLine("  Çay  \n\nson", LEAD, "Ad: A")!.content).toBe("  Çay  \n\nson\nAd: A");
    expect(withLine("Çay\n", LEAD, "Ad: A")!.content).toBe("Çay\nAd: A");
  });

  it("replaces only its own earlier line", () => {
    expect(withLine("Çay\nAd: A\n\nTarz: kısa", LEAD, "Ad: B")).toEqual({
      content: "Çay\nAd: B\n\nTarz: kısa",
      replaces: "Ad: A",
    });
  });

  it("is not added twice", () => {
    expect(withLine("Çay\nAd: A", LEAD, "Ad: A")).toBeNull();
  });

  it("counts characters as the backend does", () => {
    expect(countChars("ş👋")).toBe(2);
  });
});
