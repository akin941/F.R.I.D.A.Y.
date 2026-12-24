"use client";

import Link from "next/link";
import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusPill } from "@/components/ui/status-pill";
import { formatRelativeTime } from "@/lib/format/relative-time";
import { tr, type SetupWords } from "@/lib/i18n/tr";
import { useSetup } from "@/lib/query/setup";
import { cn } from "@/lib/utils";
import type { ApiSetup, ApiSetupItem } from "@/types/api";

const copy = tr.setup;

/** A newer backend may know a reason this page has no words for yet. */
function wordsFor(item: ApiSetupItem): SetupWords {
  const words: Record<string, SetupWords> = copy.reasons;
  return words[item.reason] ?? { text: copy.unknown };
}

function CommandToCopy({ command }: { command: string }) {
  const [result, setResult] = useState<"copied" | "failed" | null>(null);

  async function copyCommand() {
    try {
      await navigator.clipboard.writeText(command);
      setResult("copied");
    } catch {
      setResult("failed");
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <code className="rounded-md bg-muted px-2 py-1 font-mono text-sm break-all select-all">
        {command}
      </code>
      <Button type="button" variant="outline" size="sm" onClick={() => void copyCommand()}>
        {copy.copyCommand}
      </Button>
      <span role="status" className="text-xs text-muted-foreground">
        {result === "copied" ? tr.common.copied : result === "failed" ? copy.copyFailed : null}
      </span>
    </div>
  );
}

function Hint({ text }: { text: string }) {
  return <p className="text-xs text-muted-foreground">{text}</p>;
}

function NextStep({ step }: { step: NonNullable<SetupWords["step"]> }) {
  return (
    <div className="flex flex-col gap-2 border-t pt-3" data-testid="setup-next-step">
      <h3 className="text-sm font-medium">{copy.nextStep}</h3>
      <p className="text-sm">{step.text}</p>
      {"command" in step ? (
        <CommandToCopy command={step.command} />
      ) : (
        <div>
          <Button asChild size="sm">
            <Link href={step.href}>{step.link}</Link>
          </Button>
        </div>
      )}
    </div>
  );
}

function SetupItem({ item, isNext }: { item: ApiSetupItem; isNext: boolean }) {
  const words = wordsFor(item);
  return (
    <li
      data-testid={`setup-${item.id}`}
      aria-current={isNext ? "step" : undefined}
      className={cn(
        "flex flex-col gap-3 rounded-lg border bg-card p-4 text-card-foreground",
        isNext && "border-foreground/40",
      )}
    >
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-medium">{copy.items[item.id] ?? item.id}</h2>
          <StatusPill
            domain="setup"
            status={item.state}
            label={copy.states[item.state] ?? item.state}
          />
        </div>
        <p className="text-sm text-muted-foreground">
          {words.text}
          {item.reason === "mac.away"
            ? ` ${item.last_seen_at ? copy.lastSeen(formatRelativeTime(item.last_seen_at)) : copy.neverSeen}`
            : null}
        </p>
      </div>
      {isNext && words.step ? <NextStep step={words.step} /> : null}
      {words.hint && (isNext || !words.step) ? <Hint text={words.hint} /> : null}
    </li>
  );
}

function SetupList({ setup }: { setup: ApiSetup }) {
  if (setup.items.length === 0) return <EmptyState title={copy.empty} />;
  return (
    <>
      <ol className="flex flex-col gap-3">
        {setup.items.map((item) => (
          <SetupItem key={item.id} item={item} isNext={item.id === setup.next} />
        ))}
      </ol>
      <p className="text-sm text-muted-foreground">
        {copy.introLine}{" "}
        <Link href="/tanisalim" className="underline underline-offset-2">
          {tr.intro.link}
        </Link>
      </p>
    </>
  );
}

function summary(setup: ApiSetup) {
  if (setup.items.length === 0) return null;
  return setup.next ? copy.nextIs(copy.items[setup.next] ?? setup.next) : copy.allReady;
}

/**
 * `/kurulum` (Phase 23 D10): what is ready, what is not, and the one next
 * step. Read-only; every step is done in the Mac's Terminal or on the page it
 * links to. The backend answers the installation's owner only.
 */
export function SetupView() {
  const { data, error, isPending, isFetching, look } = useSetup();
  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="setup-view">
      <PageHeader
        title={copy.title}
        description={copy.intro}
        actions={
          data ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-busy={isFetching}
              onClick={() => void look()}
            >
              <RefreshCw aria-hidden className={cn(isFetching && "motion-safe:animate-spin")} />
              {copy.refresh}
            </Button>
          ) : null
        }
      />
      {error ? (
        <ErrorState
          error={error}
          title={data ? copy.refreshFailed : copy.loadFailed}
          onRetry={() => void look()}
          retrying={isFetching}
        />
      ) : null}
      {/* On the page from the start: a screen reader announces what changes in
          a live region, not one that arrives together with its text. */}
      <p role="status" className={cn("text-sm font-medium", !data && "sr-only")}>
        {data ? summary(data) : isPending ? tr.common.loading : null}
      </p>
      {isPending ? (
        <div aria-hidden className="flex flex-col gap-3">
          {Object.keys(copy.items).map((id) => (
            <Skeleton key={id} className="h-20 w-full" />
          ))}
        </div>
      ) : null}
      {data ? <SetupList setup={data} /> : null}
    </div>
  );
}
