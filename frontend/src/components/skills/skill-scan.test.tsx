import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ScanFindings } from "@/components/skills/ScanFindings";
import { SkillDetailView } from "@/components/skills/SkillDetailView";
import { SkillsView } from "@/components/skills/SkillsView";
import { scanFromError, scanRuleLabel } from "@/lib/api/skills";

/** Phase 18 D2: the static scan on `/skills` -- verdict, findings, and the
 * "Uyarıları okudum" acknowledgement that enables Approve for a warn scan. */

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "w1", name: "Kişisel", type: "personal", role: "owner" } }),
}));

type Handler = () => Response;

function stub(routes: Record<string, Handler>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const raw = init?.body;
      calls.push({
        url,
        method: init?.method ?? "GET",
        body: typeof raw === "string" ? JSON.parse(raw) : raw ?? null,
      });
      const handler = routes[`${init?.method ?? "GET"} ${url}`];
      if (!handler) throw new Error(`unexpected ${url}`);
      return handler();
    }),
  );
  return calls;
}

const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
const SHA1 = "a".repeat(64);
const SHA2 = "b".repeat(64);

const WARN_SCAN = {
  id: "scan-2",
  verdict: "warn",
  scanner_version: 1,
  current: true,
  created_at: "2026-12-05T07:00:00Z",
  findings: [
    { rule: "sudo", severity: "warn", file: "SKILL.md", line: 6, excerpt: "sudo <b>make</b>" },
    { rule: "url", severity: "warn", file: "references/a.md", line: 2, excerpt: "docs.example.com" },
  ],
};

function version(n: number, decision: string, sha: string, scan: unknown) {
  return {
    id: `v${n}`,
    version: n,
    sha256: sha,
    decision,
    proposed_by: "owner",
    description: "d",
    created_at: "2026-12-05T07:00:00Z",
    decided_at: null,
    skill_id: "s1",
    front_matter: { name: "pr-yaz", description: "d" },
    body: `gövde ${n}`,
    references: {},
    text: `---\nname: "pr-yaz"\n---\ngövde ${n}\n`,
    provenance: {},
    scan,
  };
}

function detail(pendingScan: unknown, currentScan: unknown = { ...WARN_SCAN, id: "scan-1", verdict: "clean", findings: [] }) {
  const current = version(1, "approved", SHA1, currentScan);
  const pending = version(2, "pending", SHA2, pendingScan);
  return {
    id: "s1",
    workspace: "w1",
    name: "pr-yaz",
    status: "active",
    origin: "upload",
    use_count: 0,
    last_used_at: null,
    current_version: { ...current },
    pending_versions: 1,
    created_at: "2026-12-05T07:00:00Z",
    versions: [pending, current],
  };
}

afterEach(() => vi.unstubAllGlobals());

describe("ScanFindings", () => {
  it("lists file:line, the rule in Friday words and the excerpt as plain text", () => {
    render(<ScanFindings scan={WARN_SCAN as never} />);
    expect(screen.getByTestId("skill-scan-verdict")).toHaveTextContent("Tarama uyarıları var");
    expect(screen.getByText("SKILL.md:6")).toBeInTheDocument();
    expect(screen.getByText(/Yönetici yetkisi/)).toBeInTheDocument();
    // Escaped on render: the excerpt's markup is text, never an element.
    expect(screen.getByText("sudo <b>make</b>")).toBeInTheDocument();
    expect(document.querySelector("b")).toBeNull();
  });

  it("says when a version has not been scanned yet", () => {
    render(<ScanFindings scan={null} />);
    expect(screen.getByTestId("skill-scan")).toHaveTextContent("henüz taranmadı");
  });

  it("labels unknown rules by id", () => {
    expect(scanRuleLabel("exfiltration")).toBe("Veriyi dışarı gönderme");
    expect(scanRuleLabel("new_rule")).toBe("new_rule");
  });
});

describe("SkillDetailView scan", () => {
  it("needs the acknowledgement checkbox before approving a warn version, then sends the scan id", async () => {
    const calls = stub({
      "GET /api/skills/s1": json(detail(WARN_SCAN)),
      "POST /api/skills/versions/v2/approve": json(version(2, "approved", SHA2, WARN_SCAN)),
    });
    render(<SkillDetailView skillId="s1" />);
    const card = await screen.findByTestId("pending-version-2");
    expect(within(card).getByTestId("scan-2-verdict")).toHaveTextContent("Tarama uyarıları var");
    const approve = within(card).getByRole("button", { name: "Bu sürümü onayla" });
    expect(approve).toBeDisabled();
    await userEvent.click(within(card).getByLabelText("Uyarıları okudum"));
    expect(approve).toBeEnabled();
    await userEvent.click(approve);
    expect(await screen.findByText("Onaylandı.")).toBeInTheDocument();
    const call = calls.find((c) => c.url.endsWith("/approve"))!;
    expect(call.body).toEqual({ sha256: SHA2, acknowledged_scan: "scan-2" });
  });

  it("clears the acknowledgement when the scan changes (a re-scan under newer rules)", async () => {
    const rescanned = { ...WARN_SCAN, id: "scan-3", scanner_version: 2 };
    let loads = 0;
    const calls = stub({
      "GET /api/skills/s1": () => {
        loads += 1;
        return new Response(JSON.stringify(detail(loads === 1 ? WARN_SCAN : rescanned)), { status: 200 });
      },
      "POST /api/skills/versions/v2/approve": json(
        { detail: "x", code: "skill.scan_unacknowledged", version_id: "v2", scan_id: "scan-3", sha256: SHA2 },
        409,
      ),
    });
    render(<SkillDetailView skillId="s1" />);
    let card = await screen.findByTestId("pending-version-2");
    await userEvent.click(within(card).getByLabelText("Uyarıları okudum"));
    await userEvent.click(within(card).getByRole("button", { name: "Bu sürümü onayla" }));
    expect(await screen.findByText(/Uyarıları okuyup onaylamadan onaylanamaz/)).toBeInTheDocument();
    expect(calls.find((c) => c.url.endsWith("/approve"))!.body).toEqual({
      sha256: SHA2,
      acknowledged_scan: "scan-2",
    });
    // The page reloaded with the new scan: the box is clear, Approve is off.
    expect(loads).toBe(2);
    card = screen.getByTestId("pending-version-2");
    expect(within(card).getByLabelText("Uyarıları okudum")).not.toBeChecked();
    expect(within(card).getByRole("button", { name: "Bu sürümü onayla" })).toBeDisabled();
  });

  it("approves a clean version without an acknowledgement", async () => {
    const clean = { ...WARN_SCAN, verdict: "clean", findings: [] };
    const calls = stub({
      "GET /api/skills/s1": json(detail(clean)),
      "POST /api/skills/versions/v2/approve": json(version(2, "approved", SHA2, clean)),
    });
    render(<SkillDetailView skillId="s1" />);
    const card = await screen.findByTestId("pending-version-2");
    expect(within(card).queryByLabelText("Uyarıları okudum")).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Bu sürümü onayla" }));
    expect(await screen.findByText("Onaylandı.")).toBeInTheDocument();
    expect(calls.find((c) => c.url.endsWith("/approve"))!.body).toEqual({ sha256: SHA2 });
  });

  it("never offers Approve for a version the current rules find dangerous", async () => {
    const dangerous = {
      ...WARN_SCAN,
      verdict: "dangerous",
      findings: [{ rule: "pipe_to_shell", severity: "dangerous", file: "SKILL.md", line: 5, excerpt: "| sh" }],
    };
    stub({ "GET /api/skills/s1": json(detail(dangerous, dangerous)) });
    render(<SkillDetailView skillId="s1" />);
    const card = await screen.findByTestId("pending-version-2");
    expect(within(card).getByRole("button", { name: "Bu sürümü onayla" })).toBeDisabled();
    expect(screen.getByTestId("current-scan-blocked")).toHaveTextContent("kullanmıyor");
  });

  it("explains a warn edit (409) and the reload shows the new pending version", async () => {
    stub({
      "GET /api/skills/s1": json(detail(WARN_SCAN)),
      "POST /api/skills/versions/v2/edit-approve": json(
        { detail: "x", code: "skill.scan_unacknowledged", version_id: "v3", scan_id: "scan-3", sha256: SHA1 },
        409,
      ),
    });
    render(<SkillDetailView skillId="s1" />);
    const card = await screen.findByTestId("pending-version-2");
    await userEvent.click(within(card).getByRole("button", { name: "Düzenle" }));
    await userEvent.type(within(card).getByLabelText("Düzenlenmiş SKILL.md"), " ek");
    await userEvent.click(within(card).getByRole("button", { name: "Düzenlemeyi onayla" }));
    expect(await screen.findByText(/Uyarıları okuyup onaylamadan onaylanamaz/)).toBeInTheDocument();
  });
});

describe("SkillsView scan", () => {
  it("shows a dangerous upload's findings with the refusal", async () => {
    const body = {
      detail: "x",
      code: "skill.scan_dangerous",
      reason: "scan_dangerous",
      scan: {
        verdict: "dangerous",
        scanner_version: 1,
        findings: [
          { rule: "invisible_unicode", severity: "dangerous", file: "SKILL.md", line: 4, excerpt: "aU+E0041b" },
        ],
      },
    };
    stub({
      "GET /api/skills?workspace=w1": json({ workspace: "w1", limits: {}, skills: [] }),
      "POST /api/skills/upload?workspace=w1": json(body, 422),
    });
    render(<SkillsView />);
    await screen.findByTestId("skills-empty");
    const file = new File(["x"], "SKILL.md", { type: "text/markdown" });
    await userEvent.upload(screen.getByLabelText("SKILL.md ya da .zip"), file);
    await userEvent.click(screen.getByRole("button", { name: "Yükle" }));
    expect(await screen.findByText(/tehlikeli bir kalıp buldu/)).toBeInTheDocument();
    const scan = screen.getByTestId("last-scan");
    expect(scan).toHaveTextContent("Görünmeyen karakter");
    expect(scan).toHaveTextContent("aU+E0041b");
  });

  it("shows a stored upload's warnings", async () => {
    stub({
      "GET /api/skills?workspace=w1": json({ workspace: "w1", limits: {}, skills: [] }),
      "POST /api/skills/upload?workspace=w1": json(version(1, "pending", SHA1, WARN_SCAN), 201),
    });
    render(<SkillsView />);
    await screen.findByTestId("skills-empty");
    await userEvent.upload(screen.getByLabelText("SKILL.md ya da .zip"), new File(["x"], "SKILL.md"));
    await userEvent.click(screen.getByRole("button", { name: "Yükle" }));
    expect(await screen.findByTestId("last-scan")).toHaveTextContent("Tarama uyarıları var");
  });

  it("reads a scan only from a well-shaped error body", () => {
    expect(scanFromError(new Error("x"))).toBeNull();
    expect(scanFromError({ body: { scan: { verdict: "warn" } } })).toBeNull();
    expect(scanFromError({ body: { scan: { verdict: "warn", findings: [] } } })).toEqual({
      verdict: "warn",
      findings: [],
    });
  });
});
