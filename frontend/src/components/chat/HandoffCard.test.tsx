import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { HandoffCard, validHandoff } from "@/components/chat/HandoffCard";
import { handoffFromMessage } from "@/components/chat/drafts";
import type { ChatMessageView } from "@/components/chat/types";

// Phase 7b D3: the handoff card renders only a known shell page and a UUID
// draft id, as a plain link; anything else renders nothing.

const ID = "11111111-1111-4111-8111-111111111111";

describe("HandoffCard", () => {
  it("links to the page with the draft id and shows the label as text", () => {
    render(<HandoffCard handoff={{ page: "/workshop", draftId: ID, label: "Atölyede aç" }} />);
    const link = screen.getByRole("link", { name: /Atölyede aç/ });
    expect(link).toHaveAttribute("href", `/workshop?draft=${ID}`);
  });

  it.each([
    ["/unknown-page", ID, "Aç"],
    ["https://evil.example/workshop", ID, "Aç"],
    ["//evil.example", ID, "Aç"],
    ["/workshop/../approvals", ID, "Aç"],
    ["/Workshop", ID, "Aç"],
    ["javascript:alert(1)", ID, "Aç"],
    ["/workshop", "not-a-uuid", "Aç"],
    ["/workshop", `${ID}&x=1`, "Aç"],
    ["/workshop", "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA", "Aç"],
    ["/workshop", ID, ""],
    ["/workshop", ID, "x".repeat(41)],
  ])("renders nothing for page %s id %s label %s", (page, draftId, label) => {
    const { container } = render(<HandoffCard handoff={{ page, draftId, label }} />);
    expect(container).toBeEmptyDOMElement();
    expect(validHandoff({ page, draftId, label })).toBeNull();
  });

  it("rejects non-string fields", () => {
    expect(validHandoff({ page: 1, draftId: ID, label: "x" })).toBeNull();
    expect(validHandoff({ page: "/workshop", draftId: null, label: "x" })).toBeNull();
    expect(validHandoff({ page: "/workshop", draftId: ID, label: {} })).toBeNull();
  });

  it("rebuilds the card from a stored web or node voice message only", () => {
    const message = (channel: string, intent = "handoff"): ChatMessageView =>
      ({
        id: "m1",
        role: "user",
        content: "bana bir saat tasarla",
        channel,
        intent,
        intentPayload: { route: "workshop.design", page: "/workshop", draft_id: ID, label: "Atölyede aç" },
      }) as unknown as ChatMessageView;
    expect(handoffFromMessage(message("web"))).toEqual({ page: "/workshop", draftId: ID, label: "Atölyede aç" });
    expect(handoffFromMessage(message("node_voice"))).not.toBeNull();
    expect(handoffFromMessage(message("cli"))).toBeNull();
    expect(handoffFromMessage(message("web", "chat"))).toBeNull();
  });
});
