"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { completeHours, joinHours, splitHours } from "@/components/intro/hours";
import { QuietHoursSetting } from "@/components/intro/QuietHoursSetting";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { useIntro, useSaveIntroAnswer } from "@/lib/query/intro";
import { cn } from "@/lib/utils";
import type { ApiIntro, ApiIntroQuestion, IntroQuestionId } from "@/types/api";

const copy = tr.intro;

/** The backend's `memory.intro.ANSWER_MAX_CHARS`. */
export const ANSWER_MAX_CHARS = 500;

interface Draft {
  text: string;
  isPrivate: boolean;
}

function startingDraft({ answer, private_by_default }: ApiIntroQuestion): Draft {
  return {
    text: answer?.text ?? "",
    isPrivate: answer ? answer.sensitivity === "private" : private_by_default,
  };
}

/** The question after the last answered one; the length when that was the last. */
function resumeAt(questions: ApiIntroQuestion[]): number {
  return questions.findLastIndex((question) => question.answer !== null) + 1;
}

function memoryHref(workspaceId: string) {
  return `/memory?workspace=${encodeURIComponent(workspaceId)}`;
}

function MemoryLink({ workspaceId }: { workspaceId: string }) {
  return (
    <Link href={memoryHref(workspaceId)} className="underline underline-offset-2">
      {copy.memoryPage}
    </Link>
  );
}

function AnswerField({
  id,
  text,
  readOnly,
  onChange,
}: {
  id: IntroQuestionId;
  text: string;
  readOnly: boolean;
  onChange: (text: string) => void;
}) {
  const { question, hint } = copy.questions[id];
  if (id === "quiet") {
    const { start, end } = splitHours(text);
    return (
      <fieldset className="flex flex-col gap-3" aria-describedby="intro-hint">
        <legend className="mb-1">
          <h2 className="text-lg font-medium">{question}</h2>
        </legend>
        <p id="intro-hint" className="text-sm text-muted-foreground">
          {hint}
        </p>
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-2">
            <Label htmlFor="intro-answer">{copy.from}</Label>
            <Input
              id="intro-answer"
              type="time"
              className="w-32"
              value={start}
              readOnly={readOnly}
              onChange={(event) => onChange(joinHours(event.target.value, end))}
            />
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="intro-answer-end">{copy.to}</Label>
            <Input
              id="intro-answer-end"
              type="time"
              className="w-32"
              value={end}
              readOnly={readOnly}
              onChange={(event) => onChange(joinHours(start, event.target.value))}
            />
          </div>
        </div>
        {start && start === end ? (
          <p role="alert" className="text-sm text-danger">
            {copy.sameHours}
          </p>
        ) : null}
      </fieldset>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <h2>
        <Label htmlFor="intro-answer" className="text-lg leading-snug">
          {question}
        </Label>
      </h2>
      <p id="intro-hint" className="text-sm text-muted-foreground">
        {hint}
      </p>
      <Textarea
        id="intro-answer"
        aria-describedby="intro-hint"
        value={text}
        maxLength={ANSWER_MAX_CHARS}
        readOnly={readOnly}
        onChange={(event) => onChange(event.target.value)}
      />
      <p className="text-xs text-muted-foreground tabular-nums">
        {copy.length(text.length, ANSWER_MAX_CHARS)}
      </p>
    </div>
  );
}

function Finish({
  intro,
  onOpen,
  onRestart,
}: {
  intro: ApiIntro;
  onOpen: () => void;
  onRestart: () => void;
}) {
  const open = intro.questions.filter((question) => !question.answer).length;
  return (
    <section
      className="flex flex-col gap-4 rounded-lg border bg-card p-4 text-card-foreground"
      data-testid="intro-finish"
    >
      <h2 id="intro-answer" tabIndex={-1} className="text-lg font-medium outline-none">
        {copy.finish.title}
      </h2>
      <p className="text-sm">
        {intro.waiting > 0 ? copy.finish.waiting(intro.waiting) : copy.finish.nothingWaits}
      </p>
      {intro.waiting > 0 ? (
        <div>
          <Button asChild>
            <Link href={memoryHref(intro.workspace)}>{copy.finish.approve}</Link>
          </Button>
        </div>
      ) : null}
      {open > 0 ? <p className="text-sm text-muted-foreground">{copy.finish.open(open)}</p> : null}
      <div className="flex flex-wrap gap-2">
        {open > 0 ? (
          <Button type="button" variant="outline" onClick={onOpen}>
            {copy.finish.toOpen}
          </Button>
        ) : null}
        <Button type="button" variant="ghost" onClick={onRestart}>
          {copy.finish.restart}
        </Button>
      </div>
    </section>
  );
}

function IntroFlow({ intro }: { intro: ApiIntro }) {
  const { questions, workspace } = intro;
  const [step, setStep] = useState(() => resumeAt(questions));
  // What was typed and not saved, per question: a failed save, "Geri" and
  // "Geç" keep it.
  const [drafts, setDrafts] = useState<Partial<Record<IntroQuestionId, Draft>>>({});
  const [notice, setNotice] = useState<React.ReactNode>(null);
  const save = useSaveIntroAnswer();
  const container = useRef<HTMLDivElement>(null);
  const moved = useRef(false);

  useEffect(() => {
    // Not on arrival; only when the owner's own action changed the question.
    if (moved.current) container.current?.querySelector<HTMLElement>("#intro-answer")?.focus();
  }, [step]);

  function go(next: number, words: React.ReactNode = null) {
    moved.current = true;
    save.reset();
    setNotice(words);
    setStep(next);
  }

  const question = questions[step];
  const draft = question ? (drafts[question.id] ?? startingDraft(question)) : null;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!question || !draft || save.isPending) return;
    const { id } = question;
    const sensitivity = draft.isPrivate ? "private" : "normal";
    setNotice(null);
    let saved;
    try {
      saved = await save.mutateAsync({ id, answer: draft.text.trim(), sensitivity });
    } catch {
      return; // `save.error` is shown and the draft stays.
    }
    setDrafts((old) => ({ ...old, [id]: undefined }));
    const { answer } = saved.question;
    if (answer?.status !== "approved") return go(step + 1, copy.saved);
    if (answer.sensitivity === sensitivity) return go(step + 1, copy.alreadyKnown);
    // Approved earlier with the other privacy: nothing changed, so say so here.
    save.reset();
    setNotice(
      <>
        {copy.keptAs(tr.memory.sensitivity[answer.sensitivity])}{" "}
        <MemoryLink workspaceId={workspace} />
      </>,
    );
  }

  const ready =
    question && draft && (question.id === "quiet" ? completeHours(draft.text) : draft.text.trim());
  const duplicate = save.error instanceof ApiError && save.error.code === "memory.duplicate";

  return (
    <div ref={container} className="flex max-w-2xl flex-col gap-4">
      <p role="status" className={cn("text-sm", !notice && "sr-only")}>
        {notice}
      </p>
      {question && draft ? (
        <form
          key={question.id}
          onSubmit={(event) => void submit(event)}
          className="flex flex-col gap-4 rounded-lg border bg-card p-4 text-card-foreground"
          data-testid={`intro-${question.id}`}
        >
          <p className="text-sm text-muted-foreground">
            {copy.progress(step + 1, questions.length)}
          </p>
          <AnswerField
            id={question.id}
            text={draft.text}
            readOnly={save.isPending}
            onChange={(text) => setDrafts({ ...drafts, [question.id]: { ...draft, text } })}
          />
          {question.answer ? (
            <p className="text-sm text-muted-foreground">
              {question.answer.status === "approved" ? copy.approvedBefore : copy.waitingBefore}
            </p>
          ) : null}
          <div className="flex flex-col gap-1 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={draft.isPrivate}
                disabled={save.isPending}
                aria-describedby="intro-privacy"
                onChange={(event) =>
                  setDrafts({
                    ...drafts,
                    [question.id]: { ...draft, isPrivate: event.target.checked },
                  })
                }
              />
              {copy.keepPrivate}
            </label>
            <p id="intro-privacy" className="text-muted-foreground">
              {copy.privacy}
            </p>
          </div>
          {save.error ? (
            <div className="flex flex-col gap-2">
              <ErrorState error={save.error} title={copy.saveFailed} />
              {duplicate ? (
                <p className="text-sm">
                  {copy.turnedDown} <MemoryLink workspaceId={workspace} />
                </p>
              ) : null}
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={!ready || save.isPending}>
              {save.isPending ? copy.saving : copy.save}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={save.isPending}
              onClick={() => go(step + 1)}
            >
              {copy.skip}
            </Button>
            {step > 0 ? (
              <Button
                type="button"
                variant="ghost"
                disabled={save.isPending}
                onClick={() => go(step - 1)}
              >
                {copy.back}
              </Button>
            ) : null}
          </div>
        </form>
      ) : (
        <Finish
          intro={intro}
          onOpen={() => go(questions.findIndex((row) => !row.answer))}
          onRestart={() => go(0)}
        />
      )}
      {question?.id === "quiet" && draft ? (
        <QuietHoursSetting workspaceId={workspace} text={draft.text} />
      ) : null}
    </div>
  );
}

/**
 * `/tanisalim` (Phase 23 D11): ten fixed questions, one at a time. No model is
 * called. An answer becomes an ordinary memory proposal, which the owner
 * approves on the memory page.
 */
export function IntroView() {
  const { data, error, isPending, isFetching, refetch } = useIntro();
  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="intro-view">
      <PageHeader title={copy.title} description={copy.intro} />
      {error && !data ? (
        <ErrorState
          error={error}
          title={copy.loadFailed}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      ) : null}
      {isPending ? (
        <div role="status">
          <span className="sr-only">{tr.common.loading}</span>
          <Skeleton className="h-64 w-full max-w-2xl" />
        </div>
      ) : null}
      {data ? <IntroFlow intro={data} /> : null}
    </div>
  );
}
