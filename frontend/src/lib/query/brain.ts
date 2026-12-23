"use client";

import { useQuery } from "@tanstack/react-query";
import { apiGetJson } from "@/lib/api-client";
import { queryKeys } from "@/lib/query/keys";
import { POLL_MINUTE_MS } from "@/lib/query/polling";
import type { ApiBrainStatus } from "@/types/api";

/**
 * This month's AI spend, the limit and the brain's state (Phase 23 D9). Only
 * the owner gets an answer: after an error (a 403 for anyone else) it stops
 * polling until the page is focused again.
 */
export function useBrainStatus() {
  return useQuery({
    queryKey: queryKeys.brainStatus(),
    queryFn: () => apiGetJson<ApiBrainStatus>("/api/hud/brain"),
    refetchInterval: (query) => (query.state.status === "error" ? false : POLL_MINUTE_MS),
  });
}
