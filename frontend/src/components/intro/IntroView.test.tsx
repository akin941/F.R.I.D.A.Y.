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

const LEADS: Partial<Record<IntroQuestionId, string>> = {
  address: "Bana hitap edilmesini istediğim ad:",
  style: "Tercih ettiğim yanıt tarzı:",
};

function row(id: IntroQuestionId, answer: Answer | null): ApiIntroQuestion {
  return {
    id,
    private_by_default: id === "people",
    every_chat_lead: LEADS[id] ?? null,
    answer,
  };
}

function intro(answers: Partial<Record<IntroQuestionId, Answer>> = {}): ApiIntro {
  return {
    workspace: "w1",
    waiting: Object.values(answers).filter((a) => a.status === "pending_approval").length,
    questions: IDS.map((id) => row(id, answers[id] ?? null)),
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

function preferences(content = "", version = content ? 1 : 0, sensitivity = "normal") {
  return { label: "preferences", content, version, sensitivity, char_budget: 1000 };
}

/** A small backend; `posts`, `puts` and `patches` hold what it was sent. */
function backend({
  state = intro(),
  schedules = [HEARTBEAT] as object[],
  block = preferences(),
  onPost,
  onPut,
  onGet,
  onPatch,
}: {
  state?: ApiIntro;
  schedules?: object[];
  onPost?: () => Response | undefined;
  onPut?: () => Response | undefined;
  onGet?: () => Response | undefined;
  block?: ReturnType<typeof preferences>;
  /** May change the block, as another tab would. */
  onPatch?: (change: (next: ReturnType<typeof preferences>) => void) => Response | undefined;
} = {}) {
  const patches: { content: string; base_version: number }[] = [];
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
      if (url === "/api/memory/core-blocks?workspace=w1") return json([block]);
      if (url === "/api/memory/core-blocks/preferences?workspace=w1") {
        expect(init.method).toBe("PATCH");
        patches.push(body);
        const refused = onPatch?.((next) => (block = next));
        if (refused) return refused;
        block = { ...block, content: body.content, version: block.version + 1 };
        return json(block);
      }
      const id = url.replace("/api/memory/intro/", "");
      expect(IDS).toContain(id);
      posts.push({ id, body });
      const refused = onPost?.();
      if (refused) return refused;
      return json({
        question: row(id as IntroQuestionId, pending(body.answer, body.sensitivity)),
        withdrawn: false,
        waiting: posts.length,
      });
    }),
  );
  return { posts, puts, patches };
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
    expect(button(copy.save)).toHaveAttribute("aria-disabled", "true");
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
    // In a new tab: leaving the page would lose the answer.
    const link = screen.getByRole("link", { name: `${copy.memoryPage} ${copy.newTab}` });
    expect(link).toHaveAttribute("href", "/memory?workspace=w1");
    expect(link).toHaveAttribute("target", "_blank");
    expect(await field("address")).toHaveValue("Kaptan");
  });

  it.each([false, true])(
    "does not pretend that an approved answer became private (withdrawn: %s)",
    async (withdrawn) => {
      const approved: Answer = { text: "Kaptan", sensitivity: "normal", status: "approved" };
      backend({
        state: intro({ address: approved }),
        onPost: () =>
          new Response(
            JSON.stringify({ question: row("address", approved), withdrawn, waiting: 0 }),
          ),
      });
      const user = userEvent.setup();
      renderWithClient(<IntroView />);
      await field("work");
      await user.click(button(copy.back));
      expect(screen.getByText(copy.approvedBefore)).toBeInTheDocument();
      await user.click(isPrivate());
      await user.click(button(copy.save));
      const notice = screen.getByRole("status");
      await waitFor(() => expect(notice).toHaveTextContent("hafızanda “Normal” olarak duruyor"));
      expect(notice.textContent!.includes(copy.withdrawn)).toBe(withdrawn);
      expect(await field("address")).toBeInTheDocument();
      expect(isPrivate()).not.toBeChecked();

      await user.click(button(copy.save));
      expect(await field("work")).toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent(copy.alreadyKnown);
      expect(screen.getByRole("status").textContent!.includes(copy.withdrawn)).toBe(withdrawn);
    },
  );

  it("does not cut a long answer short, but asks for a shorter one", async () => {
    const { posts } = backend();
    const user = userEvent.setup();
    renderWithClient(<IntroView />);
    const input = await field("address");
    fireEvent.change(input, { target: { value: "x".repeat(501) } });
    expect(input).toHaveValue("x".repeat(501));
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent(copy.tooLong(500));
    expect(button(copy.save)).toHaveAttribute("aria-disabled", "true");
    fireEvent.change(input, { target: { value: `${"x".repeat(499)}👋 ` } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(button(copy.save));
    await field("work");
    expect(posts).toHaveLength(1);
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

  it("become a proposal, leave the setting alone and wait for the owner to go on", async () => {
    const { posts, puts } = backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await pick("23:00", "08:00");
    // Nothing is saved yet, so nothing on the screen calls it a proposal.
    expect(screen.getByTestId("quiet-setting")).not.toHaveTextContent(/öneri/);
    await userEvent.click(button(copy.saveOnly));
    // The setting is still there to decide about.
    const goOn = await screen.findByRole("button", { name: copy.goOn });
    expect(goOn).toHaveFocus();
    expect(screen.getByText(new RegExp(copy.quietNext))).toHaveTextContent(copy.saved);
    expect(button("Ayarı 23:00–08:00 yap")).toBeEnabled();
    await userEvent.click(goOn);
    expect(await field("likes")).toBeInTheDocument();
    expect(posts).toEqual([
      { id: "quiet", body: { answer: "23:00–08:00", sensitivity: "normal" } },
    ]);
    expect(puts).toEqual([]);
  });

  it("keep the keyboard focus on the button while they are saved", async () => {
    let answer = () => {};
    const held = new Promise<void>((resolve) => (answer = resolve));
    const { posts } = backend({ state: until("quiet") });
    const respond = globalThis.fetch;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") await held;
      return respond(url, init);
    });
    renderWithClient(<IntroView />);
    await pick("23:00", "08:00");
    const save = button(copy.saveOnly);
    // A browser drops the focus as soon as a button is disabled; jsdom does not.
    const disabled = vi.fn();
    const observer = new MutationObserver(disabled);
    observer.observe(save, { attributeFilter: ["disabled"] });
    save.focus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(save).toHaveTextContent(copy.saving));
    expect(save).toHaveAttribute("aria-disabled", "true");
    await userEvent.keyboard("{Enter}"); // ignored
    answer();
    await waitFor(() => expect(save).toHaveTextContent(copy.goOn));
    expect(observer.takeRecords()).toEqual([]);
    expect(disabled).not.toHaveBeenCalled();
    observer.disconnect();
    expect(save).toHaveFocus();
    expect(save).toHaveAttribute("aria-disabled", "false");
    expect(posts).toHaveLength(1);
  });

  it("do not run on to the next question while Enter is held", async () => {
    const { posts } = backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await pick("23:00", "08:00");
    // A browser clicks the focused button for every repeat that is not
    // prevented; jsdom and user-event know nothing of `repeat`.
    const press = (repeat: boolean) => {
      const target = document.activeElement!;
      if (fireEvent.keyDown(target, { key: "Enter", repeat })) fireEvent.click(target);
    };
    const save = button(copy.saveOnly);
    save.focus();
    press(false);
    press(true);
    await waitFor(() => expect(save).toHaveTextContent(copy.goOn));
    for (let i = 0; i < 5; i++) press(true);
    expect(save).toHaveTextContent(copy.goOn);
    expect(save).toHaveFocus();
    expect(posts).toHaveLength(1);
    // Released and pressed again, it goes on.
    press(false);
    expect(await field("likes")).toHaveFocus();
    // In a text a held Enter still makes new lines.
    expect(fireEvent.keyDown(screen.getByLabelText(copy.questions.likes.question), { key: "Enter", repeat: true })).toBe(true);
  });

  it("have a save button that does not look pressable while it is not", async () => {
    backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await screen.findByLabelText(copy.from);
    const save = button(copy.saveOnly);
    expect(save).toHaveAttribute("aria-disabled", "true");
    expect(save).toHaveClass(
      "aria-disabled:hover:bg-primary",
      "aria-disabled:active:translate-y-0!",
    );
    // Either of these would cost the keyboard focus.
    expect(save).toBeEnabled();
    expect(save.className).not.toContain("aria-disabled:pointer-events-none");
    await userEvent.click(save);
    expect(save).toHaveFocus();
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
    const { posts } = backend({ state: until("quiet") });
    renderWithClient(<IntroView />);
    await pick("23:00", "23:00");
    expect(screen.getByRole("alert")).toHaveTextContent(copy.sameHours);
    expect(button(copy.saveOnly)).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(button(copy.saveOnly));
    expect(button(copy.saveOnly)).toBeInTheDocument();
    expect(posts).toEqual([]);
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

describe("the lines for every web conversation", () => {
  const words = copy.everyChat;
  // `people` is answered, so the page opens on the last screen.
  const done = (answers: Partial<Record<IntroQuestionId, Answer>>) =>
    intro({ ...answers, people: pending("Ece", "private") });
  const addName = `${words.add}: ${copy.questions.address.question}`;
  const LINE = "Bana hitap edilmesini istediğim ad: Kaptan";

  it("are shown word for word and added only on the click, once", async () => {
    const { patches } = backend({
      state: done({ address: pending("Kaptan"), likes: pending("Kahve") }),
      block: preferences("Çay severim.", 4),
    });
    renderWithClient(<IntroView />);
    const add = await screen.findByRole("button", { name: addName });
    const section = screen.getByTestId("every-chat");
    expect(within(section).getAllByRole("listitem")).toHaveLength(1);
    expect(section).toHaveTextContent(LINE);
    expect(section).toHaveTextContent("Telegram gibi kanallar bu bloğu kullanmaz");
    expect(patches).toEqual([]);
    await userEvent.click(add);
    expect(await screen.findByText("Her web sohbetine ekli:")).toBeInTheDocument();
    expect(patches).toEqual([{ content: `Çay severim.\n${LINE}`, base_version: 4 }]);
    expect(screen.queryByRole("button", { name: addName })).not.toBeInTheDocument();
  });

  it("replace their own earlier line, and say which", async () => {
    const { patches } = backend({
      state: done({ address: pending("Kaptan") }),
      block: preferences("Bana hitap edilmesini istediğim ad: Şef\nÇay severim."),
    });
    renderWithClient(<IntroView />);
    const add = await screen.findByRole("button", { name: addName });
    expect(screen.getByText("Bana hitap edilmesini istediğim ad: Şef")).toBeInTheDocument();
    await userEvent.click(add);
    await screen.findByText(words.added);
    expect(patches[0]!.content).toBe(`${LINE}\nÇay severim.`);
  });

  it("are not offered for a private answer, and an old line is pointed out", async () => {
    backend({
      state: done({ address: pending("Kaptan", "private"), style: pending("Kısa", "private") }),
      block: preferences(LINE),
    });
    renderWithClient(<IntroView />);
    expect(await screen.findByText(words.nowPrivate)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Her web sohbetine ekle/ })).toBeNull();
    expect(within(screen.getByTestId("every-chat")).getAllByRole("listitem")).toHaveLength(1);
  });

  it("are not offered at all when there is nothing to offer", async () => {
    backend({ state: done({ address: pending("Kaptan", "private") }) });
    renderWithClient(<IntroView />);
    await screen.findByTestId("intro-finish");
    await waitFor(() => expect(screen.queryByTestId("every-chat")).not.toBeInTheDocument());
  });

  it("say so when they do not fit", async () => {
    const { patches } = backend({
      state: done({ address: pending("Kaptan") }),
      block: preferences("x".repeat(990)),
    });
    renderWithClient(<IntroView />);
    expect(await screen.findByText(words.tooLong)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: addName })).toBeDisabled();
    expect(patches).toEqual([]);
  });

  it("are not written over a block that changed meanwhile", async () => {
    let first = true;
    const { patches } = backend({
      state: done({ address: pending("Kaptan") }),
      block: preferences("Eski", 1),
      onPatch: (change) => {
        if (!first) return undefined;
        first = false;
        change(preferences("Yeni", 2));
        return new Response(JSON.stringify({ code: "memory.core_block.stale_version" }), {
          status: 400,
        });
      },
    });
    renderWithClient(<IntroView />);
    await userEvent.click(await screen.findByRole("button", { name: addName }));
    expect(await screen.findByRole("alert")).toHaveTextContent(words.changed);
    await userEvent.click(screen.getByRole("button", { name: addName }));
    expect(await screen.findByText(words.added)).toBeInTheDocument();
    expect(patches).toEqual([
      { content: `Eski\n${LINE}`, base_version: 1 },
      { content: `Yeni\n${LINE}`, base_version: 2 },
    ]);
  });

  it("are not promised while the block is private", async () => {
    backend({
      state: done({ address: pending("Kaptan") }),
      block: preferences("Çay", 1, "private"),
    });
    renderWithClient(<IntroView />);
    expect(await screen.findByText(words.blockPrivate)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: addName })).not.toBeInTheDocument();
  });
});
