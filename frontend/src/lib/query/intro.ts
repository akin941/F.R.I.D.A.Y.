"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchSchedules, saveSchedule, type ScheduleList } from "@/lib/api/proactive";
import { apiGetJson, apiPostJson } from "@/lib/api-client";
import { queryKeys } from "@/lib/query/keys";
import type {
  ApiIntro,
  ApiIntroSaved,
  IntroQuestionId,
  MemorySensitivity,
} from "@/types/api";

/** "Tanışalım" (Phase 23 D11): the questions and the answers so far. */
export function useIntro() {
  return useQuery({
    queryKey: queryKeys.intro(),
    queryFn: () => apiGetJson<ApiIntro>("/api/memory/intro"),
  });
}

export interface IntroAnswerInput {
  id: IntroQuestionId;
  answer: string;
  sensitivity: MemorySensitivity;
}

export function useSaveIntroAnswer() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: IntroAnswerInput) =>
      apiPostJson<ApiIntroSaved>(`/api/memory/intro/${id}`, body),
    onSuccess: ({ question, waiting }) => {
      client.setQueryData<ApiIntro>(
        queryKeys.intro(),
        (old) =>
          old && {
            ...old,
            waiting,
            questions: old.questions.map((row) => (row.id === question.id ? question : row)),
          },
      );
    },
  });
}

/** The heartbeat's quiet hours: the existing proactive setting. */
export function useHeartbeat(workspaceId: string) {
  return useQuery({
    queryKey: queryKeys.schedules(workspaceId),
    queryFn: () => fetchSchedules(workspaceId),
    select: ({ schedules }) => schedules.find((row) => row.kind === "heartbeat") ?? null,
  });
}

export function useSetQuietHours(workspaceId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ start, end }: { start: string; end: string }) => {
      // The endpoint wants `enabled` on every write. Read it now, so that this
      // never switches the notifications on or off.
      const { schedules } = await fetchSchedules(workspaceId);
      const enabled = schedules.find((row) => row.kind === "heartbeat")?.enabled ?? false;
      return saveSchedule(workspaceId, "heartbeat", { enabled, quiet_start: start, quiet_end: end });
    },
    onSuccess: (saved) => {
      client.setQueryData<ScheduleList>(
        queryKeys.schedules(workspaceId),
        (old) =>
          old && {
            ...old,
            schedules: [...old.schedules.filter((row) => row.kind !== saved.kind), saved],
          },
      );
    },
  });
}
