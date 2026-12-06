"use client";

import { useId, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { approvalHref } from "@/components/approvals/links";
import { errorMessage } from "@/lib/api-client";
import { fetchImageOptions, formatUsd, requestImage } from "@/lib/api/media";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import type { ApiApprovalRequest, ImageProviderClass } from "@/types/api";

const copy = tr.media.form;
const SELECT_CLASS = "h-9 rounded-md border bg-background px-2 text-sm";
const FALLBACK_MAX_CHARS = 1000;

/**
 * "Yeni görsel" (Phase 19 D7): the prompt, a size from the closed set and
 * -- only when a cloud image row is offered -- where it may run. Submitting
 * never generates anything: it creates the gated `image_generate` card,
 * which runs only once the owner approves it on /approvals.
 */
export function NewImageForm({ workspaceId }: { workspaceId: string }) {
  const queryClient = useQueryClient();
  const ids = { prompt: useId(), size: useId(), provider: useId() };
  const options = useQuery({
    queryKey: queryKeys.mediaOptions(workspaceId),
    queryFn: () => fetchImageOptions(workspaceId),
    retry: false,
  });
  const [prompt, setPrompt] = useState("");
  const [size, setSize] = useState<string | null>(null);
  const [providerClass, setProviderClass] = useState<ImageProviderClass>("local");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<ApiApprovalRequest | null>(null);

  if (options.isPending) return <Skeleton className="h-40 w-full" />;
  if (options.isError || !options.data) {
    return (
      <Alert variant="destructive" role="alert">
        <AlertDescription>{errorMessage(options.error, copy.optionsFailed)}</AlertDescription>
      </Alert>
    );
  }

  const data = options.data;
  const offersAny = data.provider_classes.includes("any");
  const configured = data.local_available || offersAny;
  const maxChars = data.max_prompt_chars || FALLBACK_MAX_CHARS;
  const chosenSize = size ?? data.default_size;
  const chosenClass: ImageProviderClass = offersAny ? providerClass : "local";
  const atDailyLimit = data.images_today >= data.max_per_day;
  const trimmed = prompt.trim();
  const valid = configured && !atDailyLimit && trimmed.length > 0 && prompt.length <= maxChars;

  async function submit() {
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const request = await requestImage(workspaceId, {
        prompt,
        size: chosenSize,
        provider_class: chosenClass,
      });
      setCreated(request);
      setPrompt("");
      void queryClient.invalidateQueries({ queryKey: queryKeys.allApprovals() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.activitySummary() });
    } catch (err) {
      setError(errorMessage(err, copy.failed));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-labelledby={`${ids.prompt}-title`}
      className="flex flex-col gap-3 rounded-lg border p-4"
      data-testid="new-image-form"
    >
      <h2 id={`${ids.prompt}-title`} className="text-lg font-medium tracking-tight">
        {copy.title}
      </h2>
      {!configured ? (
        <Alert role="status" data-testid="image-not-configured">
          <AlertDescription>{copy.notConfigured}</AlertDescription>
        </Alert>
      ) : null}
      {created ? (
        <Alert role="status">
          <AlertDescription className="flex flex-wrap items-center gap-2">
            <span>{copy.requested}</span>
            <Link href={approvalHref(created.id)} className="underline underline-offset-4">
              {tr.media.openRequest}
            </Link>
          </AlertDescription>
        </Alert>
      ) : null}
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <fieldset disabled={!configured || busy} className="flex flex-col gap-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor={ids.prompt}>{copy.prompt}</Label>
            <Textarea
              id={ids.prompt}
              value={prompt}
              maxLength={maxChars}
              rows={3}
              onChange={(event) => setPrompt(event.target.value)}
            />
            <span className="text-xs text-muted-foreground">
              {copy.promptCount(prompt.length, maxChars)}
            </span>
          </div>
          <div className="flex flex-wrap gap-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor={ids.size}>{copy.size}</Label>
              <select
                id={ids.size}
                className={SELECT_CLASS}
                value={chosenSize}
                onChange={(event) => setSize(event.target.value)}
              >
                {data.sizes.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </div>
            {offersAny ? (
              <div className="flex flex-col gap-1">
                <Label htmlFor={ids.provider}>{copy.providerClass}</Label>
                <select
                  id={ids.provider}
                  className={SELECT_CLASS}
                  value={providerClass}
                  onChange={(event) => setProviderClass(event.target.value as ImageProviderClass)}
                >
                  {data.provider_classes.map((option) => (
                    <option key={option} value={option}>
                      {copy.providerClasses[option] ?? option}
                    </option>
                  ))}
                </select>
              </div>
            ) : null}
          </div>
        </fieldset>
        <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
          <span>
            {data.budget.left_month_usd === null
              ? copy.noBudget
              : copy.budget(formatUsd(data.budget.left_month_usd))}
          </span>
          <span>{copy.today(data.images_today, data.max_per_day)}</span>
        </p>
        {atDailyLimit && configured ? (
          <p className="text-sm text-destructive">{copy.dailyLimit}</p>
        ) : null}
        {error ? (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}
        <div>
          <Button type="submit" size="sm" disabled={!valid || busy}>
            {busy ? copy.submitting : copy.submit}
          </Button>
        </div>
      </form>
    </section>
  );
}
