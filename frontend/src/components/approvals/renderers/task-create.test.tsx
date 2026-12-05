import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { RENDERED_TOOL_NAMES, rendererFor } from "@/components/approvals/renderers";
import { taskCreateRenderer } from "@/components/approvals/renderers/task-create";
import { approvalRequest } from "@/components/approvals/test-fixtures";
import { tr } from "@/lib/i18n/tr";
import type { ApiTaskCreateDisplaySummary } from "@/types/api";

// Phase 17 D9: a task proposed over Friday's MCP endpoint. The owner reads
// the title and notes in full and sees who proposed it; deciding stays here.
function summary(overrides: Partial<ApiTaskCreateDisplaySummary> = {}): ApiTaskCreateDisplaySummary {
  return {
    kind: "task_create",
    tool: "task_create",
    tool_description: "Onaylarsan bu görev görev listene eklenir.",
    title: "<b>Write the MCP docs</b>",
    notes: "line one\nline two",
    source: "mcp",
    ...overrides,
  };
}

describe("task_create renderer", () => {
  it("is the dedicated renderer for the card", () => {
    expect(rendererFor("task_create")).toBe(taskCreateRenderer);
    expect(RENDERED_TOOL_NAMES).toContain("task_create");
    expect(taskCreateRenderer.title(approvalRequest({ tool_name: "task_create" }))).toBe(
      "Görev oluşturma onayı",
    );
  });

  it("shows the title and notes escaped, and who proposed it", () => {
    const request = approvalRequest({
      tool_name: "task_create",
      origin: "mcp",
      display_summary: summary(),
    });
    const { Summary } = rendererFor("task_create");
    const { container } = render(<Summary request={request} />);
    expect(screen.getByTestId("task-create-title").textContent).toBe("<b>Write the MCP docs</b>");
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByTestId("task-create-notes").textContent).toBe("line one\nline two");
    expect(screen.getByTestId("task-create-proposed-by")).toHaveTextContent("Claude Code önerdi");
  });

  it("copes with a missing summary", () => {
    const request = approvalRequest({ tool_name: "task_create", display_summary: null });
    const { Summary } = rendererFor("task_create");
    render(<Summary request={request} />);
    expect(screen.getByText(tr.approvals.noSummary)).toBeInTheDocument();
  });

  it("shows the created task after approval and never polls", () => {
    const request = approvalRequest({
      tool_name: "task_create",
      status: "approved",
      display_summary: summary(),
      execution: { status: "created", task_id: "t1" },
    });
    const { Execution } = rendererFor("task_create");
    render(<Execution request={request} />);
    expect(screen.getByTestId("task-create-execution")).toHaveTextContent("Görev oluşturuldu.");
    expect(screen.getByRole("link", { name: "Görevlere git" })).toHaveAttribute("href", "/tasks");
    expect(taskCreateRenderer.pollInterval(request)).toBeNull();
  });

  it("has a consequence sentence for both decisions", () => {
    const request = approvalRequest({ tool_name: "task_create" });
    expect(taskCreateRenderer.consequence(request, "approve")).toContain("görev listene");
    expect(taskCreateRenderer.consequence(request, "reject")).toContain("hiçbir görev");
  });

  it("labels the mcp origin and channel", () => {
    expect(tr.approvals.origin.mcp).toBe("Claude Code (MCP)");
    expect(tr.approvals.channel.mcp).toBe("MCP");
  });
});
