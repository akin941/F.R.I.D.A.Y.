"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { X } from "lucide-react";
import type { MicState } from "@/components/hud/HudPanels";
import type { HudStreamStatus } from "@/lib/hud/events";
import { tr } from "@/lib/i18n/tr";
import { cn } from "@/lib/utils";

/**
 * The full-screen HUD's top bar: the wordmark with the live state, a clock,
 * and status chips (event stream, mic) next to the exit link. The clock is
 * its own component so only it re-renders every second.
 */
export function HudTopBar({
  stateLabel,
  stream,
  mic,
}: {
  stateLabel: string;
  stream: HudStreamStatus;
  mic: MicState;
}) {
  return (
    <header className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 px-5 py-4 sm:px-8">
      <div className="flex min-w-0 items-baseline gap-3">
        <h1 className="font-mono text-sm font-semibold tracking-[0.32em] text-hud-caption">
          F.R.I.D.A.Y.
          <span className="sr-only"> — {tr.hud.title}</span>
        </h1>
        {/* The state, for when the core has scrolled away (narrow screens). */}
        <span className="truncate text-sm text-hud-caption-muted lg:hidden">{stateLabel}</span>
      </div>
      <HudClock />
      <div className="flex items-center justify-end gap-4">
        <Chip label={tr.hud.health.stream} value={tr.hud.health.streamStates[stream]} ok={stream === "open"} />
        <Chip label={tr.hud.health.mic} value={tr.hud.health.micStates[mic]} ok={mic === "open" || mic === "wake"} />
        <Link
          href="/voice"
          className="-mx-2 inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-sm text-hud-caption-muted transition-colors hover:text-hud-caption"
        >
          <X aria-hidden className="size-3.5" />
          {tr.hud.exit}
        </Link>
      </div>
    </header>
  );
}

function Chip({ label, value, ok }: { label: string; value: string; ok: boolean }) {
  return (
    <span
      className="hidden items-center gap-2 text-sm text-hud-caption-muted lg:inline-flex"
      title={`${label}: ${value}`}
    >
      <span
        aria-hidden
        className={cn("size-1.5 rounded-full", ok ? "bg-hud-speaking" : "bg-hud-awaiting-approval")}
      />
      <span>
        {label} <span className="text-hud-caption">{value}</span>
      </span>
    </span>
  );
}

const TIME = new Intl.DateTimeFormat("tr-TR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const DATE = new Intl.DateTimeFormat("tr-TR", { weekday: "long", day: "numeric", month: "long" });

/** The clock: rendered after mount only, so server and client markup match. */
export function HudClock() {
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => {
    /* eslint-disable-next-line react-hooks/set-state-in-effect -- the first tick right after mount */
    setNow(new Date());
    const id = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return (
    <div className="flex flex-col items-center leading-tight" data-testid="hud-clock" aria-hidden={now ? undefined : true}>
      <time
        className="font-mono text-lg tracking-[0.08em] text-hud-caption tabular-nums"
        dateTime={now ? now.toISOString() : undefined}
      >
        {now ? TIME.format(now) : "--:--:--"}
      </time>
      <span className="text-xs text-hud-caption-muted">
        {now ? DATE.format(now) : " "}
      </span>
    </div>
  );
}
