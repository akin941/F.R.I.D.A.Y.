"use client";

import { tr } from "@/lib/i18n/tr";
import { swatch } from "@/lib/workshop/palette";
import type { WorkshopPart } from "@/lib/workshop/types";
import { cn } from "@/lib/utils";

const copy = tr.workshop.parts;

/**
 * The part list (Phase 7 brief D12): the stage's text alternative. Each
 * row is a toggle button that selects (and highlights) its part. Ids,
 * labels and names are React text children only (brief D9).
 */
export function PartList({
  parts,
  skipped,
  selected,
  onSelect,
}: {
  parts: WorkshopPart[];
  skipped: ReadonlySet<string>;
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  return (
    <section aria-labelledby="workshop-parts-heading" className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-2">
        <h2 id="workshop-parts-heading" className="text-base font-semibold">
          {copy.heading}
        </h2>
        <span className="text-xs text-muted-foreground">{copy.count(parts.length)}</span>
      </div>
      <ul className="flex flex-col gap-1" data-testid="workshop-part-list">
        {parts.map((part) => {
          const active = selected === part.id;
          const broken = skipped.has(part.id);
          return (
            <li key={part.id}>
              <button
                type="button"
                aria-pressed={active}
                onClick={() => onSelect(active ? null : part.id)}
                className={cn(
                  "flex w-full items-start gap-2 rounded-md border px-2.5 py-2 text-left text-sm transition-colors outline-none hover:bg-accent focus-visible:ring-3 focus-visible:ring-ring/50",
                  active && "border-primary bg-accent",
                )}
              >
                <span
                  aria-hidden
                  className="mt-1 size-3 shrink-0 rounded-full border"
                  style={{ backgroundColor: swatch(part.material) }}
                />
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate font-medium" data-testid="workshop-part-label">
                    {part.label ? part.label.text : copy.noLabel}
                  </span>
                  <span className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
                    <span className="font-mono">{part.id}</span>
                    <span>{copy.kinds[part.kind] ?? part.kind}</span>
                    <span>{copy.materials[part.material] ?? part.material}</span>
                    {part.animation ? <span>{copy.animated}</span> : null}
                    {active ? <span className="text-primary">{copy.selected}</span> : null}
                  </span>
                  {broken ? (
                    <span className="text-xs font-medium text-destructive">{tr.workshop.stage.partSkipped}</span>
                  ) : null}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
