import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { RENDERED_TOOL_NAMES, rendererFor } from "@/components/approvals/renderers";
import { imageGenerateRenderer } from "@/components/approvals/renderers/image-generate";
import { purgeTrashRenderer } from "@/components/approvals/renderers/purge-trash";
import { approvalRequest } from "@/components/approvals/test-fixtures";
import type { ApiImageGenerateDisplaySummary, ApiImageGenerateExecution } from "@/types/api";

// Phase 19 D7: the owner reads the exact prompt, size, where it runs and
// the estimate before approving; the image shows on the card only.
const IMAGE_ID = "33333333-3333-3333-3333-333333333333";
const PROMPT = "  Bir kedi,\n  <b>ay ışığında</b>  ";

function summary(overrides: Partial<ApiImageGenerateDisplaySummary> = {}): ApiImageGenerateDisplaySummary {
  return {
    kind: "image_generate",
    tool: "image_generate",
    tool_description: "Bu tariften bir görsel üretir.",
    prompt: PROMPT,
    prompt_chars: PROMPT.length,
    size: "1024x1024",
    provider_class: "local",
    provider_class_label: "Yalnızca yerel",
    candidates: ["image-local"],
    estimated_cost_usd: "0.000000",
    budget: {
      monthly_limit_usd: "3.00",
      daily_limit_usd: "0.50",
      spent_month_usd: "0.75",
      left_month_usd: "2.250000",
    },
    storage: { used_bytes: 1024, max_bytes: 536_870_912 },
    ...overrides,
  };
}

function execution(overrides: Partial<ApiImageGenerateExecution> = {}): ApiImageGenerateExecution {
  return {
    status: "succeeded",
    outcome: "done",
    error_type: "",
    image_id: IMAGE_ID,
    width: 1024,
    height: 1024,
    content_type: "image/png",
    provider: "image-local",
    cost: "0.000000",
    ...overrides,
  };
}

describe("image_generate renderer", () => {
  it("is the dedicated renderer for the gate", () => {
    expect(rendererFor("image_generate")).toBe(imageGenerateRenderer);
    expect(RENDERED_TOOL_NAMES).toContain("image_generate");
  });

  it("shows the exact prompt as plain text, the size, the class, the estimate and the budget", () => {
    const request = approvalRequest({ tool_name: "image_generate", display_summary: summary() });
    const { Summary } = rendererFor("image_generate");
    const { container } = render(<Summary request={request} />);
    const prompt = screen.getByTestId("image-generate-prompt");
    expect(prompt.textContent).toBe(PROMPT);
    expect(prompt.className).toContain("whitespace-pre-wrap");
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText("1024x1024")).toBeInTheDocument();
    expect(screen.getByText("Yalnızca yerel")).toBeInTheDocument();
    expect(screen.getByText("image-local")).toBeInTheDocument();
    expect(screen.getByTestId("image-generate-estimate")).toHaveTextContent("$0.00");
    expect(screen.getByTestId("image-generate-budget")).toHaveTextContent("$2.25");
  });

  // Phase 7b D10: the reference picture, from the owner-only BFF route.
  const REF_ID = "44444444-4444-4444-4444-444444444444";

  it("shows the reference picture from the BFF route with text-only labels", () => {
    const request = approvalRequest({
      tool_name: "image_generate",
      display_summary: summary({
        reference_image_id: REF_ID,
        reference_image: {
          id: REF_ID,
          available: true,
          content_type: "image/png",
          width: 1024,
          height: 768,
          size: 2048,
        },
      }),
    });
    const { Summary } = rendererFor("image_generate");
    const { container } = render(<Summary request={request} />);
    const img = screen.getByTestId("image-generate-reference-image");
    expect(img).toHaveAttribute("src", `/api/media/references/${REF_ID}`);
    expect(img).toHaveAttribute("alt", "Bu kartın referans görseli");
    expect(img).toHaveAttribute("referrerpolicy", "no-referrer");
    expect(screen.getByText("Referans görsel")).toBeInTheDocument();
    expect(screen.getByText(/1024×768/)).toBeInTheDocument();
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(container.querySelector("a")).toBeNull();
  });

  it("never renders a reference image for a malformed id or a gone reference", () => {
    const { Summary } = rendererFor("image_generate");
    const { container, unmount } = render(
      <Summary
        request={approvalRequest({
          tool_name: "image_generate",
          display_summary: summary({
            reference_image: {
              id: "../auth/x",
              available: true,
              content_type: "image/png",
              width: 64,
              height: 64,
              size: 10,
            },
          }),
        })}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    unmount();
    render(
      <Summary
        request={approvalRequest({
          tool_name: "image_generate",
          display_summary: summary({
            reference_image_id: REF_ID,
            reference_image: {
              id: REF_ID,
              available: false,
              content_type: "",
              width: null,
              height: null,
              size: null,
            },
          }),
        })}
      />,
    );
    expect(screen.queryByTestId("image-generate-reference-image")).toBeNull();
    expect(screen.getByTestId("image-generate-reference-gone")).toHaveTextContent("Referans görsel artık yok");
  });

  it("a card without a reference shows no reference block", () => {
    const { Summary } = rendererFor("image_generate");
    const { container } = render(
      <Summary request={approvalRequest({ tool_name: "image_generate", display_summary: summary() })} />,
    );
    expect(screen.queryByTestId("image-generate-reference")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
  });

  it("says when no budget is set", () => {
    const request = approvalRequest({
      tool_name: "image_generate",
      display_summary: summary({
        budget: { monthly_limit_usd: null, daily_limit_usd: null, spent_month_usd: "0", left_month_usd: null },
      }),
    });
    const { Summary } = rendererFor("image_generate");
    render(<Summary request={request} />);
    expect(screen.getByTestId("image-generate-budget")).toHaveTextContent("Bütçe tanımlı değil");
  });

  it("pending: polls, shows the status and no image", () => {
    const request = approvalRequest({
      tool_name: "image_generate",
      status: "approved",
      execution: execution({ status: "pending", outcome: "", image_id: null }),
    });
    const { Execution } = rendererFor("image_generate");
    render(<Execution request={request} />);
    expect(screen.getByText("Üretilmesi bekleniyor")).toBeInTheDocument();
    expect(screen.queryByTestId("image-generate-image")).toBeNull();
    expect(imageGenerateRenderer.pollInterval(request)).not.toBeNull();
  });

  it("succeeded: shows the image through the BFF with a link to /media", () => {
    const request = approvalRequest({
      tool_name: "image_generate",
      status: "approved",
      execution: execution(),
    });
    const { Execution } = rendererFor("image_generate");
    render(<Execution request={request} />);
    expect(screen.getByTestId("image-generate-image")).toHaveAttribute("src", `/api/media/images/${IMAGE_ID}`);
    expect(screen.getByRole("link", { name: "Görsellere git" })).toHaveAttribute("href", "/media");
    expect(screen.getByText("Görsel üretildi")).toBeInTheDocument();
    expect(imageGenerateRenderer.pollInterval(request)).toBeNull();
  });

  it("never renders an image for a malformed id or a failed run", () => {
    const { Execution } = rendererFor("image_generate");
    const { unmount } = render(
      <Execution
        request={approvalRequest({
          tool_name: "image_generate",
          execution: execution({ image_id: "../auth/x" }),
        })}
      />,
    );
    expect(screen.queryByTestId("image-generate-image")).toBeNull();
    unmount();
    render(
      <Execution
        request={approvalRequest({
          tool_name: "image_generate",
          execution: execution({ status: "failed", outcome: "budget_exceeded" }),
        })}
      />,
    );
    expect(screen.queryByTestId("image-generate-image")).toBeNull();
    expect(screen.getByText("Görsel bütçesi doldu — üretilmedi")).toBeInTheDocument();
  });

  it("purge_trash names the images it would delete", () => {
    const request = approvalRequest({
      tool_name: "purge_trash",
      display_summary: {
        kind: "purge_trash",
        task_count: 0,
        document_count: 0,
        image_count: 2,
        titles: ["Bir kedi"],
      },
    });
    render(<purgeTrashRenderer.Summary request={request} />);
    expect(screen.getByText(/2 görsel/)).toBeInTheDocument();
    expect(screen.getByText("+1 daha")).toBeInTheDocument();
  });
});
