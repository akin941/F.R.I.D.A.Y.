import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Composer, LEARN_HINT } from "@/components/chat/Composer";
import { LearnPanel } from "@/components/skills/LearnPanel";
import { UntrustedReferencesNote } from "@/components/skills/SkillDetailView";
import {
  isLearnCommand,
  isLearnableFile,
  learnNote,
  learnOutcomeLabel,
  type LearnJob,
} from "@/lib/api/skills";

// Phase 18 D4: "Dosyadan öğren" and the learn jobs' status on /skills, the
// learned-references note and the chat composer's /öğren hint.

const WS = "22222222-2222-2222-2222-222222222222";

const JOB: LearnJob = {
  id: "j1",
  kind: "web",
  status: "done",
  outcome: "proposed",
  reason: "",
  sources: [
    { label: "https://example.org/kahve", url: "https://example.org/kahve", sha256: "a".repeat(64), chars: 900, fetched_at: "" },
  ],
  references: 1,
  truncated: false,
  text_deleted: true,
  version_id: "v1",
  skill_id: "s1",
  created_at: "2026-12-05T10:00:00Z",
  finished_at: "2026-12-05T10:00:05Z",
};

function stubFetch(jobs: LearnJob[], post?: () => Response) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body ?? null });
      if (method === "POST" && post) return post();
      return new Response(JSON.stringify({ workspace: WS, limits: { per_day: 5, file_max_bytes: 1 }, jobs }), {
        status: 200,
      });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("learn helpers", () => {
  it("labels outcomes and reasons in Friday's words", () => {
    expect(learnOutcomeLabel({ status: "running", outcome: "pending", reason: "" })).toMatch(/Okunuyor/);
    expect(learnOutcomeLabel({ status: "done", outcome: "proposed", reason: "" })).toMatch(/onayını bekliyor/);
    expect(learnOutcomeLabel({ status: "failed", outcome: "dropped", reason: "scan_dangerous" })).toMatch(
      /güvenlik taraması/,
    );
  });

  it("recognises the command and the learnable files", () => {
    expect(isLearnCommand("/öğren https://a.example")).toBe(true);
    expect(isLearnCommand("/learn")).toBe(true);
    expect(isLearnCommand("/öğrenci")).toBe(false);
    expect(isLearnCommand("bunu /öğren")).toBe(false);
    expect(isLearnableFile("Notlar.MD")).toBe(true);
    expect(isLearnableFile("a.txt")).toBe(true);
    expect(isLearnableFile("a.pdf")).toBe(false);
  });

  it("describes a learned version's source, never model text", () => {
    expect(learnNote({ kind: "learn", learn_source: "web", sources: [{ label: "https://x.example" }] })).toBe(
      "Öğrenilen web sayfasından: https://x.example",
    );
    expect(learnNote({ kind: "learn", learn_source: "file", sources: [{ label: "a.md" }] })).toBe(
      "Öğrenilen dosyadan: a.md",
    );
    expect(learnNote({ kind: "experience" })).toBeNull();
  });
});

describe("LearnPanel", () => {
  it("lists jobs with their status and a link to the pending draft", async () => {
    stubFetch([JOB]);
    render(<LearnPanel workspaceId={WS} />);
    expect(await screen.findByTestId("learn-job-j1")).toHaveTextContent("https://example.org/kahve");
    expect(screen.getByTestId("learn-job-j1")).toHaveTextContent("onayını bekliyor");
    expect(screen.getByRole("link", { name: /Taslağı incele/ })).toHaveAttribute("href", "/skills/s1");
  });

  it("uploads a .md file to the learn endpoint", async () => {
    const calls = stubFetch([], () => new Response(JSON.stringify({ ...JOB, status: "queued" }), { status: 202 }));
    render(<LearnPanel workspaceId={WS} />);
    const input = screen.getByLabelText(/Öğrenilecek/);
    await userEvent.upload(input, new File(["# Başlık\nmetin"], "notlar.md", { type: "text/markdown" }));
    await userEvent.click(screen.getByRole("button", { name: "Öğren" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.url).toBe(`/api/skills/learn?workspace=${WS}`);
    expect(post.body).toBeInstanceOf(FormData);
    expect(await screen.findByText(/Okudum/)).toBeInTheDocument();
  });

  it("refuses another file type before any request", async () => {
    const calls = stubFetch([]);
    render(<LearnPanel workspaceId={WS} />);
    const input = screen.getByLabelText(/Öğrenilecek/) as HTMLInputElement;
    await userEvent.upload(input, new File(["%PDF"], "a.pdf", { type: "application/pdf" }), {
      applyAccept: false,
    });
    await userEvent.click(screen.getByRole("button", { name: "Öğren" }));
    expect(await screen.findByText(/Yalnızca .md ya da .txt/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });
});

describe("learned references", () => {
  it("are marked untrusted data", () => {
    render(<UntrustedReferencesNote version={{ untrusted_references: ["references/part-01.md"] }} />);
    expect(screen.getByTestId("untrusted-references")).toHaveTextContent("references/part-01.md");
    expect(screen.getByTestId("untrusted-references")).toHaveTextContent(/talimat olarak asla/);
  });

  it("render nothing without untrusted references", () => {
    const { container } = render(<UntrustedReferencesNote version={{ untrusted_references: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Composer /öğren hint", () => {
  const base = { onChange: vi.fn(), onSend: vi.fn(), onStop: vi.fn(), isStreaming: false, disabled: false };

  it("explains the command while it is typed", () => {
    render(<Composer {...base} value="/öğren https://example.org" />);
    expect(screen.getByTestId("learn-hint")).toHaveTextContent(LEARN_HINT);
  });

  it("stays hidden for ordinary messages", () => {
    render(<Composer {...base} value="merhaba" />);
    expect(screen.queryByTestId("learn-hint")).toBeNull();
  });
});
