import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { RENDERED_TOOL_NAMES, rendererFor } from "@/components/approvals/renderers";
import { codeRunRenderer } from "@/components/approvals/renderers/code-run";
import { approvalRequest } from "@/components/approvals/test-fixtures";
import type { ApiCodeRunDisplaySummary, ApiCodeRunExecution } from "@/types/api";

// Phase 17 D8: the owner reads the whole program before approving; the
// result (exit code, output) is shown on the card only.
const CODE =
  "import json\n" + Array.from({ length: 400 }, (_, i) => `x${i} = ${i}`).join("\n") + "\nprint('<b>hi</b>')\n";

function summary(overrides: Partial<ApiCodeRunDisplaySummary> = {}): ApiCodeRunDisplaySummary {
  return {
    kind: "code_run",
    tool: "code_run",
    tool_description: "Bu Python kodunu bir kez çalıştırır.",
    language: "python",
    code: CODE,
    code_lines: CODE.split("\n").length,
    code_sha256: "c".repeat(64),
    input_json: '{"n": 1}',
    input_chars: 8,
    input_truncated: false,
    input_sha256: "i".repeat(64),
    arguments_sha256: "a".repeat(64),
    limits: { cpu_seconds: 10, wall_seconds: 15, memory_mb: 256, output_kb: 16, network: false },
    ...overrides,
  };
}

function execution(overrides: Partial<ApiCodeRunExecution> = {}): ApiCodeRunExecution {
  return {
    status: "succeeded",
    error_type: "",
    outcome: "done",
    exit_code: 0,
    stdout: "<b>hi</b>\n",
    stderr: "",
    stdout_truncated: false,
    stderr_truncated: false,
    duration_ms: 1234,
    started_at: "2026-12-05T10:00:00Z",
    finished_at: "2026-12-05T10:00:01Z",
    ...overrides,
  };
}

describe("code_run renderer", () => {
  it("is the dedicated renderer for the gate", () => {
    expect(rendererFor("code_run")).toBe(codeRunRenderer);
    expect(RENDERED_TOOL_NAMES).toContain("code_run");
  });

  it("shows the whole code, the input, the limits and the hashes", () => {
    const request = approvalRequest({ tool_name: "code_run", display_summary: summary() });
    const { Summary } = rendererFor("code_run");
    render(<Summary request={request} />);
    // Never truncated, and escaped (no markup is rendered).
    expect(screen.getByTestId("code-run-code").textContent).toBe(CODE);
    expect(screen.getByTestId("code-run-input").textContent).toBe('{"n": 1}');
    expect(screen.getByTestId("code-run-limits")).toHaveTextContent("Ağ yok");
    expect(screen.getByTestId("code-run-summary")).toHaveTextContent("c".repeat(64));
    expect(screen.queryByTestId("code-run-input-truncated")).toBeNull();
    // Long lines wrap: nothing of the code hides off to the right.
    const code = screen.getByTestId("code-run-code");
    expect(code.className).toContain("whitespace-pre-wrap");
    expect(code.className).toContain("break-all");
    expect(code.className).not.toMatch(/(^|\s)whitespace-pre(\s|$)/);
    // The line count is named above the code.
    expect(screen.getByText(`Çalıştırılacak kod (tamamı, ${CODE.split("\n").length} satır)`)).toBeInTheDocument();
  });

  it("says when the shown input is only the start of it", () => {
    const request = approvalRequest({
      tool_name: "code_run",
      display_summary: summary({ input_json: "[1,", input_chars: 9000, input_truncated: true }),
    });
    const { Summary } = rendererFor("code_run");
    render(<Summary request={request} />);
    expect(screen.getByTestId("code-run-input-truncated")).toHaveTextContent("9000");
  });

  it("says the code runs once on approve and never on reject", () => {
    const request = approvalRequest({ tool_name: "code_run", display_summary: summary() });
    expect(codeRunRenderer.consequence(request, "approve")).toContain("bir kez");
    expect(codeRunRenderer.consequence(request, "reject")).toContain("hiç çalıştırılmaz");
  });

  it("shows the outcome, exit code and output after the run", () => {
    const request = approvalRequest({
      tool_name: "code_run",
      status: "approved",
      display_summary: summary(),
      execution: execution({ stderr: "warn\n", stdout_truncated: true }),
    });
    const { Execution } = rendererFor("code_run");
    render(<Execution request={request} />);
    const line = screen.getByTestId("code-run-execution");
    expect(line).toHaveTextContent("Kod çalıştı");
    expect(line).toHaveTextContent("Çıkış kodu: 0");
    expect(screen.getByTestId("code-run-stdout").textContent).toBe("<b>hi</b>\n");
    expect(screen.getByTestId("code-run-stderr").textContent).toBe("warn\n");
    expect(screen.getByTestId("code-run-truncated")).toBeInTheDocument();
  });

  it("names a timeout and an unknown outcome", () => {
    const { Execution } = rendererFor("code_run");
    const timeout = approvalRequest({
      tool_name: "code_run",
      execution: execution({ status: "failed", outcome: "timeout", exit_code: null }),
    });
    const { unmount } = render(<Execution request={timeout} />);
    expect(screen.getByTestId("code-run-execution")).toHaveTextContent("Süre doldu");
    unmount();
    const lost = approvalRequest({
      tool_name: "code_run",
      execution: execution({
        status: "unknown_outcome",
        outcome: "worker_lost",
        exit_code: null,
        stdout: "",
        duration_ms: null,
      }),
    });
    render(<Execution request={lost} />);
    expect(screen.getByTestId("code-run-execution")).toHaveTextContent("sonuç bilinmiyor");
    expect(screen.queryByTestId("code-run-stdout")).toBeNull();
  });

  it("polls while the run is pending or running", () => {
    const running = approvalRequest({
      tool_name: "code_run",
      execution: execution({ status: "running", exit_code: null, stdout: "" }),
    });
    expect(codeRunRenderer.pollInterval(running)).not.toBeNull();
    const done = approvalRequest({ tool_name: "code_run", execution: execution() });
    expect(codeRunRenderer.pollInterval(done)).toBeNull();
  });
});
