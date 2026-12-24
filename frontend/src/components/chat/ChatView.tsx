"use client";

import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { ConversationHeader } from "@/components/chat/ConversationHeader";
import { ConversationList } from "@/components/chat/ConversationList";
import { ConversationSearch } from "@/components/chat/ConversationSearch";
import { MessageList, type RetryOffer } from "@/components/chat/MessageList";
import { ChatBrainLine } from "@/components/brain/BrainLines";
import { Composer } from "@/components/chat/Composer";
import {
  dismissDraft,
  handoffFromMessage,
  intentDraftFromMessage,
  type IntentDraft,
  loadDismissedDrafts,
  taskDraftFromMessage,
  toolDraftFromMessage,
  type TaskDraft,
  type ToolRequestDraft,
} from "@/components/chat/drafts";
import {
  attachmentRefusal,
  isAttachmentRefusal,
  privateAckEffects,
  turnErrorText,
} from "@/components/chat/errors";
import {
  DeleteAttachmentDialog,
  type DeletableAttachment,
} from "@/components/chat/DeleteAttachmentDialog";
import { PrivateAckDialog } from "@/components/chat/PrivateAckDialog";
import {
  asMessageAttachment,
  useComposerAttachments,
  type ComposerAttachment,
} from "@/components/chat/useComposerAttachments";
import {
  isQuestionStored,
  isTurnSettled,
  mergeTurn,
  waitingNote,
  type LiveTurn,
} from "@/components/chat/reconcile";
import { TaskDraftCard } from "@/components/chat/TaskDraftCard";
import { IntentDraftCard } from "@/components/chat/IntentDraftCard";
import { HandoffCard, type Handoff, validHandoff } from "@/components/chat/HandoffCard";
import { ToolRequestCard, ToolRequestNotice } from "@/components/chat/ToolRequestCard";
import type { ChatMessageView } from "@/components/chat/types";
import { SaveToKnowledgeDialog, type SavableDocument } from "@/components/knowledge/SaveToKnowledgeDialog";
import { localDateString } from "@/components/tasks/TodayView";
import { useWorkspace } from "@/contexts/workspace-context";
import { fetchAttachmentStatus } from "@/lib/api/attachments";
import { DEFAULT_LIMITS } from "@/lib/attachments/files";
import { apiFetch, apiPostJson, ApiError, errorMessage } from "@/lib/api-client";
import {
  fetchMessages,
  useConversations,
  useMessages,
  useUpdateConversation,
  type ConversationPatch,
} from "@/lib/query/chat";
import { queryKeys } from "@/lib/query/keys";
import { tr } from "@/lib/i18n/tr";
import { SSEStreamParser } from "@/lib/sse";
import type {
  ApiBrainStatus,
  ApiApprovalRequest,
  ApiConversation,
  ApiErrorBody,
  ApiMessage,
  ApiMessageAttachment,
  ApiPrivateAckRequired,
  ApiTask,
} from "@/types/api";

/**
 * After a stream ends without its assistant row in the history (abort,
 * dropped connection, stream error), the history is refetched at these
 * delays: the server writes the `partial`/`failed` row only once it notices
 * the disconnect, which can lag the client's abort.
 */
export const RECOVERY_DELAYS_MS = [0, 1000, 3000];
/**
 * An attachment turn notices a broken stream only at its next 15 s
 * `waiting_model` event, and behind a proxy perhaps not at all: then its reply
 * is stored when the model is done. So keep looking for as long as one model
 * call may take. `ATTACHMENT_VISION_TIMEOUT_READ` is 180 s by default and at
 * most 600 s; `/status` does not say which, so this is the most.
 */
export const ATTACHMENT_RECOVERY_INTERVAL_MS = 15_000;
export const ATTACHMENT_RECOVERY_MAX_MS = 600_000;

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** One message to send: what the owner wrote, or what "Tekrar dene" repeats. */
interface Question {
  content: string;
  attachments: ApiMessageAttachment[];
  /** The composer's files when it came from there: a refusal puts it back. */
  drafted: ComposerAttachment[] | null;
}

/** The server's question before a local attachment marks the conversation. */
interface AckRequest {
  question: Question;
  conversationId: string;
  effects: ApiPrivateAckRequired;
}

interface LiveToolDraft {
  draft: ToolRequestDraft;
  created: ApiApprovalRequest | null;
}

export function ChatView() {
  const { activeWorkspace } = useWorkspace();
  if (!activeWorkspace) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
        {tr.common.noWorkspace}
      </div>
    );
  }
  // Keyed by workspace: a switch unmounts the previous workspace's chat --
  // which aborts its stream -- and starts from a clean selection; the query
  // keys isolate the cached rows themselves.
  return (
    <ChatWorkspace
      key={activeWorkspace.id}
      workspaceId={activeWorkspace.id}
      personalWorkspace={activeWorkspace.type === "personal"}
    />
  );
}

function ChatWorkspace({
  workspaceId,
  personalWorkspace,
}: {
  workspaceId: string;
  /** Attachments exist only here (Phase 22 D10). */
  personalWorkspace: boolean;
}) {
  const queryClient = useQueryClient();
  const conversations = useConversations(workspaceId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const messages = useMessages(workspaceId, selectedId);
  const updateConversation = useUpdateConversation(workspaceId);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [composerValue, setComposerValue] = useState("");
  const [turn, setTurn] = useState<LiveTurn | null>(null);
  // Drafts that arrived over this tab's stream. A task draft shows at the
  // end until its persisted message is in the history (which then renders
  // it); a tool draft stays interactive for this session only.
  const [liveTaskDraft, setLiveTaskDraft] = useState<TaskDraft | null>(null);
  // Phase 18 D6: a standing-intent draft from this tab's stream.
  const [liveIntentDraft, setLiveIntentDraft] = useState<IntentDraft | null>(null);
  const [confirmedIntents, setConfirmedIntents] = useState<Record<string, string>>({});
  // Phase 7b D3: a pack route's handoff card from this tab's stream.
  const [liveHandoff, setLiveHandoff] = useState<Handoff | null>(null);
  const [liveToolDrafts, setLiveToolDrafts] = useState<Record<string, LiveToolDraft>>({});
  const [confirmedDrafts, setConfirmedDrafts] = useState<Record<string, string>>({});
  const [dismissed, setDismissed] = useState<ReadonlySet<string>>(loadDismissedDrafts);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [disconnected, setDisconnected] = useState(false);
  const [sendUnavailable, setSendUnavailable] = useState(false);
  const [creatingChat, setCreatingChat] = useState(false);
  const [followSignal, setFollowSignal] = useState(0);
  // Phase 22: the open privacy question, the replies whose document was cut
  // (known only from this tab's `done` events), and a file over the column.
  const [ackRequest, setAckRequest] = useState<AckRequest | null>(null);
  const [truncatedReplies, setTruncatedReplies] = useState<ReadonlySet<string>>(new Set());
  const [dragging, setDragging] = useState(false);
  /** The sent document whose "Bilgi tabanına ekle" dialog is open. */
  const [saving, setSaving] = useState<SavableDocument | null>(null);
  /** The sent file whose "Sil" confirmation is open. */
  const [deleting, setDeleting] = useState<DeletableAttachment | null>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);

  const abortControllerRef = useRef<AbortController | null>(null);
  // Synchronous double-invocation guards: `isStreaming`/`creatingChat` state
  // updates are batched, so two rapid clicks in the same tick can both read
  // the pre-update value before a re-render lands. Refs close that window.
  const sendingRef = useRef(false);
  const creatingChatRef = useRef(false);
  // The live turn's id: a recovery loop for a superseded turn stops.
  const turnIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      // Leaving the workspace (or the page) must not leave a stream running.
      abortControllerRef.current?.abort();
    };
  }, []);

  const isStreaming = turn?.phase === "streaming";
  const conversationList = conversations.data ?? [];
  const selectedConversation = conversationList.find((c) => c.id === selectedId) ?? null;
  const messagesUnavailable = messages.error instanceof ApiError && messages.error.status === 404;
  const unavailable = sendUnavailable || messagesUnavailable;

  // Phase 22 D10: limits and which models could answer in this conversation.
  // A 403/404 means "not here" (turned off, not the owner): no button then.
  // Any other failure says nothing about that, and the server checks anyway.
  const personalData = selectedConversation?.personal_data === true;
  const attachmentStatus = useQuery({
    queryKey: queryKeys.attachmentStatus(workspaceId, personalData),
    queryFn: () => fetchAttachmentStatus(workspaceId, personalData),
    enabled: personalWorkspace && selectedId !== null,
  });
  const attachmentsRefused =
    attachmentStatus.error instanceof ApiError &&
    [403, 404].includes(attachmentStatus.error.status);
  const attachmentsKnown =
    !attachmentStatus.isPending ||
    // The answer for the other kind of conversation: the feature is on.
    queryClient.getQueryData(queryKeys.attachmentStatus(workspaceId, !personalData)) !== undefined;
  const canAttach =
    personalWorkspace && selectedId !== null && !unavailable && attachmentsKnown && !attachmentsRefused;
  const attachments = useComposerAttachments(
    workspaceId,
    attachmentStatus.data?.limits ?? DEFAULT_LIMITS,
    attachmentStatus.data?.pdf_enabled === true,
  );
  // The first file of a message: what the page says about models is current.
  const hasAttachments = attachments.items.length > 0;
  const refetchAttachmentStatus = attachmentStatus.refetch;
  useEffect(() => {
    if (hasAttachments) void refetchAttachmentStatus();
  }, [hasAttachments, refetchAttachmentStatus]);

  function selectConversation(id: string | null) {
    setSelectedId(id);
    attachments.resetConsent();
    setAckRequest(null);
    setTurn(null);
    turnIdRef.current = null;
    setLiveTaskDraft(null);
    setLiveIntentDraft(null);
    setLiveHandoff(null);
    setLiveToolDrafts({});
    setBannerError(null);
    setDisconnected(false);
    setSendUnavailable(false);
    setDrawerOpen(false);
  }

  function handleSelect(id: string) {
    if (isStreaming) return;
    selectConversation(id);
  }

  /** Creates and opens a conversation; null when that failed (and said so). */
  async function startConversation(): Promise<string | null> {
    if (creatingChatRef.current || isStreaming) return null;
    creatingChatRef.current = true;
    setCreatingChat(true);
    try {
      const conversation = await apiPostJson<ApiConversation>("/api/conversations", {
        workspace: workspaceId,
        title: "",
      });
      if (!mountedRef.current) return null;
      queryClient.setQueryData<ApiConversation[]>(
        queryKeys.conversations(workspaceId),
        (prev = []) => [conversation, ...prev.filter((c) => c.id !== conversation.id)],
      );
      selectConversation(conversation.id);
      return conversation.id;
    } catch {
      if (mountedRef.current) setBannerError(tr.chat.newChatFailed);
      return null;
    } finally {
      creatingChatRef.current = false;
      if (mountedRef.current) setCreatingChat(false);
    }
  }

  /**
   * Refetch until the turn's rows are in the history (or give up). `patient`:
   * go on for as long as the model call may still be running.
   */
  async function recover(
    conversationId: string,
    turnId: string,
    ref: Pick<LiveTurn, "baselineIds" | "doneMessageId">,
    patient: boolean,
  ) {
    const key = queryKeys.messages(workspaceId, conversationId);
    const started = Date.now();
    for (let attempt = 0; ; attempt += 1) {
      const delay =
        RECOVERY_DELAYS_MS[attempt] ?? (patient ? ATTACHMENT_RECOVERY_INTERVAL_MS : null);
      if (delay === null || Date.now() - started >= ATTACHMENT_RECOVERY_MAX_MS) break;
      if (delay > 0) await sleep(delay);
      if (!mountedRef.current || turnIdRef.current !== turnId) return;
      let read = true;
      try {
        await queryClient.fetchQuery({
          queryKey: key,
          queryFn: () => fetchMessages(conversationId),
          staleTime: 0,
        });
      } catch {
        // Keep the local bubbles; the next attempt (or a manual refresh)
        // may succeed.
        read = false;
      }
      const server = queryClient.getQueryData<ApiMessage[]>(key) ?? [];
      if (isTurnSettled(server, ref)) break;
      // The question is stored before the model is called. Still missing
      // after the first waits: it never arrived, so no reply will either.
      if (read && attempt >= RECOVERY_DELAYS_MS.length && !isQuestionStored(server, ref)) break;
    }
    if (mountedRef.current) {
      setTurn((prev) => (prev?.id === turnId ? { ...prev, awaitingReply: false } : prev));
    }
  }

  function handleSend() {
    if (!selectedId || !messages.data) return;
    const drafted = attachments.items;
    // The composer blocks sending until every file is uploaded or removed.
    if (drafted.some((item) => item.state !== "ready")) return;
    void sendQuestion(
      { content: composerValue, attachments: drafted.map(asMessageAttachment), drafted },
      { conversationId: selectedId, history: messages.data },
    );
  }

  /**
   * Sends one message and reads its reply. `acknowledge` is the owner's
   * answer to this very message's privacy question; it is never stored.
   */
  async function sendQuestion(
    question: Question,
    {
      conversationId,
      history,
      acknowledge = false,
    }: { conversationId: string; history: ApiMessage[]; acknowledge?: boolean },
  ) {
    const { content, attachments: files, drafted } = question;
    if (sendingRef.current || isStreaming || !content.trim()) return;
    sendingRef.current = true;
    const turnId = `local-${Date.now()}`;
    const baselineIds = new Set(history.map((m) => m.id));

    if (drafted) {
      setComposerValue("");
      attachments.clear();
    }
    setBannerError(null);
    setDisconnected(false);
    // A new turn supersedes the previous turn's live drafts; persisted
    // drafts keep rendering from the history.
    setLiveIntentDraft(null);
    setLiveTaskDraft(null);
    setLiveHandoff(null);
    turnIdRef.current = turnId;
    setTurn({
      id: turnId,
      conversationId,
      baselineIds,
      content,
      assistantText: "",
      phase: "streaming",
      doneMessageId: null,
      attachments: files,
      waits: 0,
    });
    setFollowSignal((n) => n + 1);

    const controller = new AbortController();
    abortControllerRef.current = controller;
    let outcome: "done" | "error" | "aborted" | "disconnected" | "rejected" = "disconnected";
    let doneMessageId: string | null = null;
    const updateTurn = (update: (t: LiveTurn) => LiveTurn) =>
      setTurn((prev) => (prev && prev.id === turnId ? update(prev) : prev));

    try {
      const response = await apiFetch(`/api/conversations/${conversationId}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // client_local_date mirrors /today's own localDateString() convention
        // (MVP 6 §3) -- the reference date a task_draft extraction resolves
        // relative dates against; the server never computes "today" itself.
        body: JSON.stringify({
          content,
          client_local_date: localDateString(new Date()),
          ...(files.length > 0
            ? { attachments: files.map(({ id, cloud_allowed }) => ({ id, cloud_allowed })) }
            : {}),
          ...(acknowledge ? { acknowledge_private: true } : {}),
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        outcome = "rejected";
        // A 4xx stored nothing; after a server error the message may be in
        // the history all the same. The text and the files are back either way.
        const maybeStored = response.status >= 500;
        if (drafted) {
          setComposerValue(content);
          attachments.restore(drafted, maybeStored ? "maybe" : "no");
        }
        const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
        if (!mountedRef.current) return;
        if (body.code === "attachment_private_ack_required" && !acknowledge) {
          setAckRequest({ question, conversationId, effects: privateAckEffects(body) });
        } else if (isAttachmentRefusal(body)) {
          setBannerError(attachmentRefusal(response.status, body, files));
          // What the page knew is out of date: a file, a model or the switch.
          refreshHistory();
          if (body.code === "attachment_not_found" && drafted) void attachments.markGone();
          void attachmentStatus.refetch();
        } else if (response.status === 404) {
          setSendUnavailable(true);
        } else if (response.status === 429) {
          setBannerError(tr.chat.throttled(response.headers.get("Retry-After")));
        } else if (files.length > 0) {
          setBannerError(attachmentRefusal(response.status, body, files));
          if (maybeStored) refreshHistory();
        } else if (response.status === 400) {
          setBannerError(errorMessage(new ApiError(response.status, body), tr.chat.sendFailed));
        } else {
          setBannerError(tr.errors.generic);
        }
        return;
      }
      if (files.some((file) => !file.cloud_allowed)) {
        // Stored, and the conversation is marked: its header says so now.
        refreshConversations();
      }
      if (!response.body) return;

      const reader = response.body.getReader();
      const parser = new SSEStreamParser();
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        for (const event of parser.push(value)) {
          if (event.type === "chunk") {
            updateTurn((t) => ({ ...t, assistantText: t.assistantText + event.text }));
          } else if (event.type === "status") {
            updateTurn((t) => ({ ...t, waits: (t.waits ?? 0) + 1 }));
          } else if (event.type === "done") {
            outcome = "done";
            doneMessageId = event.message_id;
            if (event.attachments_truncated) {
              setTruncatedReplies((prev) => new Set(prev).add(event.message_id));
            }
            // A personal read turned the conversation private + personal
            // server-side (one-way): refresh its flags for the header.
            if (event.connector_reads?.some((read) => read.data_class === "personal")) {
              refreshConversations();
            }
          } else if (event.type === "error") {
            outcome = "error";
            setBannerError(
              turnErrorText(event, {
                attachments: files.length > 0,
                status: queryClient.getQueryData<ApiBrainStatus>(queryKeys.brainStatus()),
              }),
            );
          } else if (event.type === "draft" && event.kind === "task") {
            // Non-terminal -- the stream keeps going until `done` (MVP 6 §5).
            setLiveTaskDraft({
              sourceMessageId: event.source_message_id,
              title: event.title,
              dueDate: event.due_date,
            });
          } else if (event.type === "draft" && event.kind === "intent") {
            setLiveIntentDraft({
              sourceMessageId: event.source_message_id,
              eventKind: event.event_kind,
              subjectLabel: event.subject_label,
              condition: event.condition,
              conditionLabel: event.condition_label,
              label: event.label,
              ttlHours: event.ttl_hours,
              noticesEnabled: event.notices_enabled,
            });
          } else if (event.type === "draft" && event.kind === "handoff") {
            setLiveHandoff(
              validHandoff({ page: event.page, draftId: event.draft_id, label: event.label }),
            );
          } else if (event.type === "draft" && event.kind === "tool") {
            const draft: ToolRequestDraft = {
              sourceMessageId: event.source_message_id,
              toolName: event.tool_name,
              payload: event.payload,
              ...(event.direct_reason ? { directReason: event.direct_reason } : {}),
            };
            setLiveToolDrafts((prev) => ({
              ...prev,
              [draft.sourceMessageId]: { draft, created: null },
            }));
          }
        }
      }
    } catch (err) {
      outcome = err instanceof DOMException && err.name === "AbortError" ? "aborted" : "disconnected";
    } finally {
      sendingRef.current = false;
      if (abortControllerRef.current === controller) abortControllerRef.current = null;
      if (outcome === "rejected") {
        turnIdRef.current = null;
        setTurn((prev) => (prev?.id === turnId ? null : prev));
      } else if (mountedRef.current) {
        // Before `done` and `error` the server has stored the reply; a broken
        // stream says nothing about it.
        const patient = files.length > 0 && (outcome === "aborted" || outcome === "disconnected");
        updateTurn((t) => ({
          ...t,
          awaitingReply: patient,
          phase: outcome === "done" ? "done" : "interrupted",
          doneMessageId,
        }));
        if (outcome === "disconnected") setDisconnected(true);
        void queryClient.invalidateQueries({ queryKey: queryKeys.brainStatus() });
        void recover(conversationId, turnId, { baselineIds, doneMessageId }, patient);
      }
    }
  }

  /** "Devam et": the same message, with the owner's answer. */
  function proceedPrivately(request: AckRequest) {
    setAckRequest(null);
    void sendQuestion(request.question, {
      conversationId: request.conversationId,
      history: messages.data ?? [],
      acknowledge: true,
    });
  }

  /** "Yeni sohbette sor": the same message in a conversation with nothing to lose. */
  async function askInNewChat({ question }: AckRequest) {
    const conversationId = await startConversation();
    if (!mountedRef.current) return;
    setAckRequest(null);
    // Not created: the banner says so, and the message is still in the box.
    if (!conversationId) return;
    queryClient.setQueryData<ApiMessage[]>(queryKeys.messages(workspaceId, conversationId), []);
    void sendQuestion(question, { conversationId, history: [], acknowledge: true });
  }

  /** "Tekrar ekle" on a sent file; the owner still has to ask something. */
  function attachAgain(attachment: ApiMessageAttachment) {
    attachments.addAgain(attachment);
    composerRef.current?.focus();
  }

  /** "Bilgi tabanına ekle" on a sent document (D9): the dialog asks the rest. */
  function saveToKnowledge({ id, label, truncated }: ApiMessageAttachment) {
    if (id) setSaving({ id, label, truncated });
  }

  /** "Sil" on a sent file: the confirmation asks first. */
  function askDelete({ id, kind, label }: ApiMessageAttachment, opener: HTMLElement) {
    if (id) setDeleting({ id, kind, name: label || tr.chat.attachments.unnamed, opener });
  }

  /** In the trash: every message of the workspace and the composer say so at once. */
  function handleAttachmentTrashed({ id }: DeletableAttachment) {
    const mark = (files: ApiMessageAttachment[] | undefined) =>
      files?.map((file) => (file.id === id ? { ...file, available: false } : file));
    // The cached messages of every conversation, not the search results.
    const histories = {
      queryKey: queryKeys.conversations(workspaceId),
      predicate: ({ queryKey }: { queryKey: readonly unknown[] }) =>
        queryKey[2] !== "search" && queryKey[3] === "messages",
    };
    queryClient.setQueriesData<ApiMessage[]>(histories, (rows) =>
      rows?.map((row) => ({ ...row, attachments: mark(row.attachments) })),
    );
    setTurn((prev) => (prev ? { ...prev, attachments: mark(prev.attachments) } : prev));
    attachments.trashed(id);
    // Purged already? The history knows. Not `refreshHistory()`: a dropped
    // connection is still worth its banner.
    void queryClient.invalidateQueries(histories);
  }

  const hasFiles = (event: React.DragEvent) => event.dataTransfer.types.includes("Files");

  function handleDragOver(event: React.DragEvent) {
    if (!canAttach || !hasFiles(event)) return;
    event.preventDefault();
    setDragging(true);
  }

  function handleDragLeave(event: React.DragEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
  }

  function handleDrop(event: React.DragEvent) {
    setDragging(false);
    if (!canAttach || !hasFiles(event)) return;
    event.preventDefault();
    attachments.add(Array.from(event.dataTransfer.files));
  }

  function handleStop() {
    abortControllerRef.current?.abort();
  }

  function refreshConversations() {
    void queryClient.invalidateQueries({
      queryKey: queryKeys.conversations(workspaceId),
      exact: true,
    });
  }

  function refreshHistory() {
    setDisconnected(false);
    if (selectedId) {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.messages(workspaceId, selectedId),
        exact: true,
      });
    }
  }

  function handleDismiss(messageId: string) {
    setDismissed((prev) => dismissDraft(prev, messageId));
    setLiveToolDrafts((prev) => {
      const next = { ...prev };
      delete next[messageId];
      return next;
    });
    setLiveTaskDraft((prev) => (prev?.sourceMessageId === messageId ? null : prev));
    setLiveIntentDraft((prev) => (prev?.sourceMessageId === messageId ? null : prev));
  }

  function handleTaskConfirmed(messageId: string, task: ApiTask) {
    setConfirmedDrafts((prev) => ({ ...prev, [messageId]: task.id }));
    refreshHistory();
  }

  const updateConversationFor = (patch: ConversationPatch) =>
    selectedId
      ? updateConversation.mutateAsync({ id: selectedId, patch })
      : Promise.resolve(undefined);

  // --- rendering -----------------------------------------------------------

  const visible = (selectedId && messages.data ? mergeTurn(messages.data, turn) : []).map((m) => {
    const replyId = m.local ? turn?.doneMessageId : m.id;
    return m.role === "assistant" && replyId && truncatedReplies.has(replyId)
      ? { ...m, contextTruncated: true }
      : m;
  });
  const persistedIds = new Set((messages.data ?? []).map((m) => m.id));

  function renderTaskDraft(draft: TaskDraft, confirmedTaskId: string | null) {
    return (
      <TaskDraftCard
        key={`task-${draft.sourceMessageId}`}
        draft={draft}
        workspaceId={workspaceId}
        confirmedTaskId={confirmedTaskId}
        onConfirmed={(task) => handleTaskConfirmed(draft.sourceMessageId, task)}
        onAlreadyConfirmed={refreshHistory}
        onDiscard={() => handleDismiss(draft.sourceMessageId)}
      />
    );
  }

  function renderIntentDraft(draft: IntentDraft, confirmedIntentId: string | null) {
    return (
      <IntentDraftCard
        key={`intent-${draft.sourceMessageId}`}
        draft={draft}
        confirmedIntentId={confirmedIntentId}
        onConfirmed={(intent) => {
          setConfirmedIntents((prev) => ({ ...prev, [draft.sourceMessageId]: intent.id }));
          refreshHistory();
        }}
        onAlreadyConfirmed={refreshHistory}
        onDiscard={() => handleDismiss(draft.sourceMessageId)}
      />
    );
  }

  function renderToolDraft(draft: ToolRequestDraft) {
    const live = liveToolDrafts[draft.sourceMessageId];
    if (!live) {
      return (
        <ToolRequestNotice
          key={`tool-${draft.sourceMessageId}`}
          draft={draft}
          workspaceId={workspaceId}
        />
      );
    }
    return (
      <ToolRequestCard
        key={`tool-${draft.sourceMessageId}`}
        draft={live.draft}
        workspaceId={workspaceId}
        created={live.created}
        onCreated={(request) =>
          setLiveToolDrafts((prev) => ({
            ...prev,
            [draft.sourceMessageId]: { draft: live.draft, created: request },
          }))
        }
        onDiscard={() => handleDismiss(draft.sourceMessageId)}
      />
    );
  }

  // Drafts rebuilt from persisted user messages, placed after that turn's
  // reply (or after the message itself if no reply exists yet).
  const extrasAfter = new Map<string, React.ReactNode>();
  const extraKeys: string[] = [];
  const persistedHandoffs = new Set<string>();
  visible.forEach((message, index) => {
    if (dismissed.has(message.id)) return;
    const handoff = handoffFromMessage(message);
    if (handoff) {
      // Phase 7b D3: the link card, rebuilt from the stored payload.
      const next = visible[index + 1];
      const anchor = next && next.role === "assistant" ? next.id : message.id;
      persistedHandoffs.add(handoff.draftId);
      extrasAfter.set(anchor, <HandoffCard key={`handoff-${handoff.draftId}`} handoff={handoff} />);
      extraKeys.push(`${message.id}:handoff`);
      return;
    }
    const taskDraft = taskDraftFromMessage(message);
    const toolDraft = taskDraft ? null : toolDraftFromMessage(message);
    const intentDraft = taskDraft || toolDraft ? null : intentDraftFromMessage(message);
    const next = visible[index + 1];
    const anchor = next && next.role === "assistant" ? next.id : message.id;
    if (intentDraft) {
      const live =
        liveIntentDraft?.sourceMessageId === intentDraft.sourceMessageId ? liveIntentDraft : null;
      const confirmedIntentId =
        message.confirmedIntent ?? confirmedIntents[message.id] ?? null;
      extrasAfter.set(anchor, renderIntentDraft(live ?? intentDraft, confirmedIntentId));
      extraKeys.push(`${message.id}:intent:${confirmedIntentId ?? ""}`);
      return;
    }
    if (!taskDraft && !toolDraft) return;
    const confirmedTaskId = taskDraft
      ? (message.confirmedTask ?? confirmedDrafts[message.id] ?? null)
      : null;
    extrasAfter.set(
      anchor,
      taskDraft ? renderTaskDraft(taskDraft, confirmedTaskId) : renderToolDraft(toolDraft!),
    );
    extraKeys.push(`${message.id}:${confirmedTaskId ?? ""}`);
  });

  // Live drafts whose message is not in the history yet show at the end.
  const footer: React.ReactNode[] = [];
  if (
    liveTaskDraft &&
    !persistedIds.has(liveTaskDraft.sourceMessageId) &&
    !dismissed.has(liveTaskDraft.sourceMessageId)
  ) {
    footer.push(
      renderTaskDraft(liveTaskDraft, confirmedDrafts[liveTaskDraft.sourceMessageId] ?? null),
    );
    extraKeys.push(`live-task:${liveTaskDraft.sourceMessageId}`);
  }
  if (
    liveIntentDraft &&
    !persistedIds.has(liveIntentDraft.sourceMessageId) &&
    !dismissed.has(liveIntentDraft.sourceMessageId)
  ) {
    footer.push(
      renderIntentDraft(
        liveIntentDraft,
        confirmedIntents[liveIntentDraft.sourceMessageId] ?? null,
      ),
    );
    extraKeys.push(`live-intent:${liveIntentDraft.sourceMessageId}`);
  }
  if (liveHandoff && !persistedHandoffs.has(liveHandoff.draftId)) {
    footer.push(<HandoffCard key={`live-handoff-${liveHandoff.draftId}`} handoff={liveHandoff} />);
    extraKeys.push(`live-handoff:${liveHandoff.draftId}`);
  }
  for (const [messageId, live] of Object.entries(liveToolDrafts)) {
    if (persistedIds.has(messageId) || dismissed.has(messageId)) continue;
    footer.push(renderToolDraft(live.draft));
    extraKeys.push(`live-tool:${messageId}`);
  }

  function retryFor(message: ChatMessageView): RetryOffer | undefined {
    if (isStreaming || message.role !== "assistant") return undefined;
    if (message.status !== "partial" && message.status !== "failed") return undefined;
    const index = visible.indexOf(message);
    if (index !== visible.length - 1) return undefined;
    const prompt = visible
      .slice(0, index)
      .reverse()
      .find((m) => m.role === "user");
    if (!prompt) return undefined;
    if (message.local && turn?.awaitingReply) {
      return { note: tr.chat.attachments.stillRunning };
    }
    const files = prompt.attachments ?? [];
    if (files.some((file) => !file.available || !file.id)) {
      return { note: tr.chat.attachments.retryUnavailable };
    }
    return {
      run: () => {
        if (!selectedId || !messages.data) return;
        void sendQuestion(
          { content: prompt.content, attachments: files, drafted: null },
          { conversationId: selectedId, history: messages.data },
        );
      },
      // The same question, so the same consent (ADR-028 decision 3) -- shown.
      ...(files.length > 0
        ? {
            note: tr.chat.attachments.retryRepeats(
              files.filter((file) => file.cloud_allowed).length,
              files.length,
            ),
          }
        : {}),
    };
  }

  const list = (
    <ConversationList
      conversations={conversationList}
      selectedId={selectedId}
      onSelect={handleSelect}
      onNewChat={() => void startConversation()}
      loading={conversations.isPending}
      error={conversations.error}
      onRetry={() => void conversations.refetch()}
      disabled={isStreaming || creatingChat}
      search={
        <ConversationSearch
          workspaceId={workspaceId}
          onSelect={handleSelect}
          disabled={isStreaming || creatingChat}
        />
      }
    />
  );

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      <aside
        data-testid="conversation-column"
        className="hidden w-64 shrink-0 border-r border-border md:flex md:flex-col"
      >
        {list}
      </aside>
      {/* Below `md` the list lives in a drawer opened from the header. */}
      <Sheet open={drawerOpen} onOpenChange={setDrawerOpen}>
        <SheetContent side="left" className="w-72 max-w-[85vw] gap-0 p-0 pt-10">
          <SheetTitle className="sr-only">{tr.chat.conversations}</SheetTitle>
          {list}
        </SheetContent>
      </Sheet>

      <div
        className="relative flex min-h-0 min-w-0 flex-1 flex-col"
        data-testid="chat-column"
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        {/* An extra for the mouse; the "Ekle" button does the same. */}
        {dragging ? (
          <div
            aria-hidden
            className="pointer-events-none absolute inset-2 z-20 flex items-center justify-center rounded-lg border-2 border-dashed border-primary bg-background/80 text-sm font-medium"
          >
            {tr.chat.attachments.dropHere}
          </div>
        ) : null}
        {ackRequest ? (
          <PrivateAckDialog
            effects={ackRequest.effects}
            onNewChat={() => askInNewChat(ackRequest)}
            onProceed={() => proceedPrivately(ackRequest)}
            onCancel={() => setAckRequest(null)}
            onClosed={() => composerRef.current?.focus()}
          />
        ) : null}
        <div aria-live="polite" className="sr-only" data-testid="chat-live">
          {isStreaming
            ? (waitingNote(turn) ?? tr.chat.assistantTyping)
            : turn?.awaitingReply
              ? tr.chat.attachments.stillRunning
              : ""}
        </div>
        <ConversationHeader
          conversation={selectedConversation}
          onOpenList={() => setDrawerOpen(true)}
          onUpdate={updateConversationFor}
          actionsDisabled={isStreaming}
        />
        <ChatBrainLine />
        {selectedConversation?.personal_data ? (
          <p
            role="status"
            data-testid="personal-data-notice"
            className="mx-4 mt-3 rounded-md border border-warning/30 bg-warning-muted px-3 py-2 text-xs text-warning"
          >
            {tr.chat.personalDataNotice}
          </p>
        ) : null}
        {bannerError ? (
          <Alert variant="destructive" role="alert" className="mx-4 mt-3 w-auto">
            <AlertDescription>{bannerError}</AlertDescription>
          </Alert>
        ) : null}
        {disconnected ? (
          <Alert className="mx-4 mt-3 w-auto">
            <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
              <span>{tr.chat.disconnected}</span>
              <Button variant="outline" size="sm" onClick={refreshHistory}>
                {tr.chat.refreshHistory}
              </Button>
            </AlertDescription>
          </Alert>
        ) : null}
        {unavailable ? (
          <Alert variant="destructive" role="alert" className="mx-4 mt-3 w-auto">
            <AlertDescription>{tr.chat.unavailable}</AlertDescription>
          </Alert>
        ) : null}

        {!selectedId ? (
          <div className="flex flex-1 items-center justify-center p-6 text-center text-sm text-muted-foreground">
            {tr.chat.pickConversation}
          </div>
        ) : unavailable ? (
          <div className="flex-1" />
        ) : messages.isPending ? (
          <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 px-4 py-6">
            <Skeleton className="h-10 w-2/3 self-end" />
            <Skeleton className="h-16 w-full" />
          </div>
        ) : messages.error && !messages.data ? (
          <div className="p-4">
            <ErrorState
              error={messages.error}
              title={tr.chat.loadMessagesFailed}
              onRetry={() => void messages.refetch()}
            />
          </div>
        ) : visible.length === 0 ? (
          <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
            {tr.chat.emptyConversation}
          </div>
        ) : (
          <MessageList
            key={selectedId}
            messages={visible}
            workspaceId={workspaceId}
            renderAfter={(message) => extrasAfter.get(message.id)}
            extrasKey={extraKeys.join("|")}
            footer={footer.length > 0 ? footer : null}
            followSignal={followSignal}
            retryFor={retryFor}
            onAttachAgain={canAttach ? attachAgain : undefined}
            onToKnowledge={canAttach ? saveToKnowledge : undefined}
            onDeleteAttachment={canAttach ? askDelete : undefined}
          />
        )}

        {selectedId && !unavailable ? (
          <Composer
            value={composerValue}
            onChange={setComposerValue}
            onSend={handleSend}
            onStop={handleStop}
            isStreaming={isStreaming}
            disabled={!messages.data}
            inputRef={composerRef}
            files={
              personalWorkspace
                ? {
                    workspaceId,
                    attachments,
                    status: attachmentStatus.data ?? null,
                    canAdd: canAttach,
                    personal: personalData,
                    localOnly: selectedConversation?.local_only === true,
                  }
                : undefined
            }
          />
        ) : null}
      </div>
      {/* Here, not in the message: a bubble is replaced when its stored row arrives. */}
      {saving ? (
        <SaveToKnowledgeDialog
          workspaceId={workspaceId}
          source={saving}
          onClose={() => setSaving(null)}
        />
      ) : null}
      {deleting ? (
        <DeleteAttachmentDialog
          workspaceId={workspaceId}
          file={deleting}
          onTrashed={handleAttachmentTrashed}
          onAnnounce={({ id, name }, already) => attachments.announceTrashed(id, name, already)}
          onClose={() => setDeleting(null)}
          focusFallback={() => composerRef.current?.focus()}
        />
      ) : null}
    </div>
  );
}
