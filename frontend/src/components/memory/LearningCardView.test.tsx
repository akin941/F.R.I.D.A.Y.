import { afterEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextRequest } from "next/server";
import { POST as bulkApproveRoute } from "@/app/api/memory/learning/bulk-approve/route";
import { GET as digestRoute } from "@/app/api/memory/learning/digest/route";
import { POST as proposalRoute } from "@/app/api/memory/learning/proposals/[kind]/[itemId]/[action]/route";
import { LearningCardView } from "@/components/memory/LearningCardView";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { calledWith, confirmInDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";
import type { ApiLearningDigest, ApiLearningFactItem, ApiLearningItem } from "@/types/api";

vi.mock("next/navigation", () => ({ usePathname: () => "/memory/learning" }));
// The web server's own session, for the tests that run its real routes.
vi.mock("next/headers", () => ({
  cookies: async () => ({ get: (name: string) => ({ name, value: "token" }) }),
}));

const M1 = "11111111-1111-4111-8111-111111111111";
const M2 = "22222222-2222-4222-8222-222222222222";
const M3 = "33333333-3333-4333-8333-333333333333";
// Microseconds and an offset, as the backend writes them.
const SHOWN = "2026-11-20T06:00:00.123456+03:00";
const NOW = "2026-11-20T09:00:00.654321+03:00";
const P1 = "44444444-4444-4444-8444-444444444444";

function memoryItem(overrides: Partial<ApiLearningItem> = {}): ApiLearningItem {
  return {
    kind: "memory",
    id: M1,
    title: "Prefers small PRs",
    content: "The owner prefers small, reviewable PRs.",
    quote: "I want small PRs that I can review",
    memory_type: "preference",
    sensitivity: "normal",
    source_kind: "git",
    created_at: "2026-11-20T03:00:00Z",
    updated_at: SHOWN,
    bulk_approvable: false,
    actions: ["approve", "edit", "reject"],
    ...overrides,
  } as ApiLearningItem;
}

function coreBlockItem(): ApiLearningItem {
  return {
    kind: "core-block",
    id: P1,
    label: "current_focus",
    title: "current_focus",
    content: "Phase 8A learning UI",
    diff: "+ Phase 8A learning UI",
    base_version: 2,
    quote: "this week I am finishing the learning UI",
    inferred: true,
    source_kind: "harness",
    created_at: "2026-11-20T03:00:00Z",
    bulk_approvable: false,
    actions: ["approve", "reject"],
  };
}

const F1 = "55555555-5555-4555-8555-555555555555";
const F2 = "66666666-6666-4666-8666-666666666666";

function factItem(overrides: Partial<ApiLearningFactItem> = {}): ApiLearningItem {
  return {
    kind: "fact",
    id: F1,
    title: "billing api Hetzner'da çalışıyor.",
    content: "billing api Hetzner'da çalışıyor.",
    statement: "billing api Hetzner'da çalışıyor.",
    quote: "we moved the billing api to hetzner after the outage",
    predicate: "deployed_to",
    subject: { kind: "service", name: "billing api" },
    object: { kind: "service", name: "Hetzner" },
    valid_from: "2026-11-20T00:00:00Z",
    valid_to: null,
    confidence: 90,
    sensitivity: "normal",
    supersedes: {
      id: "77777777-7777-4777-8777-777777777777",
      statement: "billing api AWS'te çalışıyor.",
      valid_from: "2026-10-01T00:00:00Z",
      changed: false,
    },
    source_kind: "git",
    created_at: "2026-11-20T03:00:00Z",
    bulk_approvable: false,
    actions: ["approve", "edit", "reject"],
    ...overrides,
  };
}

function digest(items: ApiLearningItem[], firm: ApiLearningItem[] = []): ApiLearningDigest {
  const workspaces: ApiLearningDigest["workspaces"] = [
    { workspace: { id: "w-personal", name: "Kişisel", type: "personal" }, items },
  ];
  if (firm.length) workspaces.push({ workspace: { id: "w-firm", name: "Acme", type: "company" }, items: firm });
  return { since: "2026-11-19T00:00:00Z", count: items.length + firm.length, workspaces };
}

function stub(body: ApiLearningDigest) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(async (input) => {
    if (input === "/api/memory/learning/digest") return new Response(JSON.stringify(body), { status: 200 });
    return new Response(JSON.stringify({ id: "x" }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("LearningCardView", () => {
  it("groups proposals by workspace and always renders the provenance quote", async () => {
    stub(digest([memoryItem(), coreBlockItem()], [memoryItem({ id: M2, title: "Acme deploy day", quote: "" })]));
    renderWithClient(<LearningCardView />);

    expect(await screen.findByText("Prefers small PRs")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Kişisel" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Acme" })).toBeInTheDocument();
    const first = screen.getByTestId(`learning-item-${M1}`);
    expect(within(first).getByTestId("provenance-quote")).toHaveTextContent("I want small PRs that I can review");
    expect(within(screen.getByTestId(`learning-item-${P1}`)).getByTestId("provenance-quote")).toBeInTheDocument();
    // A missing quote is called out, never silently omitted.
    expect(within(screen.getByTestId(`learning-item-${M2}`)).getByTestId("quote-missing")).toBeInTheDocument();
    expect(within(first).getByText(/Git commit'leri/)).toBeInTheDocument();
  });

  it("approves a memory proposal through its own endpoint and removes it", async () => {
    const fetchMock = stub(digest([memoryItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${M1}`);
    await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/memory/${M1}/approve`)).toBe(true),
    );
  });

  it("core-block proposals: approve per item, no edit control, no body", async () => {
    const fetchMock = stub(digest([coreBlockItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${P1}`);
    expect(within(card).queryByRole("button", { name: "Düzenle" })).not.toBeInTheDocument();
    expect(within(card).getByText("+ Phase 8A learning UI")).toBeInTheDocument();
    await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/core-block/${P1}/approve`)).toBe(true),
    );
    const call = fetchMock.mock.calls.find(([url]) => url.endsWith("/approve"))!;
    expect(call[1]?.body).toBeUndefined();
  });

  it("rejects only from the confirmation dialog", async () => {
    const fetchMock = stub(digest([memoryItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${M1}`);
    await userEvent.click(within(card).getByRole("button", { name: "Reddet" }));
    expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/memory/${M1}/reject`)).toBe(false);
    await confirmInDialog("Reddet");
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/memory/${M1}/reject`)).toBe(true),
    );
  });

  it("edits a memory proposal with curated fields", async () => {
    const fetchMock = stub(digest([memoryItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${M1}`);
    await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
    const title = within(card).getByLabelText("Başlık");
    await userEvent.clear(title);
    await userEvent.type(title, "Small PRs");
    await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/memory/${M1}/edit`)).toBe(true),
    );
    const call = fetchMock.mock.calls.find(([url]) => url.endsWith("/edit"))!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({
      title: "Small PRs",
      content: "The owner prefers small, reviewable PRs.",
      seen_updated_at: SHOWN,
    });
  });

  it("offers no bulk control for non-work_log items", async () => {
    stub(digest([memoryItem(), memoryItem({ id: M2 }), coreBlockItem()]));
    renderWithClient(<LearningCardView />);
    await screen.findByTestId(`learning-item-${M1}`);
    expect(screen.queryByTestId("bulk-work-log")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("bulk-approves only the work_log items", async () => {
    const workLog = { memory_type: "work_log", bulk_approvable: true } as Partial<ApiLearningItem>;
    const fetchMock = stub(
      digest([memoryItem({ id: M1, ...workLog }), memoryItem({ id: M2, ...workLog }), memoryItem({ id: M3 })]),
    );
    renderWithClient(<LearningCardView />);
    const bulk = await screen.findByTestId("bulk-work-log");
    await userEvent.click(within(bulk).getByRole("button", { name: "2 günlük kaydını birlikte onayla" }));
    await confirmInDialog("Onayla");
    await waitFor(() => expect(calledWith(fetchMock, "POST", "/api/memory/learning/bulk-approve")).toBe(true));
    const call = fetchMock.mock.calls.find(([url]) => url === "/api/memory/learning/bulk-approve")!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({
      items: [
        { id: M1, seen_updated_at: SHOWN },
        { id: M2, seen_updated_at: SHOWN },
      ],
    });
  });

  it("renders a fact proposal's statement, quote, validity and supersedes line", async () => {
    stub(digest([factItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${F1}`);
    expect(card).toHaveAttribute("data-kind", "fact");
    expect(within(card).getByRole("heading", { name: "billing api Hetzner'da çalışıyor." })).toBeInTheDocument();
    expect(within(card).getByTestId("provenance-quote")).toHaveTextContent("we moved the billing api to hetzner");
    expect(within(card).getByTestId("fact-validity")).toHaveTextContent(/Geçerli:/);
    expect(within(card).getByTestId("fact-supersedes")).toHaveTextContent("billing api AWS'te çalışıyor.");
    expect(within(card).getByText("Bilgi önerisi")).toBeInTheDocument();
  });

  it("approves and rejects a fact through its own routes, with no body", async () => {
    const fetchMock = stub(digest([factItem(), factItem({ id: F2, supersedes: null })]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${F1}`);
    await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/fact/${F1}/approve`)).toBe(true),
    );
    const approve = fetchMock.mock.calls.find(([url]) => url.endsWith(`${F1}/approve`))!;
    expect(approve[1]?.body).toBeUndefined();
    const second = screen.getByTestId(`learning-item-${F2}`);
    await userEvent.click(within(second).getByRole("button", { name: "Reddet" }));
    await confirmInDialog("Reddet");
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/fact/${F2}/reject`)).toBe(true),
    );
  });

  it("edits a fact's statement", async () => {
    const fetchMock = stub(digest([factItem()]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${F1}`);
    await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
    const field = within(card).getByLabelText("Bilgi cümlesi");
    await userEvent.clear(field);
    await userEvent.type(field, "Billing api Hetzner'da.");
    await userEvent.click(within(card).getByRole("button", { name: "Kaydet ve onayla" }));
    await waitFor(() =>
      expect(calledWith(fetchMock, "POST", `/api/memory/learning/proposals/fact/${F1}/edit`)).toBe(true),
    );
    const call = fetchMock.mock.calls.find(([url]) => url.endsWith("/edit"))!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({ statement: "Billing api Hetzner'da." });
  });

  it("a changed supersede target leaves only edit and reject", async () => {
    stub(
      digest([
        factItem({
          supersedes: { id: "t", statement: "old", valid_from: "2026-10-01T00:00:00Z", changed: true },
          actions: ["edit", "reject"],
        }),
      ]),
    );
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${F1}`);
    expect(within(card).getByTestId("fact-supersedes-changed")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Onayla" })).not.toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Düzenle" })).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Reddet" })).toBeInTheDocument();
  });

  it("offers no bulk control for facts", async () => {
    stub(digest([factItem(), factItem({ id: F2 })]));
    renderWithClient(<LearningCardView />);
    await screen.findByTestId(`learning-item-${F1}`);
    expect(screen.queryByTestId("bulk-work-log")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("shows the empty state when nothing is pending", async () => {
    stub({ since: "2026-11-19T00:00:00Z", count: 0, workspaces: [] });
    renderWithClient(<LearningCardView />);
    expect(await screen.findByText(/İncelenecek öneri yok/)).toBeInTheDocument();
  });

  describe("when a proposal changed after it was shown", () => {
    /** Keeps the memory rows and compares the tokens, as the real backend does. */
    function backend(items: ApiLearningItem[]) {
      const rows = new Map(items.map((i) => [i.id, { ...i, status: "pending_approval" }]));
      const sent: { url: string; body: Record<string, unknown> }[] = [];
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string, init?: RequestInit) => {
          if (input === "/api/memory/learning/digest") {
            const waiting = [...rows.values()].filter((r) => r.status === "pending_approval");
            return json(digest(waiting as ApiLearningItem[]));
          }
          if (init?.method !== "POST") return json(rows.get(input.split("/")[3]!));
          const body = JSON.parse(init.body as string);
          sent.push({ url: input, body });
          const asked: { id: string; seen_updated_at: string }[] = body.items ?? [
            { id: input.split("/")[6], ...body },
          ];
          if (asked.some((a) => a.seen_updated_at !== (rows.get(a.id) as { updated_at?: string }).updated_at)) {
            return json({ detail: "changed", code: "memory.changed" }, 409);
          }
          const fields = { ...body, seen_updated_at: undefined, items: undefined };
          for (const { id } of asked) {
            const status = input.endsWith("/edit") ? rows.get(id)!.status : "approved";
            rows.set(id, {
              ...rows.get(id)!,
              ...fields,
              status,
              updated_at: "2026-11-20T10:00:00.000001+03:00",
            });
          }
          return json(rows.get(asked[0]!.id));
        }),
      );
      const change = (id: string, patch: object) =>
        rows.set(id, { ...rows.get(id)!, updated_at: NOW, ...patch } as never);
      return { rows, sent, change };
    }

    it("shows the current text instead of approving it", async () => {
      const { rows, sent, change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      change(M1, { content: "The owner prefers big PRs." });
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      expect(await within(card).findByRole("alert")).toHaveTextContent(tr.memory.changed);
      expect(within(card).getByText("The owner prefers big PRs.")).toBeInTheDocument();
      expect(rows.get(M1)!.status).toBe("pending_approval");
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      await waitFor(() => expect(rows.get(M1)!.status).toBe("approved"));
      expect(sent.map(({ body }) => body.seen_updated_at)).toEqual([SHOWN, NOW]);
    });

    it("keeps what is being typed", async () => {
      const { sent, change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
      await userEvent.type(within(card).getByLabelText("Başlık"), "!");
      change(M1, { content: "The owner prefers big PRs." });
      await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
      expect(await within(card).findByRole("alert")).toHaveTextContent("The owner prefers big PRs.");
      expect(within(card).getByLabelText("Başlık")).toHaveValue("Prefers small PRs!");
      await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
      await waitFor(() => expect(sent).toHaveLength(2));
      expect(sent[1]!.body).toEqual({
        title: "Prefers small PRs!",
        content: "The owner prefers big PRs.",
        seen_updated_at: NOW,
      });
      // The saved row brings its own token: approving right after is no conflict.
      await userEvent.click(await within(card).findByRole("button", { name: "Onayla" }));
      await waitFor(() => expect(sent).toHaveLength(3));
      expect(sent[2]!.body.seen_updated_at).toBe("2026-11-20T10:00:00.000001+03:00");
    });

    it("an open form or question keeps the version it was opened on when the card reloads", async () => {
      const { rows, sent, change } = backend([memoryItem(), memoryItem({ id: M2 })]);
      const { client } = renderWithClient(<LearningCardView />);
      const first = await screen.findByTestId(`learning-item-${M1}`);
      const second = screen.getByTestId(`learning-item-${M2}`);
      await userEvent.click(within(first).getByRole("button", { name: "Düzenle" }));
      await userEvent.click(within(second).getByRole("button", { name: "Reddet" }));
      change(M1, { content: "New one." });
      change(M2, { content: "New two." });
      await act(() => client.refetchQueries({ queryKey: queryKeys.learningDigest() }));
      await confirmInDialog("Reddet");
      expect(await within(second).findByRole("alert")).toHaveTextContent(tr.memory.changed);
      await userEvent.click(within(first).getByRole("button", { name: "Kaydet" }));
      expect(await within(first).findByRole("alert")).toHaveTextContent("New one.");
      expect(sent.map(({ body }) => body.seen_updated_at)).toEqual([SHOWN, SHOWN]);
      expect([...rows.values()].map((r) => r.status)).toEqual(["pending_approval", "pending_approval"]);
    });

    it("offers nothing more for a proposal somebody decided about meanwhile", async () => {
      const { change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      change(M1, { status: "rejected" });
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      expect(await within(card).findByText(tr.status.memory.rejected)).toBeInTheDocument();
      expect(within(card).getByRole("alert")).toHaveTextContent(tr.memory.decided);
      expect(within(card).queryByRole("button")).not.toBeInTheDocument();
    });

    it("an edit of a memory approved elsewhere leaves the card once it is saved", async () => {
      const { rows, change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
      await userEvent.type(within(card).getByLabelText("Başlık"), "!");
      change(M1, { status: "approved" });
      await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
      expect(await within(card).findByRole("alert")).toHaveTextContent(tr.memory.changedWhileEditing);
      expect(within(card).getByText(tr.status.memory.approved)).toBeInTheDocument();
      // The digest does not answer again, so the card itself has to know.
      const answer = globalThis.fetch;
      vi.stubGlobal("fetch", (input: string, init?: RequestInit) =>
        input === "/api/memory/learning/digest" ? new Promise(() => {}) : answer(input, init),
      );
      await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
      await waitFor(() => expect(card).not.toBeInTheDocument());
      expect(rows.get(M1)).toMatchObject({ title: "Prefers small PRs!", status: "approved" });
    });

    it("an edit of a memory rejected elsewhere cannot be saved, and stays readable", async () => {
      const { sent, change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
      await userEvent.type(within(card).getByLabelText("Başlık"), "!");
      change(M1, { status: "rejected" });
      await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
      expect(await within(card).findByRole("alert")).toHaveTextContent(tr.memory.closedWhileEditing);
      expect(within(card).getByRole("button", { name: "Kaydet" })).toBeDisabled();
      expect(within(card).getByLabelText("Başlık")).toHaveValue("Prefers small PRs!");
      expect(sent).toHaveLength(1);
      await userEvent.click(within(card).getByRole("button", { name: "Vazgeç" }));
      expect(within(card).getByRole("alert")).toHaveTextContent(tr.memory.decided);
      expect(within(card).queryByRole("button")).not.toBeInTheDocument();
    });

    it("a second refusal is a new alert", async () => {
      const { change } = backend([memoryItem()]);
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      change(M1, {});
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      const first = await within(card).findByRole("alert");
      change(M1, { updated_at: "2026-11-20T09:30:00.000002+03:00" });
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      await waitFor(() => expect(first).not.toBeInTheDocument());
      expect(within(card).getByRole("alert")).toHaveTextContent(tr.memory.changed);
    });

    it("tells the owner to reload a page that does not know what it showed", async () => {
      vi.stubGlobal("fetch", async (input: string) =>
        input === "/api/memory/learning/digest"
          ? new Response(JSON.stringify(digest([memoryItem({ updated_at: undefined })])))
          : new Response(JSON.stringify({ code: "memory.seen_required" }), { status: 400 }),
      );
      renderWithClient(<LearningCardView />);
      const card = await screen.findByTestId(`learning-item-${M1}`);
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      expect(await within(card).findByRole("alert")).toHaveTextContent(/sayfayı yenileyip/);
    });

    it("stops the whole bulk approval, also when the card reloaded behind the question", async () => {
      const workLog = { memory_type: "work_log", bulk_approvable: true } as Partial<ApiLearningItem>;
      const { rows, sent, change } = backend([memoryItem(workLog), memoryItem({ id: M2, ...workLog })]);
      const { client } = renderWithClient(<LearningCardView />);
      const bulk = await screen.findByTestId("bulk-work-log");
      const ask = "2 günlük kaydını birlikte onayla";
      await userEvent.click(within(bulk).getByRole("button", { name: ask }));
      change(M2, { content: "Another log." });
      await act(() => client.refetchQueries({ queryKey: queryKeys.learningDigest() }));
      await confirmInDialog("Onayla");
      expect(await within(bulk).findByText(tr.learning.card.bulkChanged)).toBeInTheDocument();
      await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
      expect(screen.getByText("Another log.")).toBeInTheDocument();
      expect([...rows.values()].map((r) => r.status)).toEqual(["pending_approval", "pending_approval"]);
      // Asked again, it covers what is on the screen now.
      await userEvent.click(within(bulk).getByRole("button", { name: ask }));
      await confirmInDialog("Onayla");
      await waitFor(() => expect(rows.get(M2)!.status).toBe("approved"));
      expect(sent[1]!.body).toEqual({
        items: [
          { id: M1, seen_updated_at: SHOWN },
          { id: M2, seen_updated_at: NOW },
        ],
      });
    });
  });
});

// The tests above answer for the web server, so they cannot see a decision
// that it refuses. Here the card's requests go through its real routes, and
// only the backend is a stub.
describe("the card through the web server's routes", () => {
  function stubBackend(body: ApiLearningDigest) {
    const backend: { path: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
      if (!input.startsWith("/api/")) {
        const path = new URL(input).pathname.replace(/^\/api\/v1/, "");
        if (path === "/memory/learning/digest") return new Response(JSON.stringify(body));
        backend.push({ path, body: init.body ? JSON.parse(init.body as string) : undefined });
        return new Response(JSON.stringify({ ...memoryItem(), id: "x" }));
      }
      const headers = new Headers(init.headers);
      headers.set("origin", "http://localhost:3001");
      const request = new NextRequest(`http://localhost:3001${input}`, {
        method: init.method,
        headers,
        body: init.body as string | undefined,
      });
      if (input === "/api/memory/learning/digest") return digestRoute(request);
      if (input === "/api/memory/learning/bulk-approve") return bulkApproveRoute(request);
      const [, kind, itemId, action] =
        input.match(/^\/api\/memory\/learning\/proposals\/([^/]+)\/([^/]+)\/([^/]+)$/) ?? [];
      if (!kind || !itemId || !action) return new Response(null, { status: 404 });
      return proposalRoute(request, { params: Promise.resolve({ kind, itemId, action }) });
    });
    return backend;
  }

  const token = { seen_updated_at: SHOWN };
  const text = { title: "Prefers small PRs", content: "The owner prefers small, reviewable PRs." };
  const statement = "billing api Hetzner'da çalışıyor.";
  const bodies: Record<ApiLearningItem["kind"], Record<string, unknown>> = {
    memory: { approve: token, edit: { ...text, ...token }, reject: token },
    fact: { approve: undefined, edit: { statement }, reject: undefined },
    "core-block": { approve: undefined, reject: undefined },
  };
  const offered = [memoryItem(), factItem(), coreBlockItem()].flatMap((item) =>
    item.actions.map((action) => ({ kind: item.kind, action, item })),
  );

  it.each(offered)("$kind: $action reaches the backend", async ({ kind, action, item }) => {
    const backend = stubBackend(digest([item]));
    renderWithClient(<LearningCardView />);
    const card = await screen.findByTestId(`learning-item-${item.id}`);
    const press = (name: string | RegExp) => userEvent.click(within(card).getByRole("button", { name }));
    if (action === "approve") await press("Onayla");
    if (action === "edit") {
      await press("Düzenle");
      await press(/^Kaydet/);
    }
    if (action === "reject") {
      await press("Reddet");
      await confirmInDialog("Reddet");
    }
    await waitFor(() =>
      expect(backend).toEqual([
        { path: `/memory/learning/proposals/${kind}/${item.id}/${action}`, body: bodies[kind][action] },
      ]),
    );
    expect(within(card).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("the bulk approval reaches the backend", async () => {
    const log = { memory_type: "work_log", bulk_approvable: true } as Partial<ApiLearningItem>;
    const backend = stubBackend(digest([memoryItem(log), memoryItem({ ...log, id: M2 })]));
    renderWithClient(<LearningCardView />);
    const bulk = await screen.findByTestId("bulk-work-log");
    await userEvent.click(within(bulk).getByRole("button", { name: /birlikte onayla/ }));
    await confirmInDialog("Onayla");
    await waitFor(() =>
      expect(backend).toEqual([
        {
          path: "/memory/learning/bulk-approve",
          body: { items: [{ id: M1, ...token }, { id: M2, ...token }] },
        },
      ]),
    );
  });
});
