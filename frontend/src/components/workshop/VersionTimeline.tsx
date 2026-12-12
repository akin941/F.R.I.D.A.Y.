"use client";

import { useState } from "react";
import { Hammer, PencilLine, Undo2, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { formatDateTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { formatCount } from "@/lib/workshop/api";
import type { WorkshopOrigin, WorkshopVersion } from "@/lib/workshop/types";
import { cn } from "@/lib/utils";

const copy = tr.workshop.versions;

const ORIGIN_ICONS: Record<WorkshopOrigin, LucideIcon> = {
  build: Hammer,
  change: PencilLine,
  revert: Undo2,
};

/**
 * The version timeline (Phase 7 brief D12): newest first, origin icon,
 * the owner's instruction as text, counts. "Görüntüle" shows a version on
 * the stage without changing anything; "Bu sürüme dön" calls the revert
 * endpoint (a new version copying it, zero model calls -- never
 * `POST calls`).
 */
export function VersionTimeline({
  versions,
  currentNumber,
  viewing,
  disabled,
  onView,
  onRevert,
}: {
  versions: WorkshopVersion[];
  currentNumber: number | null;
  viewing: number | null;
  disabled?: boolean;
  onView: (number: number) => void;
  onRevert: (number: number) => Promise<void>;
}) {
  const [busy, setBusy] = useState<number | null>(null);
  const ordered = [...versions].sort((a, b) => b.number - a.number);

  return (
    <section aria-labelledby="workshop-versions-heading" className="flex flex-col gap-2">
      <h2 id="workshop-versions-heading" className="text-base font-semibold">
        {copy.heading}
      </h2>
      {ordered.length === 0 ? (
        <p className="text-sm text-muted-foreground">{copy.empty}</p>
      ) : (
        <ol className="flex flex-col gap-1.5" data-testid="workshop-versions">
          {ordered.map((version) => {
            const Icon = ORIGIN_ICONS[version.origin] ?? Hammer;
            const current = version.number === currentNumber;
            const shown = version.number === viewing;
            return (
              <li
                key={version.id}
                className={cn("flex flex-col gap-1 rounded-md border px-2.5 py-2 text-sm", shown && "border-primary")}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                  <span className="font-medium">{copy.number(version.number)}</span>
                  <span className="text-xs text-muted-foreground">
                    {copy.origins[version.origin] ?? version.origin}
                    {version.origin === "revert" && version.parent_number
                      ? ` · ${copy.revertedFrom(version.parent_number)}`
                      : null}
                  </span>
                  {current ? (
                    <span className="rounded-full bg-primary/10 px-2 text-xs font-medium text-primary">
                      {copy.current}
                    </span>
                  ) : null}
                  {shown && !current ? (
                    <span className="rounded-full bg-muted px-2 text-xs text-muted-foreground">{copy.viewing}</span>
                  ) : null}
                </div>
                {version.instruction ? (
                  <p className="line-clamp-2 break-words whitespace-pre-wrap text-muted-foreground">
                    {version.instruction}
                  </p>
                ) : null}
                <p className="text-xs text-muted-foreground">
                  {copy.counts(version.part_count, formatCount(version.triangle_count))} ·{" "}
                  {formatDateTime(version.created_at)}
                </p>
                <div className="flex flex-wrap gap-2">
                  {!shown ? (
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={copy.viewLabel(version.number)}
                      onClick={() => onView(version.number)}
                    >
                      {copy.view}
                    </Button>
                  ) : null}
                  {!current ? (
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={copy.revertLabel(version.number)}
                      disabled={disabled || busy !== null}
                      onClick={async () => {
                        setBusy(version.number);
                        try {
                          await onRevert(version.number);
                        } finally {
                          setBusy(null);
                        }
                      }}
                    >
                      {busy === version.number ? copy.reverting : copy.revert}
                    </Button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
