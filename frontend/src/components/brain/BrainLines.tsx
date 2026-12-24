"use client";

import Link from "next/link";
import { TriangleAlert } from "lucide-react";
import { HUD_HEADING, HUD_PANEL } from "@/lib/hud/panel";
import { formatDay, formatUsd } from "@/lib/format/money";
import { tr } from "@/lib/i18n/tr";
import { useBrainStatus } from "@/lib/query/brain";
import { cn } from "@/lib/utils";
import type { ApiBrainMonth, ApiBrainStatus } from "@/types/api";

/**
 * What Friday costs this month and whether it has a brain (Phase 23 D9), for
 * the HUD and the chat. Read-only: `make friday-brain` on the Mac changes it.
 */

/** The one thing to know besides the amount, or null. */
export function brainWarning({ brain, month }: ApiBrainStatus): string | null {
  if (brain === "none") return tr.brain.notConnected;
  if (month?.exhausted) {
    return tr.brain.exhausted(formatUsd(month.limit_usd), formatDay(month.resets_on));
  }
  if (month?.warning) return tr.brain.nearLimit(month.percent, formatDay(month.resets_on));
  if (brain === "restricted") return tr.brain.restricted;
  return null;
}

/** Said quietly: a Mac with only its own model is a choice, not a fault. */
function brainNote({ brain }: ApiBrainStatus): string | null {
  return brain === "local" ? tr.brain.localOnly : null;
}

function spend(month: ApiBrainMonth) {
  return tr.brain.month(formatUsd(month.spent_usd), formatUsd(month.limit_usd));
}

/** One quiet line above the messages; a warning adds its words, not only a colour. */
export function ChatBrainLine() {
  const { data } = useBrainStatus();
  if (!data) return null;
  const warning = brainWarning(data);
  const note = brainNote(data);
  if (!data.month && !warning && !note) return null;
  return (
    <div
      data-testid="chat-brain"
      className={cn(
        "mx-4 mt-2 text-xs",
        warning
          ? "rounded-md border border-warning/30 bg-warning-muted px-3 py-2 text-warning"
          : "text-muted-foreground",
      )}
    >
      {data.month ? <p className="tabular-nums">{spend(data.month)}</p> : null}
      {/* Announced when it appears; the amount alone changes too often. */}
      {warning ? <p role="status">{warning}</p> : null}
      {note ? <p>{note}</p> : null}
      {warning || note ? (
        <Link href="/kurulum" className="underline underline-offset-2">
          {tr.brain.setup}
        </Link>
      ) : null}
    </div>
  );
}

export function HudBrainPanel() {
  const { data } = useBrainStatus();
  if (!data) return null;
  const warning = brainWarning(data);
  const note = brainNote(data);
  return (
    <section className={HUD_PANEL} aria-labelledby="hud-brain" data-testid="hud-brain">
      <h2 id="hud-brain" className={HUD_HEADING}>
        {tr.brain.heading}
      </h2>
      <p className="text-sm text-hud-caption tabular-nums">
        {data.month ? spend(data.month) : tr.brain.noLimit}
      </p>
      {warning ? (
        <p className="flex gap-1.5 text-xs text-hud-error" role="status">
          <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
          <span>{warning}</span>
        </p>
      ) : null}
      {note ? <p className="text-xs text-hud-caption">{note}</p> : null}
      <p className="text-xs text-hud-caption-muted">{tr.brain.harnessApart}</p>
      <Link
        href="/kurulum"
        className="text-xs text-hud-caption-muted underline underline-offset-2"
      >
        {tr.brain.setup}
      </Link>
    </section>
  );
}
