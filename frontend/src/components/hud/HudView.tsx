"use client";

import { useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from "react";
import { ChevronDown } from "lucide-react";
import { HudBrainPanel } from "@/components/brain/BrainLines";
import { HudLearningPanel, HudSessionsPanel } from "@/components/hud/HudLearningPanels";
import { HudNodesPanel, showNodesPanel } from "@/components/hud/HudNodesPanel";
import { HudFlowsPanel, showFlowsPanel } from "@/components/hud/HudFlowsPanel";
import { HudNoticesPanel } from "@/components/hud/HudNoticesPanel";
import { HudOrb } from "@/components/hud/HudOrb";
import { HudTopBar } from "@/components/hud/HudTopBar";
import { DigestCard } from "@/components/proactive/DigestCard";
import type { DigestPlayerDeps } from "@/components/proactive/use-digest-player";
import { HudTerminalPanel, type TerminalStreamFactory } from "@/components/hud/HudTerminalPanel";
import {
  ApprovalsPanel,
  CaptionsPanel,
  CostPanel,
  HealthPanel,
  TasksPanel,
  type MicState,
} from "@/components/hud/HudPanels";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { localDateString } from "@/components/tasks/TodayView";
import { useVoiceWake } from "@/components/voice/VoiceProvider";
import { VoiceView } from "@/components/voice/VoiceView";
import { useWorkspace } from "@/contexts/workspace-context";
import { activityFor, CORE_PALETTE } from "@/lib/hud/core";
import { HUD_HEADING, HUD_PANEL } from "@/lib/hud/panel";
import { browserAudioContext, EarconPlayer, earconFor, type EarconPlayerDeps } from "@/lib/hud/earcons";
import { frameBudget } from "@/lib/hud/frame-loop";
import { loadHudSettings, saveHudSettings, type HudSettings, DEFAULT_HUD_SETTINGS } from "@/lib/hud/settings";
import { deriveHudState, HUD_VISUALS, type HudState } from "@/lib/hud/states";
import { useHudEnvironment, useHudEvents, useOnline, type HudStreamFactory } from "@/lib/hud/use-hud";
import { tr } from "@/lib/i18n/tr";
import { isVoiceMuted, useVoiceMute } from "@/lib/voice/mute";
import { readVoiceLevel, useVoicePresence } from "@/lib/voice/presence";
import { cn } from "@/lib/utils";

/**
 * HUD v1 (Phase 6 brief A8): a full-screen view over the shell, driven by
 * one event stream (approvals, tasks, cost, health) plus the tab's voice
 * presence. The push-to-talk loop is the same `VoiceView` as /voice, in its
 * `hud` variant (controls only), so speaking from the HUD is the same
 * unchanged chat turn. Read-only otherwise: approvals are deep links to
 * `/approvals/<id>`, there is no decide control (D8).
 *
 * Accessibility: every state is a text label announced through
 * `aria-live`; captions are always available; reduced motion -> a static
 * orb whose colour (and the text) carries the state; frame caps 30 / 5 fps,
 * 0 when the tab is hidden; on battery no resting animation unless the
 * owner turns it on for this device.
 */
export interface HudViewProps {
  /** Test seams. */
  streamFactory?: HudStreamFactory;
  terminalStreamFactory?: TerminalStreamFactory;
  webglAvailable?: () => boolean;
  earconDeps?: Partial<EarconPlayerDeps>;
  /** Phase 12: the digest player's speech seam. */
  digestPlayerDeps?: DigestPlayerDeps;
}

function micState(muted: boolean, phase: string, wake: string): MicState {
  if (muted) return "muted";
  if (phase === "listening") return "open";
  if (wake === "armed" || wake === "capturing" || wake === "paused") return "wake";
  return "closed";
}

export function HudView({
  streamFactory,
  terminalStreamFactory,
  webglAvailable,
  earconDeps,
  digestPlayerDeps,
}: HudViewProps = {}) {
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id ?? null;
  const presence = useVoicePresence();
  const wake = useVoiceWake();
  const { muted } = useVoiceMute();
  const online = useOnline();
  const env = useHudEnvironment();
  const [today] = useState(() => localDateString(new Date()));
  const { data, status } = useHudEvents(workspaceId, today, streamFactory);
  const [settings, setSettings] = useState<HudSettings>(DEFAULT_HUD_SETTINGS);

  useEffect(() => {
    /* eslint-disable-next-line react-hooks/set-state-in-effect -- one-time read of per-device settings after mount */
    setSettings(loadHudSettings());
  }, []);

  const state: HudState = deriveHudState({
    phase: presence.phase,
    voiceError: presence.error,
    wakeState: wake.snapshot.state,
    muted,
    streamLost: status === "lost",
    online,
    pendingApprovals: data?.approvals.pending_count ?? 0,
    // Phase 10 D12: a node action `running` on the Mac is a running tool.
    toolsRunning: (data?.approvals.tools_running ?? 0) + (data?.terminal?.running_count ?? 0),
    // Phase 11 D15: the Mac's live voice, when the browser has none.
    nodeVoice: data?.health?.node?.voice?.state ?? null,
  });
  // With the browser idle, a live voice state on the ring is the Mac's.
  const fromNode =
    presence.phase === "idle" && (state === "listening" || state === "thinking" || state === "speaking");
  const visual = HUD_VISUALS[state];
  const fps = frameBudget({
    active: visual.active,
    reducedMotion: env.reducedMotion,
    hidden: env.hidden,
    onBattery: env.onBattery,
    animateOnBattery: settings.animateOnBattery,
  });

  // Earcons on a few transitions (never muted, never before a gesture).
  const settingsRef = useRef(settings);
  useEffect(() => {
    settingsRef.current = settings;
  }, [settings]);
  /* eslint-disable react-hooks/refs -- the ref is read at play time, not during render */
  const [player] = useState(
    () =>
      new EarconPlayer({
        createContext: browserAudioContext,
        muted: isVoiceMuted,
        enabled: () => settingsRef.current.earcons,
        ...earconDeps,
      }),
  );
  /* eslint-enable react-hooks/refs */
  const previousRef = useRef<HudState | null>(null);
  useEffect(() => {
    const earcon = earconFor(previousRef.current, state);
    previousRef.current = state;
    if (earcon) player.play(earcon);
  }, [state, player]);
  useEffect(() => {
    const unlock = () => player.unlock();
    window.addEventListener("pointerdown", unlock);
    window.addEventListener("keydown", unlock);
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
  }, [player]);

  const label = tr.hud.states[state];
  const activity =
    state === "tool-running"
      ? activityFor(data?.terminal?.items, data?.approvals.tools_running ?? 0) ?? "generic"
      : null;
  const multiNode = showNodesPanel(data?.nodes);
  const mic = micState(muted, presence.phase, wake.snapshot.state);
  const level = useMemo(() => () => readVoiceLevel(), []);
  const centerRef = useRef<HTMLDivElement>(null);
  const coreSize = useCoreSize(centerRef);

  function update(next: Partial<HudSettings>) {
    setSettings(saveHudSettings(next));
  }

  const accent = CORE_PALETTE[state][0];

  return (
    <div
      // Full screen: the shell hides its sidebar on /hud (Sidebar.tsx). The
      // HUD always uses the dark palette (`dark`) on its own stage.
      className={cn(VIEW_SCROLL_ROOT, "dark hud-stage text-hud-caption")}
      style={{ "--hud-accent": accent } as CSSProperties}
      data-testid="hud"
      data-state={state}
      data-fps={fps}
    >
      <HudTopBar stateLabel={label} stream={status} mic={mic} />

      <div className="grid flex-1 grid-cols-1 gap-8 p-5 sm:p-8 lg:grid-cols-[minmax(14rem,19rem)_minmax(0,1fr)_minmax(14rem,19rem)] lg:gap-12">
        {/* Left rail: what needs the owner -- approvals first, then the day. */}
        <div className={cn(SIDE_COLUMN, "order-2 lg:order-1")}>
          <ApprovalsPanel approvals={data?.approvals ?? null} />
          <TasksPanel tasks={data?.tasks ?? null} />
          <HudTerminalPanel terminal={data?.terminal ?? null} streamFactory={terminalStreamFactory} />
          {/* Phase 8A branch 6: the sessions panel and the morning-card summary. */}
          <HudSessionsPanel />
        </div>

        <div ref={centerRef} className="order-1 flex min-w-0 flex-col items-center gap-4 lg:order-2">
          <HudOrb
            state={state}
            fps={fps}
            reducedMotion={env.reducedMotion}
            level={level}
            size={settings.orbStyle === "core" ? coreSize : 240}
            webglAvailable={webglAvailable}
            source={fromNode ? "node" : "browser"}
            variant={settings.orbStyle}
            activity={activity}
            dark
          />
          <div className="flex flex-col items-center gap-1.5">
            <p
              className="flex items-center gap-2.5 font-mono text-sm font-medium tracking-[0.24em] uppercase"
              data-testid="hud-state-label"
            >
              <span
                aria-hidden
                className="inline-block size-1.5 rounded-full"
                style={{ backgroundColor: `var(${visual.token})` }}
              />
              <span style={{ color: `var(${visual.token})` }}>{label}</span>
              {fromNode ? (
                <span className="text-xs tracking-normal text-hud-caption-muted normal-case" data-testid="hud-state-source">
                  {tr.hud.fromNode}
                </span>
              ) : null}
            </p>
            {activity ? (
              <p
                className="text-sm text-hud-caption-muted"
                data-testid="hud-activity"
                data-activity={activity}
              >
                {tr.hud.activity[activity]}
              </p>
            ) : null}
          </div>
          {/* Every state is announced (A8). */}
          <p className="sr-only" role="status" aria-live="polite" data-testid="hud-state-announcement">
            {tr.hud.stateAnnouncement(label)}
          </p>
          <CaptionsPanel presence={presence} variant="stage" />
          {workspaceId ? (
            <VoiceView variant="hud" />
          ) : (
            <p className="text-sm text-hud-caption-muted">{tr.hud.noWorkspace}</p>
          )}
        </div>

        {/* Right rail: what Friday has to tell, then how it is running. */}
        <div className={cn(SIDE_COLUMN, "order-3")}>
          {/* Phase 12 D7/D20: the digest card ("Dinle", speak_on_open) and notices. */}
          <DigestCard
            digest={data?.digest ?? null}
            workspaceId={workspaceId}
            variant="hud"
            autoSpeak
            playerDeps={digestPlayerDeps}
          />
          <HudNoticesPanel notices={data?.notices ?? null} />
          {/* Phase 14: the flows line, only once there is a flow or a run. */}
          {showFlowsPanel(data?.flows) ? <HudFlowsPanel flows={data!.flows!} /> : null}
          {/* Phase 13 D4: one row per node when there is more than one; the line otherwise. */}
          {multiNode && data?.nodes ? <HudNodesPanel nodes={data.nodes} /> : null}
          <HealthPanel health={data?.health ?? null} mic={mic} stream={status} hideNodeLine={multiNode} />
          <CostPanel cost={data?.cost ?? null} />
          <HudBrainPanel />
          <HudLearningPanel />
          {/* The view settings are rarely touched: folded away by default. */}
          <details className={cn(HUD_PANEL, "group text-sm")} data-testid="hud-settings">
            <summary className={cn(HUD_HEADING, "cursor-pointer list-none rounded-sm hover:text-hud-caption focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-hud-caption")}>
              {tr.hud.settings.heading}
              <ChevronDown aria-hidden className="size-4 transition-transform group-open:rotate-180" />
            </summary>
            <div className="flex flex-col gap-2 pt-1 text-hud-caption">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={settings.animateOnBattery}
                  onChange={(e) => update({ animateOnBattery: e.target.checked })}
                />
                {tr.hud.settings.animateOnBattery}
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={settings.earcons} onChange={(e) => update({ earcons: e.target.checked })} />
                {tr.hud.settings.earcons}
              </label>
              <label className="flex items-center gap-2">
                {tr.hud.settings.orbStyle}
                <select
                  className="rounded-md border border-white/15 bg-transparent px-1.5 py-0.5"
                  value={settings.orbStyle}
                  onChange={(e) => update({ orbStyle: e.target.value === "classic" ? "classic" : "core" })}
                  data-testid="hud-orb-style"
                >
                  <option value="core">{tr.hud.settings.orbStyles.core}</option>
                  <option value="classic">{tr.hud.settings.orbStyles.classic}</option>
                </select>
              </label>
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}

/** Side columns (the HUD root is the one scroll region, VIEW_SCROLL_ROOT). */
const SIDE_COLUMN = "hud-rail flex min-w-0 flex-col gap-[1.125rem]";

const CORE_MIN = 260;
const CORE_MAX = 720;

/**
 * The core's size: as wide as the centre column allows and at most ~58 % of
 * the viewport height, in 20 px steps (each change rebuilds the canvas).
 */
export function coreSizeFor(width: number, height: number): number {
  const fit = Math.min(width || CORE_MIN, (height || CORE_MIN / 0.58) * 0.58, CORE_MAX);
  return Math.max(CORE_MIN, Math.floor(fit / 20) * 20);
}

function useCoreSize(ref: RefObject<HTMLDivElement | null>): number {
  const [size, setSize] = useState(CORE_MIN);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    // Grow at once; shrink only by more than one step, so a scrollbar that
    // appears and goes with the core's own size cannot make it oscillate.
    const measure = () =>
      setSize((current) => {
        const next = coreSizeFor(element.clientWidth, window.innerHeight);
        return next > current || current - next > 20 ? next : current;
      });
    measure();
    window.addEventListener("resize", measure);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(element);
    return () => {
      window.removeEventListener("resize", measure);
      observer?.disconnect();
    };
  }, [ref]);
  return size;
}
