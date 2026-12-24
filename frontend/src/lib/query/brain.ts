"use client";

import { useQuery } from "@tanstack/react-query";
import { ApiError, apiGetJson } from "@/lib/api-client";
import { queryKeys } from "@/lib/query/keys";
import { POLL_MINUTE_MS } from "@/lib/query/polling";
import type { ApiBrainStatus } from "@/types/api";

/**
 * This month's AI spend, the limit and the brain's state (Phase 23 D9). Only
 * the owner gets an answer: a 401 or 403 stops the polling until the page is
 * focused again; after any other error it goes on.
 */
export function useBrainStatus() {
  return useQuery({
    queryKey: queryKeys.brainStatus(),
    queryFn: () => apiGetJson<ApiBrainStatus>("/api/hud/brain"),
    refetchInterval: ({ state: { error } }) =>
      error instanceof ApiError && [401, 403].includes(error.status) ? false : POLL_MINUTE_MS,
  });
}
