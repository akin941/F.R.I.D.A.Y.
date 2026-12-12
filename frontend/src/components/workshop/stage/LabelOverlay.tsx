"use client";

/**
 * The stage's part labels (Phase 7 brief D12, D9): an HTML layer over the
 * canvas. Each label's text is a React text child -- model output is never
 * markup -- and the stage moves each element by its own `style.transform`
 * every frame (the anchor vertex projected to the screen), hiding it when
 * the anchor is behind the camera. No three.js here, so the drill can
 * render it without WebGL.
 */

export interface StageLabel {
  id: string;
  text: string;
}

export function LabelOverlay({
  labels,
  register,
  selected,
}: {
  labels: StageLabel[];
  register: (id: string, element: HTMLElement | null) => void;
  selected?: string | null;
}) {
  return (
    <div
      aria-hidden
      data-testid="workshop-label-overlay"
      className="pointer-events-none absolute inset-0 overflow-hidden"
    >
      {labels.map((label) => (
        <span
          key={label.id}
          ref={(element) => register(label.id, element)}
          data-part={label.id}
          data-selected={selected === label.id ? "true" : undefined}
          style={{ visibility: "hidden", transform: "translate(-9999px, -9999px)" }}
          className="absolute top-0 left-0 max-w-48 truncate rounded-md border bg-background/90 px-1.5 py-0.5 text-xs font-medium whitespace-nowrap text-foreground shadow-sm data-[selected=true]:border-primary data-[selected=true]:text-primary"
        >
          {label.text}
        </span>
      ))}
    </div>
  );
}
