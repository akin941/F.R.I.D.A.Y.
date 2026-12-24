"use client";

import Link from "next/link";
import { completeHours, joinHours } from "@/components/intro/hours";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { tr } from "@/lib/i18n/tr";
import { useHeartbeat, useSetQuietHours } from "@/lib/query/intro";

const copy = tr.intro.quietSetting;

/**
 * The notification setting next to the quiet-hours answer. The answer alone
 * never changes it: the owner sees the current value and presses a button that
 * names the new one.
 */
export function QuietHoursSetting({ workspaceId, text }: { workspaceId: string; text: string }) {
  const { data: heartbeat, error, isPending, isFetching, refetch } = useHeartbeat(workspaceId);
  const save = useSetQuietHours(workspaceId);
  const wanted = completeHours(text);
  const current = joinHours(
    heartbeat?.quiet_start?.slice(0, 5) ?? "",
    heartbeat?.quiet_end?.slice(0, 5) ?? "",
  );

  return (
    <section
      aria-labelledby="quiet-setting-title"
      className="flex flex-col gap-2 rounded-lg border p-3 text-sm"
      data-testid="quiet-setting"
    >
      <h3 id="quiet-setting-title" className="font-medium">
        {copy.title}
      </h3>
      <p className="text-muted-foreground">{copy.explain}</p>
      {error && heartbeat === undefined ? (
        <ErrorState
          error={error}
          title={copy.loadFailed}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      ) : isPending ? (
        <p role="status">{tr.common.loading}</p>
      ) : (
        <>
          <p>{current ? copy.current(current) : copy.none}</p>
          {heartbeat?.enabled ? null : (
            <p className="text-muted-foreground">
              {copy.off}{" "}
              <Link href="/today" className="underline underline-offset-2">
                {copy.today}
              </Link>
            </p>
          )}
          {wanted && text === current ? null : (
            <div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!wanted || save.isPending}
                onClick={() => wanted && save.mutate(wanted)}
              >
                {save.isPending ? copy.saving : wanted ? copy.apply(text) : copy.pickFirst}
              </Button>
            </div>
          )}
          {save.error ? <ErrorState error={save.error} title={copy.saveFailed} /> : null}
          <p role="status">{save.isSuccess && text === current ? copy.saved : null}</p>
        </>
      )}
    </section>
  );
}
