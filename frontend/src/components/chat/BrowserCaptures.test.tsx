import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { BrowserCaptures } from "@/components/chat/BrowserCaptures";
import { connectorSourceLabel } from "@/components/chat/badges";
import type { ApiConnectorRead } from "@/types/api";

const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const read = (attachments: unknown): ApiConnectorRead =>
  ({
    tool: "browser_screenshot",
    source: "browser",
    data_class: "firm",
    size: 0,
    truncated: false,
    attachments,
  }) as ApiConnectorRead;

describe("BrowserCaptures", () => {
  it("renders a screenshot from the BFF only", () => {
    render(<BrowserCaptures reads={[read([{ kind: "browser_capture", id: ID }])]} />);
    const img = screen.getByRole("img", { name: "Tarayıcı ekran görüntüsü" });
    expect(img.getAttribute("src")).toBe(`/api/connectors/browser/captures/${ID}`);
    expect(img.getAttribute("referrerpolicy")).toBe("no-referrer");
  });

  it("drops forged kinds and ids", () => {
    const { container } = render(
      <BrowserCaptures
        reads={[
          read([
            { kind: "browser_capture", id: "../../auth/logout" },
            { kind: "browser_capture", id: "https://evil.example/x.png" },
            { kind: "script", id: ID },
          ]),
        ]}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing for ordinary reads", () => {
    const { container } = render(<BrowserCaptures reads={[read(undefined)]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("labels the browser source", () => {
    expect(connectorSourceLabel({ source: "browser", tool: "browser_read" })).toBe("Tarayıcı");
  });
});
