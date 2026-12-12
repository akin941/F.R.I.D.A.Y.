"use client";

import { useQuery } from "@tanstack/react-query";
import { fetchStatus } from "@/lib/workshop/api";
import { queryKeys } from "@/lib/query/keys";

/**
 * Whether the Workshop pack is installed (Phase 7 brief D12, ADR-026
 * decision 2): the status probe answers 200 only when it is; a 404 means
 * the pack is off and the nav item stays hidden. Asked once per session
 * (no refetch, no retry): turning the pack on or off needs a restart.
 */
export function useWorkshopEnabled(enabled = true): boolean {
  const probe = useQuery({
    queryKey: queryKeys.workshopProbe(),
    queryFn: () => fetchStatus(),
    enabled,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  return probe.isSuccess && probe.data?.enabled === true;
}
