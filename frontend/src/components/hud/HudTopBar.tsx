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
    <header className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 border-b border-white/5 px-4 py-2.5 sm:px-6">
      <div className="flex min-w-0 items-baseline gap-3">
        <h1 className="font-mono text-sm font-semibold tracking-[0.4em] text-hud-caption">
          F.R.I.D.A.Y.
          <span className="sr-only"> — {tr.hud.title}</span>
        </h1>
        <span className="hidden truncate font-mono text-[0.65rem] tracking-[0.2em] text-hud-caption-muted uppercase md:inline">
          {stateLabel}
        </span>
      </div>
      <HudClock />
      <div className="flex items-center justify-end gap-2">
        <Chip label={tr.hud.health.stream} value={tr.hud.health.streamStates[stream]} ok={stream === "open"} />
        <Chip label={tr.hud.health.mic} value={tr.hud.health.micStates[mic]} ok={mic === "open" || mic === "wake"} />
        <Link
          href="/voice"
          className="inline-flex items-center gap-1 rounded-sm px-2 py-1 font-mono text-[0.65rem] tracking-[0.15em] text-hud-caption-muted uppercase hover:text-hud-caption"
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
      className="hidden items-center gap-1.5 rounded-sm border border-white/10 px-2 py-0.5 font-mono text-[0.62rem] tracking-[0.12em] text-hud-caption-muted uppercase lg:inline-flex"
      title={`${label}: ${value}`}
    >
      <span
        aria-hidden
        className={cn("size-1.5 rounded-full", ok ? "bg-hud-speaking" : "bg-hud-awaiting-approval")}
      />
      {label}
      <span className="text-hud-caption">{value}</span>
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
        className="font-mono text-base tracking-[0.2em] text-hud-caption tabular-nums sm:text-lg"
        dateTime={now ? now.toISOString() : undefined}
      >
        {now ? TIME.format(now) : "--:--:--"}
      </time>
      <span className="font-mono text-[0.6rem] tracking-[0.2em] text-hud-caption-muted uppercase">
        {now ? DATE.format(now) : " "}
      </span>
    </div>
  );
}
