import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { RENDERED_TOOL_NAMES, rendererFor } from "@/components/approvals/renderers";
import { browserActRenderer } from "@/components/approvals/renderers/browser-act";
import { approvalRequest } from "@/components/approvals/test-fixtures";
import type { ApiBrowserActDisplaySummary, ApiBrowserActExecution } from "@/types/api";

// Phase 17 D5: the owner sees every step of the browser run, in order, with
// the value in full, before approving; afterwards a closed outcome and the
// final page's screenshot -- never page text.
const VALUE = "Merhaba,\nsiparişim gelmedi. " + "uzun ".repeat(200);
const CAPTURE = "0f8fad5b-d9cb-469f-a165-70867728950e";

function summary(overrides: Partial<ApiBrowserActDisplaySummary> = {}): ApiBrowserActDisplaySummary {
  return {
    kind: "browser_act",
    tool: "browser_act",
    tool_description: "Friday'in kendi tarayıcısında adımları bir kez yapar.",
    start_url: "https://example.org/form",
    host: "example.org",
    hosts: ["example.org"],
    steps: [
      {
        index: 1,
        action: "fill",
        summary: `“#message” alanına şunu yaz: ${VALUE}`,
        selector: "#message",
        value: VALUE,
        url: "",
      },
      {
        index: 2,
        action: "click",
        summary: "“role=button[name=\"Gönder\"]” öğesine tıkla",
        selector: 'role=button[name="Gönder"]',
        value: "",
        url: "",
      },
    ],
    arguments_json: '{"start_url":"https://example.org/form","steps":[]}',
    arguments_sha256: "a".repeat(64),
    ...overrides,
  };
}

function execution(overrides: Partial<ApiBrowserActExecution> = {}): ApiBrowserActExecution {
  return {
    status: "succeeded",
    error_type: "",
    outcome: "done",
    steps_done: 2,
    steps_total: 2,
    capture_id: CAPTURE,
    started_at: "2026-12-05T10:00:00Z",
    finished_at: "2026-12-05T10:00:09Z",
    ...overrides,
  };
}

describe("browser_act renderer", () => {
  it("is the dedicated renderer for the gate", () => {
    expect(rendererFor("browser_act")).toBe(browserActRenderer);
    expect(RENDERED_TOOL_NAMES).toContain("browser_act");
  });

  it("shows every step in order with the value in full", () => {
    const request = approvalRequest({ tool_name: "browser_act", display_summary: summary() });
    const { Summary } = rendererFor("browser_act");
    render(<Summary request={request} />);
    const card = screen.getByTestId("browser-act-summary");
    expect(card).toHaveTextContent("https://example.org/form");
    const items = screen.getByTestId("browser-act-steps").querySelectorAll("li");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Yaz");
    expect(items[1]).toHaveTextContent('role=button[name="Gönder"]');
    // Never truncated.
    expect(screen.getByTestId("browser-act-value").textContent).toBe(VALUE);
  });

  it("says nothing is done on reject and the run may not be undone on approve", () => {
    const request = approvalRequest({ tool_name: "browser_act", display_summary: summary() });
    expect(browserActRenderer.consequence(request, "approve")).toContain("bir kez");
    expect(browserActRenderer.consequence(request, "reject")).toContain("hiçbir şey");
  });

  it("shows the closed outcome, the progress and the final page's screenshot", () => {
    const request = approvalRequest({
      tool_name: "browser_act",
      status: "approved",
      display_summary: summary(),
      execution: execution(),
    });
    const { Execution } = rendererFor("browser_act");
    render(<Execution request={request} />);
    const line = screen.getByTestId("browser-act-execution");
    expect(line).toHaveTextContent("Bütün adımlar yapıldı");
    expect(line).toHaveTextContent("2/2 adım yapıldı");
    expect(screen.getByTestId("browser-act-capture")).toHaveAttribute(
      "src",
      `/api/connectors/browser/captures/${CAPTURE}`,
    );
  });

  it("names a refusal and shows no image for a malformed capture id", () => {
    const request = approvalRequest({
      tool_name: "browser_act",
      status: "approved",
      execution: execution({
        status: "failed",
        outcome: "credential_field",
        error_type: "credential_field",
        steps_done: 1,
        capture_id: "../../etc/passwd",
      }),
    });
    const { Execution } = rendererFor("browser_act");
    render(<Execution request={request} />);
    expect(screen.getByTestId("browser-act-execution")).toHaveTextContent("Friday bunu doldurmaz");
    expect(screen.queryByTestId("browser-act-capture")).toBeNull();
    // Steps that ran before the refusal are named prominently.
    expect(screen.getByTestId("browser-act-partial")).toHaveTextContent("2 adımdan 1 tanesi yapıldı");
  });

  it("says when no step ran and when the outcome is unknown", () => {
    const start = approvalRequest({
      tool_name: "browser_act",
      execution: execution({ status: "failed", outcome: "start_failed", steps_done: 0, capture_id: null }),
    });
    const { Execution } = rendererFor("browser_act");
    const { unmount } = render(<Execution request={start} />);
    expect(screen.getByTestId("browser-act-execution")).toHaveTextContent("hiçbir adım yapılmadı");
    expect(screen.queryByTestId("browser-act-partial")).toBeNull();
    unmount();
    const lost = approvalRequest({
      tool_name: "browser_act",
      execution: execution({ status: "unknown_outcome", outcome: "navigation_failed", steps_done: 1, capture_id: null }),
    });
    render(<Execution request={lost} />);
    expect(screen.getByTestId("browser-act-execution")).toHaveTextContent("sonuç bilinmiyor");
  });

  it("polls while the run is pending or running", () => {
    const running = approvalRequest({ tool_name: "browser_act", execution: execution({ status: "running" }) });
    expect(browserActRenderer.pollInterval(running)).not.toBeNull();
    const done = approvalRequest({ tool_name: "browser_act", execution: execution() });
    expect(browserActRenderer.pollInterval(done)).toBeNull();
  });
});
