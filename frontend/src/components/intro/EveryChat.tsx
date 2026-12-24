"use client";

import { chatLine, countChars, withLine } from "@/components/intro/every-chat";
import { NewTabLink } from "@/components/intro/NewTabLink";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { ApiError } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { useAddToEveryChat, usePreferencesBlock } from "@/lib/query/intro";
import type { ApiCoreBlock, ApiIntro, ApiIntroQuestion } from "@/types/api";

const copy = tr.intro.everyChat;

function Line({ children }: { children: string }) {
  return (
    <span className="block rounded-md bg-muted px-2 py-1 break-words whitespace-pre-wrap">
      {children}
    </span>
  );
}

function SaveError({ error }: { error: Error }) {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "memory.core_block.stale_version" || code === "memory.core_block.invalid") {
    return (
      <p role="alert" className="text-danger">
        {code === "memory.core_block.invalid" ? copy.tooLong : copy.changed}
      </p>
    );
  }
  return <ErrorState error={error} title={copy.saveFailed} />;
}

function Row({
  question,
  lead,
  block,
  save,
}: {
  question: ApiIntroQuestion;
  lead: string;
  block: ApiCoreBlock;
  save: ReturnType<typeof useAddToEveryChat>;
}) {
  const { answer } = question;
  const title = tr.intro.questions[question.id].question;
  if (!answer) return null;
  if (answer.sensitivity === "private") {
    const old = block.content.split("\n").find((row) => row.startsWith(lead));
    if (!old) return null;
    return (
      <li className="flex flex-col gap-1">
        <h4 className="font-medium">{title}</h4>
        <p>{copy.nowPrivate}</p>
        <Line>{old}</Line>
      </li>
    );
  }
  const line = chatLine(lead, answer.text);
  const next = withLine(block.content, lead, line);
  const tooLong = next !== null && countChars(next.content) > block.char_budget;
  const isPending = save.isPending && save.variables.id === question.id;
  return (
    <li className="flex flex-col gap-2" data-testid={`every-chat-${question.id}`}>
      <h4 className="font-medium">{title}</h4>
      <div className="flex flex-col gap-1">
        <p>{next ? copy.willAdd : copy.added}</p>
        <Line>{line}</Line>
        {next?.replaces ? (
          <>
            <p>{copy.replaces}</p>
            <Line>{next.replaces}</Line>
          </>
        ) : null}
      </div>
      {save.error && save.variables?.id === question.id ? <SaveError error={save.error} /> : null}
      {tooLong ? <p className="text-danger">{copy.tooLong}</p> : null}
      {next ? (
        <div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={tooLong || save.isPending}
            aria-label={`${copy.add}: ${title}`}
            onClick={() =>
              save.mutate({ id: question.id, content: next.content, version: block.version })
            }
          >
            {isPending ? tr.intro.saving : copy.add}
          </Button>
        </div>
      ) : null}
    </li>
  );
}

/**
 * How to address the owner and how to answer should count in every web
 * conversation; a memory is only used when it looks like the question. The
 * owner's own `preferences` core block is always there, so each line is offered
 * for it, word for word, and written only by its own button.
 */
export function EveryChat({ intro }: { intro: ApiIntro }) {
  const { data: block, error, isPending, isFetching, refetch } = usePreferencesBlock(
    intro.workspace,
  );
  const save = useAddToEveryChat(intro.workspace);
  const rows = intro.questions.filter((question) => question.every_chat_lead && question.answer);
  const offered = rows.some((question) => question.answer?.sensitivity === "normal");
  const leftBehind = rows.some(
    (question) =>
      question.answer?.sensitivity === "private" &&
      block?.content.split("\n").some((row) => row.startsWith(question.every_chat_lead!)),
  );
  if (!offered && !leftBehind) return null;
  return (
    <section
      aria-labelledby="every-chat-title"
      className="flex flex-col gap-3 rounded-lg border p-4 text-sm"
      data-testid="every-chat"
    >
      <h3 id="every-chat-title" className="font-medium">
        {copy.title}
      </h3>
      <p className="text-muted-foreground">{copy.explain}</p>
      <p className="text-muted-foreground">{copy.where}</p>
      {error && !block ? (
        <ErrorState
          error={error}
          title={copy.loadFailed}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      ) : null}
      {isPending ? <p role="status">{tr.common.loading}</p> : null}
      {block?.sensitivity === "private" ? (
        <p>{copy.blockPrivate}</p>
      ) : block ? (
        <ul className="flex flex-col gap-4">
          {rows.map((question) => (
            <Row
              key={question.id}
              question={question}
              lead={question.every_chat_lead!}
              block={block}
              save={save}
            />
          ))}
        </ul>
      ) : null}
      <p role="status" className="sr-only">
        {save.isSuccess ? copy.saved : null}
      </p>
      <p>
        <NewTabLink href={`/memory/core-blocks?workspace=${encodeURIComponent(intro.workspace)}`}>
          {copy.page}
        </NewTabLink>
      </p>
    </section>
  );
}
