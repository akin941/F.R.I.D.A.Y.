"use client";

import { useQuery } from "@tanstack/react-query";
import { ApiError, apiGetJson } from "@/lib/api-client";
import { queryKeys } from "@/lib/query/keys";
import { POLL_SLOW_MS } from "@/lib/query/polling";
import type { ApiSetup } from "@/types/api";

/**
 * The setup items (Phase 23 D10). The owner does each step outside this page,
 * so it asks again now and then; a refusal (401, 403) ends the polling.
 */
export function useSetup() {
  return useQuery({
    queryKey: queryKeys.setup(),
    queryFn: () => apiGetJson<ApiSetup>("/api/setup"),
    refetchInterval: ({ state: { error } }) =>
      error instanceof ApiError && [401, 403].includes(error.status) ? false : POLL_SLOW_MS,
  });
}
