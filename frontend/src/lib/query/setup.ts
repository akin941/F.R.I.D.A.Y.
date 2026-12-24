"use client";

import { useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { ApiError, apiGetJson } from "@/lib/api-client";
import { queryKeys } from "@/lib/query/keys";
import { POLL_SLOW_MS } from "@/lib/query/polling";
import type { ApiSetup } from "@/types/api";

/**
 * The setup items (Phase 23 D10). The owner does each step outside this page,
 * so it asks again now and then; a refusal (401, 403) ends the polling.
 * `look` is the owner asking on purpose: the backend then looks again itself
 * instead of repeating an answer of the last seconds.
 */
export function useSetup() {
  const onPurpose = useRef(false);
  const query = useQuery({
    queryKey: queryKeys.setup(),
    queryFn: () => {
      const path = onPurpose.current ? "/api/setup?fresh=1" : "/api/setup";
      onPurpose.current = false;
      return apiGetJson<ApiSetup>(path);
    },
    refetchInterval: ({ state: { error } }) =>
      error instanceof ApiError && [401, 403].includes(error.status) ? false : POLL_SLOW_MS,
  });
  const { refetch } = query;
  function look() {
    onPurpose.current = true;
    return refetch();
  }
  return { ...query, look };
}
