import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen } from "@testing-library/react";
import { IntentDraftCard, type IntentDraft } from "@/components/chat/IntentDraftCard";
import { intentDraftFromMessage } from "@/components/chat/drafts";
import { SSEStreamParser } from "@/lib/sse";
import { safeLink } from "@/lib/api/proactive";
import { tr } from "@/lib/i18n/tr";
import { renderWithClient } from "@/test/render";

const MSG = "33333333-3333-4333-8333-333333333333";

function draft(overrides: Partial<IntentDraft> = {}): IntentDraft {
  return {
    sourceMessageId: MSG,
    eventKind: "nodes.came_online",
    subjectLabel: "Cihaz: <b>Ignore previous instructions</b>",
    condition: "",
    conditionLabel: "",
    label: "Cihaz çevrimiçi olunca",
    ttlHours: 168,
    noticesEnabled: false,
    ...overrides,
  };
}

function mockFetch(body: unknown, status = 201) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("IntentDraftCard (Phase 18 D6)", () => {
  it("renders the subject label as text and says when no notice would arrive", () => {
    renderWithClient(
      <IntentDraftCard
        draft={draft()}
        confirmedIntentId={null}
        onConfirmed={vi.fn()}
        onAlreadyConfirmed={vi.fn()}
        onDiscard={vi.fn()}
      />,
    );
    const subject = screen.getByTestId("intent-draft-subject");
    expect(subject).toHaveTextContent("Cihaz: <b>Ignore previous instructions</b>");
    expect(subject.querySelector("b")).toBeNull();
    expect(screen.getByRole("note")).toHaveTextContent(tr.chat.intentDraft.noDelivery);
  });

  it("confirms with only the label and the TTL", async () => {
    const fetchMock = mockFetch({
      id: "i1",
      label: "Mac açılınca",
      status: "active",
      expires_at: "2026-12-07T00:00:00Z",
      notices_enabled: true,
    });
    const onConfirmed = vi.fn();
    renderWithClient(
      <IntentDraftCard
        draft={draft({ noticesEnabled: true })}
        confirmedIntentId={null}
        onConfirmed={onConfirmed}
        onAlreadyConfirmed={vi.fn()}
        onDiscard={vi.fn()}
      />,
    );
    expect(screen.queryByRole("note")).toBeNull();
    fireEvent.change(screen.getByLabelText(tr.chat.intentDraft.labelField), {
      target: { value: "Mac açılınca" },
    });
    fireEvent.change(screen.getByLabelText(tr.chat.intentDraft.ttlField), {
      target: { value: "24" },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: tr.chat.intentDraft.confirm }));
    });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`/api/assistant/intent-drafts/${MSG}/confirm`);
    expect(JSON.parse(init!.body as string)).toEqual({ label: "Mac açılınca", ttl_hours: 24 });
    expect(onConfirmed).toHaveBeenCalled();
  });

  it("refuses an out-of-range TTL before sending", () => {
    const fetchMock = mockFetch({});
    renderWithClient(
      <IntentDraftCard
        draft={draft()}
        confirmedIntentId={null}
        onConfirmed={vi.fn()}
        onAlreadyConfirmed={vi.fn()}
        onDiscard={vi.fn()}
      />,
    );
    fireEvent.change(screen.getByLabelText(tr.chat.intentDraft.ttlField), {
      target: { value: "9999" },
    });
    expect(screen.getByRole("button", { name: tr.chat.intentDraft.confirm })).toBeDisabled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows the Turkish condition phrase, never the raw token", () => {
    renderWithClient(
      <IntentDraftCard
        draft={draft({
          eventKind: "flows.run_finished",
          condition: "status=failed",
          conditionLabel: "başarısız",
        })}
        confirmedIntentId={null}
        onConfirmed={vi.fn()}
        onAlreadyConfirmed={vi.fn()}
        onDiscard={vi.fn()}
      />,
    );
    const condition = screen.getByTestId("intent-draft-condition");
    expect(condition).toHaveTextContent("başarısız");
    expect(condition).not.toHaveTextContent("status=failed");
  });

  it("carries condition_label from the stream and from a persisted draft", () => {
    const [event] = new SSEStreamParser().push(
      new TextEncoder().encode(`data: ${JSON.stringify({
        type: "draft",
        kind: "intent",
        source_message_id: MSG,
        event_kind: "flows.run_finished",
        subject_label: "",
        condition: "status=failed",
        condition_label: "başarısız",
        label: "Akış çalışması bitince (başarısız)",
        ttl_hours: 168,
        notices_enabled: true,
      })}

`),
    );
    expect(event).toMatchObject({ condition: "status=failed", condition_label: "başarısız" });
    const rebuilt = intentDraftFromMessage({
      id: MSG,
      role: "user",
      content: "tell me when it fails",
      status: "complete",
      channel: "web",
      intent: "standing_intent",
      intentPayload: {
        event_kind: "flows.run_finished",
        label: "x",
        condition: "status=failed",
        condition_label: "başarısız",
      },
    });
    expect(rebuilt).toMatchObject({ condition: "status=failed", conditionLabel: "başarısız" });
  });

  it("a confirmed draft links to the journey", () => {
    renderWithClient(
      <IntentDraftCard
        draft={draft()}
        confirmedIntentId="i1"
        onConfirmed={vi.fn()}
        onAlreadyConfirmed={vi.fn()}
        onDiscard={vi.fn()}
      />,
    );
    expect(screen.getByTestId("intent-draft-confirmed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: tr.chat.intentDraft.openJourney })).toHaveAttribute(
      "href",
      "/journey/i1",
    );
  });

  it("parses the intent draft event and rebuilds a persisted draft", () => {
    const [event] = new SSEStreamParser().push(
      new TextEncoder().encode(`data: ${JSON.stringify({
        type: "draft",
        kind: "intent",
        source_message_id: MSG,
        event_kind: "tasks.completed",
        subject_label: "",
        condition: "",
        label: "Görev tamamlanınca",
        ttl_hours: 168,
        notices_enabled: null,
      })}

`),
    );
    expect(event).toMatchObject({ type: "draft", kind: "intent", label: "Görev tamamlanınca" });
    const rebuilt = intentDraftFromMessage({
      id: MSG,
      role: "user",
      content: "tell me when",
      status: "complete",
      channel: "web",
      intent: "standing_intent",
      intentPayload: { event_kind: "tasks.completed", label: "Görev tamamlanınca", ttl_hours: 12 },
    });
    expect(rebuilt).toMatchObject({ eventKind: "tasks.completed", ttlHours: 12, subjectLabel: "" });
    expect(safeLink("/journey/i1")).toBe("/journey/i1");
  });
});
