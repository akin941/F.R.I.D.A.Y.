import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ANSWER_MAX_CHARS } from "@/components/intro/IntroView";
import { tr } from "@/lib/i18n/tr";

const source = readFileSync(
  path.resolve(__dirname, "../../../../backend/memory/intro.py"),
  "utf8",
);

describe("the words of Tanışalım", () => {
  it("cover exactly the backend's questions, in its order", () => {
    const ids = [...source.matchAll(/\bQuestion\(\s*"([a-z]+)"/g)].map((match) => match[1]);
    expect(ids).toHaveLength(10);
    expect(Object.keys(tr.intro.questions)).toEqual(ids);
  });

  it("allow as many characters as the backend", () => {
    expect(source).toContain(`ANSWER_MAX_CHARS = ${ANSWER_MAX_CHARS}\n`);
  });

  it("say plainly what goes to the cloud and what never does", () => {
    expect(tr.intro.privacy).toContain("hiçbir zaman buluta gitmez");
    expect(tr.intro.privacy).toContain("sen onayladıktan sonra");
  });
});
