import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { RENDERED_TOOL_NAMES, rendererFor } from "@/components/approvals/renderers";
import { channelSendRenderer } from "@/components/approvals/renderers/connector-write";
import { approvalRequest } from "@/components/approvals/test-fixtures";
import { writeSummary } from "@/components/deploys/test-fixtures";

// Phase 16 D7: the owner sees exactly what goes out -- the channel kind, the
// paired contact's name and the whole message -- before approving.
const MESSAGE = "Günaydın Ayşe,\ntoplantı 10:00'da.\n" + "uzun ".repeat(200);

function channelSendSummary() {
  return writeSummary({
    connector: "channels",
    connector_name: "Kanal mesajı",
    tool: "channel_send",
    tool_description: "Friday'in kendi başlattığı bir mesaj; yalnızca onaylarsan gider.",
    manifest_version: null,
    rows: [
      { label: "Kanal", value: "telegram" },
      { label: "Alıcı", value: "Ayşe" },
      { label: "Hesap", value: "kişisel değil (boş bağlam)" },
      { label: "Mesaj", value: MESSAGE },
      { label: "Uzunluk", value: `${MESSAGE.length} karakter` },
    ],
    arguments_json: JSON.stringify({ peer: "1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9", text: MESSAGE }),
  });
}

describe("channel_send renderer", () => {
  it("is the dedicated renderer for the gate", () => {
    expect(rendererFor("channel_send")).toBe(channelSendRenderer);
    expect(RENDERED_TOOL_NAMES).toContain("channel_send");
  });

  it("shows the kind, the contact and the whole message", () => {
    const request = approvalRequest({ tool_name: "channel_send", display_summary: channelSendSummary() });
    const { Summary } = rendererFor("channel_send");
    render(<Summary request={request} />);
    const card = screen.getByTestId("connector-write-summary");
    expect(card).toHaveTextContent("Kanal mesajı");
    expect(card).toHaveTextContent("telegram");
    expect(card).toHaveTextContent("Ayşe");
    expect(card).toHaveTextContent("kişisel değil (boş bağlam)");
    // The message is shown in full, never truncated.
    expect(card.textContent).toContain(MESSAGE);
  });

  it("says the message cannot be taken back", () => {
    const request = approvalRequest({ tool_name: "channel_send", display_summary: channelSendSummary() });
    expect(rendererFor("channel_send").consequence(request, "approve")).toContain("geri alınamaz");
    expect(rendererFor("channel_send").consequence(request, "reject")).toContain("hiçbir mesaj");
  });
});
