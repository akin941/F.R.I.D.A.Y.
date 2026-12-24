"use client";

import { useEffect, useState } from "react";
import { Mic, Search, X } from "lucide-react";
import { Input } from "@/components/ui/input";
import {
  SESSION_SEARCH_MAX_CHARS,
  SESSION_SEARCH_MIN_CHARS,
  useSessionSearch,
} from "@/lib/query/chat";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { ApiSessionSearchHit } from "@/types/api";

/** How long typing must pause before a search is sent. */
export const SEARCH_DEBOUNCE_MS = 300;

function useDebounced(value: string, delay: number) {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

/**
 * Split a snippet into plain and highlighted parts on the backend's marker
 * characters. Every part is rendered as a text node -- a snippet is never
 * markup, whatever a past message contained.
 */
export function snippetParts(
  snippet: string,
  start: string,
  stop: string,
): { text: string; highlight: boolean }[] {
  // An empty marker would match at every index and never advance the loop:
  // without both markers the snippet is shown as plain text.
  if (!start || !stop) {
    return snippet ? [{ text: snippet, highlight: false }] : [];
  }
  const parts: { text: string; highlight: boolean }[] = [];
  let rest = snippet;
  while (rest.length > 0) {
    const open = rest.indexOf(start);
    if (open === -1) {
      parts.push({ text: rest, highlight: false });
      break;
    }
    if (open > 0) parts.push({ text: rest.slice(0, open), highlight: false });
    const afterOpen = rest.slice(open + start.length);
    const close = afterOpen.indexOf(stop);
    if (close === -1) {
      if (afterOpen) parts.push({ text: afterOpen, highlight: true });
      break;
    }
    if (close > 0) parts.push({ text: afterOpen.slice(0, close), highlight: true });
    rest = afterOpen.slice(close + stop.length);
  }
  return parts.filter((part) => part.text.length > 0);
}

function formatDate(iso: string) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleDateString("tr-TR", { day: "numeric", month: "short", year: "numeric" });
}

interface ConversationSearchProps {
  workspaceId: string;
  onSelect: (conversationId: string) => void;
  disabled: boolean;
}

/**
 * Phase 17 D6: the `/chat` search box. Searches the caller's own past
 * conversations (typed and spoken turns) in the active workspace through
 * `GET /api/assistant/search`; a result opens its conversation.
 */
export function ConversationSearch({ workspaceId, onSelect, disabled }: ConversationSearchProps) {
  const [value, setValue] = useState("");
  const debounced = useDebounced(value, SEARCH_DEBOUNCE_MS);
  const search = useSessionSearch(workspaceId, debounced);
  const active = debounced.trim().length >= SESSION_SEARCH_MIN_CHARS;
  const highlight = search.data?.highlight ?? { start: "", stop: "" };

  function choose(hit: ApiSessionSearchHit) {
    onSelect(hit.conversation_id);
    setValue("");
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="relative">
        <Search
          aria-hidden
          className="pointer-events-none absolute top-1/2 left-2 size-4 -translate-y-1/2 text-muted-foreground"
        />
        <Input
          type="search"
          aria-label={tr.chat.search.label}
          placeholder={tr.chat.search.placeholder}
          value={value}
          maxLength={SESSION_SEARCH_MAX_CHARS}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setValue("");
          }}
          className="pr-8 pl-8"
        />
        {value ? (
          <button
            type="button"
            aria-label={tr.chat.search.clear}
            onClick={() => setValue("")}
            className="absolute top-1/2 right-2 -translate-y-1/2 rounded text-muted-foreground hover:text-foreground"
          >
            <X aria-hidden className="size-4" />
          </button>
        ) : null}
      </div>
      {active ? (
        <div role="region" aria-label={tr.chat.search.results} aria-live="polite">
          {search.isPending ? (
            <p className="px-2 py-1 text-xs text-muted-foreground">{tr.chat.search.searching}</p>
          ) : search.error ? (
            <p role="alert" className="px-2 py-1 text-xs text-destructive">
              {errorMessage(search.error, tr.chat.search.failed)}
            </p>
          ) : (search.data?.results.length ?? 0) === 0 ? (
            <p className="px-2 py-1 text-xs text-muted-foreground">{tr.chat.search.noResults}</p>
          ) : (
            <ul className="flex flex-col gap-0.5">
              {search.data!.results.map((hit) => (
                <li key={hit.message_id}>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => choose(hit)}
                    className="flex w-full flex-col gap-0.5 rounded-md px-2 py-1.5 text-left text-xs hover:bg-accent hover:text-accent-foreground disabled:opacity-60"
                  >
                    <span className="flex items-center gap-1 text-muted-foreground">
                      <span className="min-w-0 flex-1 truncate font-medium text-foreground">
                        {hit.conversation_title || tr.chat.untitled}
                      </span>
                      {hit.input_mode === "voice" ? (
                        <span role="img" aria-label={tr.chat.search.spoken}>
                          <Mic aria-hidden className="size-3" />
                        </span>
                      ) : null}
                      <span className="shrink-0">{formatDate(hit.created_at)}</span>
                    </span>
                    <span className="line-clamp-2 break-words">
                      <span className="text-muted-foreground">
                        {hit.role === "assistant"
                          ? tr.chat.search.fromAssistant
                          : tr.chat.search.fromYou}
                        :{" "}
                      </span>
                      {snippetParts(hit.snippet, highlight.start, highlight.stop).map(
                        (part, index) =>
                          part.highlight ? (
                            <mark key={index} className="rounded-sm bg-warning/30 text-inherit">
                              {part.text}
                            </mark>
                          ) : (
                            <span key={index}>{part.text}</span>
                          ),
                      )}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}
