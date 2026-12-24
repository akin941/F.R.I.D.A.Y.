import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { IntroView } from "@/components/intro/IntroView";
import { tr } from "@/lib/i18n/tr";
import { renderWithClient } from "@/test/render";
import type { ApiIntro, ApiIntroQuestion, IntroQuestionId } from "@/types/api";

const copy = tr.intro;
const IDS = Object.keys(copy.questions) as IntroQuestionId[];
type Answer = NonNullable<ApiIntroQuestion["answer"]>;

function pending(text: string, sensitivity: Answer["sensitivity"] = "normal"): Answer {
  return { text, sensitivity, status: "pending_approval" };
}

function intro(answers: Partial<Record<IntroQuestionId, Answer>> = {}): ApiIntro {
  return {
    workspace: "w1",
    waiting: Object.values(answers).filter((a) => a.status === "pending_approval").length,
    questions: IDS.map((id) => ({
      id,
      private_by_default: id === "people",
      answer: answers[id] ?? null,
    })),
  };
}

const HEARTBEAT = {
  id: "s1",
  kind: "heartbeat",
  enabled: true,
  interval_minutes: 30,
  quiet_start: "22:00:00",
  quiet_end: "07:00:00",
};

/** A small backend; `posts` and `puts` hold what it was sent. */
function backend({
  state = intro(),
  schedules = [HEARTBEAT] as object[],
  onPost,
  onPut,
  onGet,
}: {
  state?: ApiIntro;
  schedules?: object[];
  onPost?: () => Response | undefined;
  onPut?: () => Response | undefined;
  onGet?: () => Response | undefined;
} = {}) {
  const posts: { id: string; body: { answer: string; sensitivity: Answer["sensitivity"] } }[] = [];
  const puts: { url: string; body: Record<string, unknown> }[] = [];
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const body = init.body ? JSON.parse(init.body as string) : null;
      if (url === "/api/memory/intro") return onGet?.() ?? json(state);
      if (url === "/api/proactive/schedules?workspace=w1") {
        return json({ workspace: "w1", paused: false, schedules });
      }
      if (url.startsWith("/api/proactive/schedules/heartbeat") && init.method === "PUT") {
        puts.push({ url, body });
        return onPut?.() ?? json({ ...HEARTBEAT, ...body });
      }
      const id = url.replace("/api/memory/intro/", "");
      expect(IDS).toContain(id);
      posts.push({ id, body });
      const refused = onPost?.();
      if (refused) return refused;
      return json({
        question: { id, private_by_default: id === "people", answer: pending(body.answer, body.sensitivity) },
        waiting: posts.length,
      });
    }),
  );
  return { posts, puts };
}

const field = (id: IntroQuestionId) =>
  screen.findByRole("textbox", { name: copy.questions[id].question });
const button = (name: string) => screen.getByRole("button", { name });
const isPrivate = () => screen.getByRole("checkbox", { name: copy.keepPrivate });

/** Everything before `id` answered, so the page opens on it. */
function until(id: IntroQuestionId) {
  const before = IDS.slice(0, IDS.indexOf(id));
  return intro(Object.fromEntries(before.map((name) => [name, pending("x")])));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("IntroView", () => {
  it("asks one question at a time and says what happens to the answer", async () => {
    backend();
    renderWithClient(<IntroView />);
    expect(await field("address")).toBeInTheDocument();
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.getByText("Soru 1 / 10")).toBeInTheDocument();
    expect(screen.getByText(/sen onaylamadan Friday onu kullanmaz/)).toBeInTheDocument();
    expect(screen.getByText(copy.privacy)).toBeInTheDocument();
    expect(button(copy.save)).toBeDisabled();
    expect(screen.queryByRole("button", { name: copy.back })).not.toBeInTheDocument();
  });

  it("saves with the keyboard alone and moves on to the next field", async () => {
    const { posts } = backend();
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await user.click(await field("address"));
    await user.keyboard("  Kaptan ");
    await user.tab();
    expect(isPrivate()).toHaveFocus();
    await user.keyboard(" ");
    await user.tab();
    await user.keyboard("{Enter}");
    expect(await field("work")).toHaveFocus();
    expect(posts).toEqual([{ id: "address", body: { answer: "Kaptan", sensitivity: "private" } }]);
    expect(screen.getByRole("status")).toHaveTextContent(copy.saved);
    expect(isPrivate()).not.toBeChecked();
  });

  it("lets every question be skipped, sending nothing", async () => {
    const { posts } = backend();
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await field("address");
    for (const id of IDS) {
      expect(screen.getByTestId(`intro-${id}`)).toBeInTheDocument();
      await user.click(button(copy.skip));
    }
    const finish = screen.getByTestId("intro-finish");
    expect(within(finish).getByRole("heading")).toHaveFocus();
    expect(finish).toHaveTextContent(copy.finish.nothingWaits);
    expect(finish).toHaveTextContent(copy.finish.open(10));
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(posts).toEqual([]);
    await user.click(button(copy.finish.toOpen));
    expect(await field("address")).toBeInTheDocument();
  });

  it("continues after the last answered question", async () => {
    backend({ state: intro({ address: pending("Kaptan"), place: pending("İzmir") }) });
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    expect(await field("rhythm")).not.toHaveFocus();
    await user.click(button(copy.back));
    expect(await field("place")).toHaveValue("İzmir");
    expect(screen.getByText(copy.waitingBefore)).toBeInTheDocument();
  });

  it("starts the question about other people as private", async () => {
    const { posts } = backend({ state: until("people") });
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await user.type(await field("people"), "Ece, kardeşim");
    expect(isPrivate()).toBeChecked();
    await user.click(button(copy.save));
    await screen.findByTestId("intro-finish");
    expect(posts[0]!.body.sensitivity).toBe("private");
  });

  it("ends with the number of waiting answers and the place to approve them", async () => {
    backend({ state: intro({ address: pending("Kaptan"), people: pending("Ece", "private") }) });
    renderWithClient(<IntroView />);
    const finish = await screen.findByTestId("intro-finish");
    expect(finish).toHaveTextContent("2 yanıtın onayını bekliyor.");
    expect(within(finish).getByRole("link", { name: copy.finish.approve })).toHaveAttribute(
      "href",
      "/memory?workspace=w1",
    );
  });

  it("keeps the answer when saving fails, and saves it on the next try", async () => {
    const answers = [new Response("{}", { status: 500 })];
    const { posts } = backend({ onPost: () => answers.shift() });
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await user.type(await field("address"), "Kaptan");
    await user.click(isPrivate());
    await user.click(button(copy.save));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.saveFailed);
    expect(await field("address")).toHaveValue("Kaptan");
    expect(isPrivate()).toBeChecked();
    await user.click(button(copy.save));
    expect(await field("work")).toBeInTheDocument();
    expect(posts).toHaveLength(2);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps what was typed when going on without saving", async () => {
    backend();
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await user.type(await field("address"), "Kaptan");
    await user.click(button(copy.skip));
    await field("work");
    await user.click(button(copy.back));
    expect(await field("address")).toHaveValue("Kaptan");
  });

  it("explains an answer the owner turned down before", async () => {
    backend({
      onPost: () => new Response(JSON.stringify({ code: "memory.duplicate" }), { status: 400 }),
    });
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await user.type(await field("address"), "Kaptan");
    await user.click(button(copy.save));
    expect(await screen.findByText(new RegExp(copy.turnedDown))).toBeInTheDocument();
    expect(screen.getByRole("link", { name: copy.memoryPage })).toHaveAttribute(
      "href",
      "/memory?workspace=w1",
    );
    expect(await field("address")).toHaveValue("Kaptan");
  });

  it("does not pretend that an approved answer became private", async () => {
    const approved: Answer = { text: "Kaptan", sensitivity: "normal", status: "approved" };
    const state = intro({ address: approved });
    backend({
      state,
      onPost: () =>
        new Response(JSON.stringify({ question: state.questions[0], waiting: 0 }), { status: 200 }),
    });
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    await field("work");
    await user.click(button(copy.back));
    expect(screen.getByText(copy.approvedBefore)).toBeInTheDocument();
    await user.click(isPrivate());
    await user.click(button(copy.save));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent("hafızanda “Normal” olarak duruyor"),
    );
    expect(await field("address")).toBeInTheDocument();
    expect(isPrivate()).not.toBeChecked();

    await user.click(button(copy.save));
    expect(await field("work")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(copy.alreadyKnown);
  });

  it("shows a failed load with a retry that works", async () => {
    const answers = [new Response("{}", { status: 500 })];
    backend({ onGet: () => answers.shift() });
    renderWithClient(<IntroView />);
    expect(screen.getByRole("status")).toHaveTextContent(tr.common.loading);
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.loadFailed);
    await userEvent.click(button(tr.common.retry));
    expect(await field("address")).toBeInTheDocument();
  });
});

describe("the quiet hours", () => {
  async function pick(start: string, end: string) {
    fireEvent.change(await screen.findByLabelText(copy.from), { target: { value: start } });
    fireEvent.change(screen.getByLabelText(copy.to), { target: { value: end } });
  }

  it("become a proposal and leave the setting alone", async () => {
    const { posts, puts } = backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await pick("23:00", "08:00");
    await userEvent.click(button(copy.save));
    expect(await field("likes")).toBeInTheDocument();
    expect(posts).toEqual([
      { id: "quiet", body: { answer: "23:00–08:00", sensitivity: "normal" } },
    ]);
    expect(puts).toEqual([]);
  });

  it("change the setting only on its own button, after showing the current value", async () => {
    const { posts, puts } = backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    expect(await screen.findByText("Şu anki ayar: 22:00–07:00")).toBeInTheDocument();
    expect(button(copy.quietSetting.pickFirst)).toBeDisabled();
    await pick("23:00", "08:00");
    await userEvent.click(button("Ayarı 23:00–08:00 yap"));
    expect(await screen.findByText("Şu anki ayar: 23:00–08:00")).toBeInTheDocument();
    expect(screen.getByText(copy.quietSetting.saved)).toBeInTheDocument();
    expect(puts).toEqual([
      {
        url: "/api/proactive/schedules/heartbeat?workspace=w1",
        body: { enabled: true, quiet_start: "23:00", quiet_end: "08:00" },
      },
    ]);
    expect(posts).toEqual([]);
  });

  it("never switch the notifications on", async () => {
    const { puts } = backend({ state: until("quiet"), schedules: [] });
    renderWithClient(<IntroView />);
    expect(await screen.findByText(copy.quietSetting.none)).toBeInTheDocument();
    expect(screen.getByText(new RegExp("şu an kapalı"))).toBeInTheDocument();
    await pick("23:00", "08:00");
    await userEvent.click(button("Ayarı 23:00–08:00 yap"));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]!.body.enabled).toBe(false);
  });

  it("say so when the setting could not be changed", async () => {
    backend({ state: until("quiet"), onPut: () => new Response("{}", { status: 500 }) });
    renderWithClient(<IntroView />);
    await screen.findByText("Şu anki ayar: 22:00–07:00");
    await pick("23:00", "08:00");
    await userEvent.click(button("Ayarı 23:00–08:00 yap"));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.quietSetting.saveFailed);
    expect(screen.getByText("Şu anki ayar: 22:00–07:00")).toBeInTheDocument();
  });

  it("need two different times", async () => {
    backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await pick("23:00", "23:00");
    expect(screen.getByRole("alert")).toHaveTextContent(copy.sameHours);
    expect(button(copy.save)).toBeDisabled();
  });

  it("are filled in again from the earlier answer", async () => {
    backend({ state: intro({ quiet: pending("23:30–07:15") }) });
    renderWithClient(<IntroView />);
    await field("likes");
    await userEvent.click(button(copy.back));
    expect(await screen.findByLabelText(copy.from)).toHaveValue("23:30");
    expect(screen.getByLabelText(copy.to)).toHaveValue("07:15");
  });
});
