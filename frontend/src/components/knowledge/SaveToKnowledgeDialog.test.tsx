import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SaveToKnowledgeDialog } from "@/components/knowledge/SaveToKnowledgeDialog";
import { tr } from "@/lib/i18n/tr";

/** Phase 22 branch 5 (brief D9): what the dialog says and what it sends. */

const copy = tr.knowledge.save;
const ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

afterEach(() => vi.unstubAllGlobals());

function open(
  answer: () => Response | Promise<Response> = () => json({ document_id: "d1" }, 201),
  { label = "not.md", truncated = false, onSaved }: { label?: string; truncated?: boolean; onSaved?: () => void } = {},
) {
  const bodies: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      expect(url).toBe(`/api/attachments/${ID}/to-knowledge?workspace=w1`);
      bodies.push(JSON.parse(init.body as string));
      return answer();
    }),
  );
  const onClose = vi.fn();
  render(
    <SaveToKnowledgeDialog
      workspaceId="w1"
      source={{ id: ID, label, truncated }}
      onSaved={onSaved}
      onClose={onClose}
    />,
  );
  return { bodies, onClose, dialog: screen.getByRole("dialog", { name: copy.title }) };
}

const title = () => screen.getByLabelText(copy.titleLabel);
const radio = (name: "Özel" | "Normal") => screen.getByRole("radio", { name });
const confirmBox = () => screen.getByRole("checkbox", { name: copy.confirmCloud });
const submit = () => userEvent.click(screen.getByRole("button", { name: copy.submit }));

describe("SaveToKnowledgeDialog", () => {
  it("says what is stored, what private means, and that nothing is cleaned", () => {
    const { dialog } = open(undefined, { truncated: true });
    expect(radio("Özel")).toBeChecked();
    expect(radio("Özel")).toHaveAccessibleDescription(
      "Saklanır, ama yanıtlarda kullanılmaz ve modellere gönderilmez.",
    );
    expect(radio("Normal")).toHaveAccessibleDescription(
      "Yanıtlarda kullanılabilir. Metni bulut modellerine gidebilir.",
    );
    expect(dialog).toHaveTextContent("Metin olduğu gibi saklanır; parola ve anahtar temizlenmez.");
    expect(dialog).toHaveTextContent("Eki silmek bu kopyayı silmez.");
    expect(dialog).toHaveTextContent(copy.truncated);
    expect(title()).toHaveValue("not.md");
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("says nothing about a missing end when the text is whole", () => {
    expect(open().dialog).not.toHaveTextContent(copy.truncated);
  });

  it("sends nothing for 'Normal' until the cloud is confirmed too", async () => {
    const { bodies } = open();
    await userEvent.click(radio("Normal"));
    expect(confirmBox()).not.toBeChecked();
    await submit();
    expect(screen.getByRole("alert")).toHaveTextContent(copy.confirmRequired);
    expect(confirmBox()).toHaveFocus();
    expect(bodies).toEqual([]);
    await userEvent.click(confirmBox());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await submit();
    expect(bodies).toEqual([{ title: "not.md", sensitivity: "normal", confirm_cloud: true }]);
  });

  it("forgets the confirmation when the choice changes", async () => {
    const { bodies } = open();
    await userEvent.click(radio("Normal"));
    await userEvent.click(confirmBox());
    await userEvent.click(radio("Özel"));
    await userEvent.click(radio("Normal"));
    expect(confirmBox()).not.toBeChecked();
    await userEvent.click(confirmBox());
    await userEvent.click(radio("Özel"));
    await submit();
    expect(bodies).toEqual([{ title: "not.md", sensitivity: "private", confirm_cloud: false }]);
  });

  it("wants a title; a hostile file name stays text", async () => {
    const { bodies, dialog } = open(undefined, { label: "<img src=x onerror=alert(1)>.txt" });
    expect(dialog.querySelector("img")).toBeNull();
    expect(dialog).toHaveTextContent("<img src=x onerror=alert(1)>.txt");
    await userEvent.clear(title());
    await userEvent.type(title(), "  ");
    await submit();
    expect(screen.getByRole("alert")).toHaveTextContent(copy.titleRequired);
    await userEvent.type(title(), "Kombi ");
    await submit();
    expect(bodies).toEqual([{ title: "Kombi", sensitivity: "private", confirm_cloud: false }]);
  });

  it("says it was saved, with a way to the document", async () => {
    const { dialog, onClose } = open();
    await submit();
    expect(await within(dialog).findByRole("link", { name: copy.open })).toHaveAttribute(
      "href",
      "/knowledge?document=d1",
    );
    expect(within(dialog).getByRole("status")).toHaveTextContent(copy.saved);
    expect(screen.queryByRole("button", { name: copy.submit })).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("hands over to the caller instead when it wants that", async () => {
    const onSaved = vi.fn();
    open(undefined, { onSaved });
    await submit();
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(copy.open)).not.toBeInTheDocument();
  });

  it.each([
    [400, { code: "knowledge.duplicate" }, "Aynı içerik bu çalışma alanında zaten var."],
    [404, { code: "attachment_not_found" }, "Bu ek bulunamadı"],
    [400, { code: "attachment_not_a_document" }, "yalnızca belge eklenebilir"],
    [409, { code: "attachment_cloud_confirm_required" }, "onaylamadan bu seçimle kaydedilemez"],
    [400, { title: ["English"], code: "invalid" }, copy.failed],
  ])("a %i keeps the dialog and what was typed: %j", async (status, body, message) => {
    const { onClose } = open(() => json(body, status));
    await userEvent.type(title(), " 2026");
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(title()).toHaveValue("not.md 2026");
    expect(screen.getByRole("button", { name: copy.submit })).toBeEnabled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("sends once, and cannot be closed while it saves", async () => {
    let answer!: (response: Response) => void;
    const { bodies, onClose, dialog } = open(() => new Promise((resolve) => (answer = resolve)));
    const form = dialog.querySelector("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await userEvent.keyboard("{Escape}");
    expect(bodies).toHaveLength(1);
    expect(onClose).not.toHaveBeenCalled();
    answer(json({ document_id: "d1" }, 201));
    await screen.findByText(new RegExp(copy.saved));
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("has no axe violations with every part shown", async () => {
    const { dialog } = open(undefined, { truncated: true });
    await userEvent.click(radio("Normal"));
    await submit();
    const results = await axe.run(dialog, { rules: { "color-contrast": { enabled: false } } });
    expect(results.violations.map((violation) => violation.id)).toEqual([]);
  });
});
