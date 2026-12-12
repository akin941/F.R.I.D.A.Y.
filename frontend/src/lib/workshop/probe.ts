"use client";

import { useQuery } from "@tanstack/react-query";
import { fetchStatus, isPermanentApiError } from "@/lib/workshop/api";
import { queryKeys } from "@/lib/query/keys";

/** After a transient probe failure, ask again this often (ms). */
export const PROBE_TRANSIENT_RETRY_MS = 60_000;

/**
 * Whether the Workshop pack is installed (Phase 7 brief D12, ADR-026
 * decision 2): the status probe answers 200 only when it is; a 404 means
 * the pack is off and the nav item stays hidden. A success or a definite
 * answer (a 4xx: `isPermanentApiError`) is kept for the session -- turning
 * the pack on or off needs a restart. A transient failure (network, 5xx,
 * 408, 429) is retried once at once, then every minute and on reconnect,
 * so one blip never hides the nav for the whole session.
 */
export function useWorkshopEnabled(enabled = true): boolean {
  const probe = useQuery({
    queryKey: queryKeys.workshopProbe(),
    queryFn: () => fetchStatus(),
    enabled,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: (failureCount, error) => failureCount < 1 && !isPermanentApiError(error),
    refetchInterval: (query) =>
      query.state.status === "error" && !isPermanentApiError(query.state.error)
        ? PROBE_TRANSIENT_RETRY_MS
        : false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: (query) =>
      query.state.status === "error" && !isPermanentApiError(query.state.error),
  });
  return probe.isSuccess && probe.data?.enabled === true;
}
