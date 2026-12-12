"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { NAV_GROUPS } from "@/components/shell/nav";
import { tr } from "@/lib/i18n/tr";

/**
 * Phase 7b D3 (ADR-027 decision 2): a module pack's handoff -- "Atölyede
 * aç". The draft the voice turn prepared lives on that page; the card is a
 * plain link to `${page}?draft=${draftId}` and sends nothing. Rendered only
 * when the page is a shell path the nav knows and the id is a UUID (the
 * server checked the closed payload; the client checks again).
 */
export interface Handoff {
  page: string;
  draftId: string;
  label: string;
}

const PAGE = /^\/[a-z][a-z0-9-]{0,31}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const LABEL_MAX = 40;

const KNOWN_PAGES: ReadonlySet<string> = new Set(
  NAV_GROUPS.flatMap((group) => group.items.map((item) => item.href)),
);

/** The handoff when every field passes, else null (render nothing). */
export function validHandoff(value: {
  page: unknown;
  draftId: unknown;
  label: unknown;
}): Handoff | null {
  const { page, draftId, label } = value;
  if (typeof page !== "string" || !PAGE.test(page) || !KNOWN_PAGES.has(page)) return null;
  if (typeof draftId !== "string" || !UUID.test(draftId)) return null;
  if (typeof label !== "string") return null;
  const trimmed = label.trim();
  if (!trimmed || [...trimmed].length > LABEL_MAX) return null;
  return { page, draftId, label: trimmed };
}

export function HandoffCard({ handoff }: { handoff: Handoff }) {
  const valid = validHandoff(handoff);
  if (!valid) return null;
  const copy = tr.chat.handoff;
  return (
    <div
      data-testid="handoff-card"
      className="flex flex-col gap-2 rounded-lg border border-border bg-card px-3 py-2 text-sm"
    >
      <p className="font-medium">{copy.title}</p>
      <p className="text-xs text-muted-foreground">{copy.hint}</p>
      <Link
        href={`${valid.page}?draft=${valid.draftId}`}
        className="inline-flex w-fit items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-sm font-medium hover:bg-muted"
      >
        {valid.label}
        <ArrowRight aria-hidden className="size-4" />
      </Link>
    </div>
  );
}
