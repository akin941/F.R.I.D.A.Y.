"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, Download, X } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { DraftStrip } from "@/components/workshop/DraftStrip";
import { FinishPanel } from "@/components/workshop/FinishPanel";
import { PartList } from "@/components/workshop/PartList";
import { PromptBox } from "@/components/workshop/PromptBox";
import { ReferencePicker } from "@/components/workshop/ReferencePicker";
import { ReceiptPanel } from "@/components/workshop/ReceiptPanel";
import { RenameForm, Shelf, useBuildListsRefresh } from "@/components/workshop/Shelf";
import { VersionTimeline } from "@/components/workshop/VersionTimeline";
import { WorkshopStage } from "@/components/workshop/WorkshopStage";
import { useWorkspace } from "@/contexts/workspace-context";
import { ApiError, errorMessage } from "@/lib/api-client";
import { messageForError } from "@/lib/i18n/error-codes";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { cn } from "@/lib/utils";
import {
  exportUrl,
  fetchBuild,
  fetchCall,
  fetchDraft,
  fetchMesh,
  fetchReceipt,
  fetchStatus,
  fetchVersion,
  fetchVersions,
  formatUsd,
  isFinalStatus,
  isPermanentApiError,
  isUuid,
  pollDelay,
  revertTo,
  startCall,
  updateBuild,
} from "@/lib/workshop/api";
import { DEFAULT_MAX_TRIANGLES, MeshRefused, decodeMesh, type DecodedMesh } from "@/lib/workshop/mesh";
import type {
  StageSnapshot,
  WorkshopBuild,
  WorkshopCall,
  WorkshopMode,
  WorkshopReference,
  WorkshopSpec,
} from "@/lib/workshop/types";

const copy = tr.workshop;

/**
 * `draftId` (Phase 7b D12): `/workshop?draft=<uuid>`, a voice draft to put
 * in the prompt box -- fetched once, never sent (only "Gönder" sends).
 */
/** `POST calls` refused the named voice draft (no longer live). */
function isDraftRefusal(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 400 &&
    (error.body as Record<string, unknown>).reason === "draft"
  );
}

export function WorkshopView({ draftId = null }: { draftId?: string | null } = {}) {
  const { activeWorkspace } = useWorkspace();
  if (!activeWorkspace) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
        {tr.common.noWorkspace}
      </div>
    );
  }
  if (activeWorkspace.type !== "personal") {
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
        <PageHeader title={copy.title} />
        <p className="text-sm text-muted-foreground">{copy.personalOnly}</p>
      </div>
    );
  }
  return <Workshop key={activeWorkspace.id} workspaceId={activeWorkspace.id} draftId={draftId} />;
}

/** A call's outcome as one Turkish sentence (code message + D3 reason). */
export function callOutcomeMessage(call: WorkshopCall): string {
  if (call.status === "succeeded" && call.result_version) return copy.call.done(call.result_version);
  const base = call.error_code ? messageForError(call.error_code, 400) : copy.call.failed;
  const reason = call.error_reason ? copy.reasons[call.error_reason] : undefined;
  return reason ? `${base} ${copy.call.reason(reason)}` : base;
}

/**
 * "Atölye" (Phase 7 brief D12, ADR-026): the prompt box, the stage, the
 * part list, the version timeline, the shelf, the cost receipt and the
 * downloads. Only the prompt box's send button spends money (`POST
 * calls`); everything else reads or makes a confirm-class in-app write.
 * A 404 from the status probe means the pack is off.
 */
function Workshop({ workspaceId, draftId }: { workspaceId: string; draftId: string | null }) {
  const queryClient = useQueryClient();
  const refreshLists = useBuildListsRefresh(workspaceId);
  const [openBuildId, setOpenBuildId] = useState<string | null>(null);
  const [viewingNumber, setViewingNumber] = useState<number | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [activeCallId, setActiveCallId] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [callError, setCallError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [newLocal, setNewLocal] = useState(false);
  // Phase 7b D9: the picture attached to the next (new) build, if any.
  const [picture, setPicture] = useState<WorkshopReference | null>(null);
  // Phase 7b D12: the stage fills it with its snapshot() (the studio finish).
  const snapshotRef = useRef<StageSnapshot | null>(null);
  // ...and says when it has (the scene mounts after the stage appears).
  const [snapshotReady, setSnapshotReady] = useState(false);
  const [localBusy, setLocalBusy] = useState(false);
  const [renaming, setRenaming] = useState(false);
  // Phase 7b D12: the voice draft in the prompt box (from `?draft=` or the
  // strip). Its text is only ever the box's value; sending names it.
  const linkedDraft = isUuid(draftId) ? draftId : null;
  const [linkedSeen, setLinkedSeen] = useState(linkedDraft);
  const [openDraftId, setOpenDraftId] = useState<string | null>(linkedDraft);
  if (linkedDraft !== linkedSeen) {
    setLinkedSeen(linkedDraft);
    if (linkedDraft) setOpenDraftId(linkedDraft);
  }
  const resumed = useRef(false);
  const handledCalls = useRef(new Set<string>());

  const status = useQuery({
    queryKey: queryKeys.workshopStatus(workspaceId),
    queryFn: () => fetchStatus(workspaceId),
    retry: false,
  });

  // Resume polling a call that was in flight when the page opened.
  useEffect(() => {
    const call = status.data?.in_flight_call;
    if (resumed.current || !status.data) return;
    resumed.current = true;
    /* eslint-disable react-hooks/set-state-in-effect -- a one-time sync from the first status read */
    if (call) {
      setActiveCallId(call.id);
      setOpenBuildId((current) => current ?? call.build);
    }
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [status.data]);

  const draft = useQuery({
    queryKey: [...queryKeys.workshopDrafts(workspaceId), openDraftId ?? "-"],
    queryFn: () => fetchDraft(openDraftId!, workspaceId),
    enabled: openDraftId !== null && status.isSuccess,
    retry: false,
    staleTime: Infinity,
  });
  const prefill =
    draft.data && draft.data.id === openDraftId
      ? { key: draft.data.id, text: draft.data.text, notice: copy.drafts.prefilled }
      : null;
  const draftMissing = openDraftId !== null && draft.isError;
  // A draft that stopped being live between the prefill and "Gönder" (it
  // expired or was dismissed elsewhere): the backend answers `invalid`
  // with reason "draft". The text stays in the box; the next send omits it.
  const [draftGone, setDraftGone] = useState(false);

  const build = useQuery({
    queryKey: queryKeys.workshopBuild(workspaceId, openBuildId ?? "-"),
    queryFn: () => fetchBuild(openBuildId!),
    enabled: openBuildId !== null,
  });
  const versions = useQuery({
    queryKey: queryKeys.workshopVersions(workspaceId, openBuildId ?? "-"),
    queryFn: () => fetchVersions(openBuildId!),
    enabled: openBuildId !== null,
  });
  const receipt = useQuery({
    queryKey: queryKeys.workshopReceipt(workspaceId, openBuildId ?? "-"),
    queryFn: () => fetchReceipt(openBuildId!),
    enabled: openBuildId !== null,
  });

  const openBuild = build.data && build.data.id === openBuildId ? build.data : null;
  const currentNumber = openBuild?.current_version?.number ?? null;
  const shownNumber = viewingNumber ?? currentNumber;

  const version = useQuery({
    queryKey: queryKeys.workshopVersion(workspaceId, openBuildId ?? "-", shownNumber ?? 0),
    queryFn: () => fetchVersion(openBuildId!, shownNumber!),
    enabled: openBuildId !== null && shownNumber !== null,
    staleTime: Infinity,
  });
  const mesh = useQuery({
    queryKey: queryKeys.workshopMesh(workspaceId, openBuildId ?? "-", shownNumber ?? 0),
    queryFn: () => fetchMesh(openBuildId!, shownNumber!),
    enabled: openBuildId !== null && shownNumber !== null,
    staleTime: Infinity,
  });

  const maxTriangles = status.data?.caps.max_triangles ?? DEFAULT_MAX_TRIANGLES;
  const decoded = useMemo((): DecodedMesh | "too_large" | "invalid" | null => {
    if (!mesh.data) return null;
    try {
      return decodeMesh(mesh.data, maxTriangles);
    } catch (err) {
      return err instanceof MeshRefused && err.reason === "triangles" ? "too_large" : "invalid";
    }
  }, [mesh.data, maxTriangles]);
  const skipped = useMemo(
    () => new Set(decoded && typeof decoded === "object" ? decoded.skipped.map((s) => s.id) : []),
    [decoded],
  );

  const call = useQuery({
    queryKey: queryKeys.workshopCall(workspaceId, activeCallId ?? "-"),
    queryFn: () => fetchCall(activeCallId!),
    enabled: activeCallId !== null,
    // A permanent 4xx (the call is gone, the session is not the owner's) is
    // never retried; a network error or a 5xx is, and the poll goes on.
    retry: (failureCount, error) => failureCount < 2 && !isPermanentApiError(error),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (data && isFinalStatus(data.status)) return false;
      if (isPermanentApiError(query.state.error)) return false;
      return pollDelay(query.state.dataUpdateCount + query.state.errorUpdateCount);
    },
    // The poll keeps going while the tab is hidden: a call's result must land.
    refetchIntervalInBackground: true,
  });

  // A permanent 4xx while polling: stop, forget the call, say so.
  const pollError = call.error;
  useEffect(() => {
    if (activeCallId === null || !isPermanentApiError(pollError)) return;
    /* eslint-disable react-hooks/set-state-in-effect -- the poll's terminal error, once */
    setActiveCallId(null);
    setAnnouncement("");
    setCallError(copy.call.pollStopped);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [pollError, activeCallId]);

  const inFlight = activeCallId !== null || Boolean(status.data?.in_flight_call);

  function refreshBuild(buildId: string) {
    void queryClient.invalidateQueries({ queryKey: queryKeys.workshopBuild(workspaceId, buildId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.workshopVersions(workspaceId, buildId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.workshopReceipt(workspaceId, buildId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.workshopStatus(workspaceId) });
    refreshLists();
  }

  // A call reached a final state (seen by the effect below, once): follow a
  // classify call's follow-up, open the result, announce the outcome,
  // refresh the receipt.
  function finished(data: WorkshopCall) {
    if (handledCalls.current.has(data.id)) return;
    handledCalls.current.add(data.id);
    refreshBuild(data.build);
    if (data.follow_up) {
      setOpenBuildId(data.build);
      setActiveCallId(data.follow_up);
      return;
    }
    setActiveCallId(null);
    if (data.status === "succeeded" && data.result_version) {
      setOpenBuildId(data.build);
      setViewingNumber(null);
      setSelected(null);
      setCallError(null);
      setAnnouncement(callOutcomeMessage(data));
    } else {
      setCallError(callOutcomeMessage(data));
      setAnnouncement("");
    }
  }

  // Handled once per call (`finished` is idempotent), in an effect keyed on
  // the call and its status -- never inside the query function, so a fetch
  // never sets component state.
  const callData = call.data;
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- a sync from the poll's (external) query state, once per call
    if (callData && isFinalStatus(callData.status)) finished(callData);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the call and its status only
  }, [callData?.id, callData?.status]);

  function open(buildRow: WorkshopBuild) {
    queryClient.setQueryData(queryKeys.workshopBuild(workspaceId, buildRow.id), buildRow);
    setOpenBuildId(buildRow.id);
    setViewingNumber(null);
    setSelected(null);
    setRenaming(false);
    setActionError(null);
  }

  function changed(row: WorkshopBuild) {
    queryClient.setQueryData(queryKeys.workshopBuild(workspaceId, row.id), row);
    refreshLists();
    if (row.id === openBuildId && row.deleted_at) setOpenBuildId(null);
  }

  async function send({ text, mode }: { text: string; mode: WorkshopMode }) {
    const local = openBuild && mode !== "new" ? openBuild.provider_class === "local" : newLocal;
    let started;
    try {
      started = await startCall(
        {
          text,
          mode,
          build: openBuild && !openBuild.deleted_at ? openBuild.id : null,
          provider_class: local ? "local" : "any",
          draft: prefill ? prefill.key : null,
          reference: picture ? picture.id : null,
        },
        workspaceId,
      );
    } catch (err) {
      if (prefill && isDraftRefusal(err)) {
        setOpenDraftId(null);
        setDraftGone(true);
        void queryClient.invalidateQueries({ queryKey: queryKeys.workshopDrafts(workspaceId) });
      }
      throw err;
    }
    setDraftGone(false);
    // The picture now belongs to the build the call started.
    setPicture(null);
    if (prefill) {
      // The draft is used now; the strip drops it.
      setOpenDraftId(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.workshopDrafts(workspaceId) });
    }
    setCallError(null);
    setAnnouncement(copy.call.working(copy.call.kinds[started.kind] ?? started.kind));
    setActiveCallId(started.id);
    if (started.build !== openBuildId) {
      setOpenBuildId(started.build);
      setViewingNumber(null);
      setSelected(null);
    }
    void queryClient.invalidateQueries({ queryKey: queryKeys.workshopStatus(workspaceId) });
    refreshLists();
  }

  async function setLocal(local: boolean) {
    if (!openBuild) {
      setNewLocal(local);
      return;
    }
    setLocalBusy(true);
    setActionError(null);
    try {
      changed(await updateBuild(openBuild.id, { provider_class: local ? "local" : "any" }));
    } catch (err) {
      setActionError(errorMessage(err, copy.prompt.localOnlyFailed));
    } finally {
      setLocalBusy(false);
    }
  }

  async function revert(number: number) {
    if (!openBuild) return;
    setActionError(null);
    try {
      const result = await revertTo(openBuild.id, number);
      changed(result.build);
      setViewingNumber(null);
      setAnnouncement(copy.versions.reverted(result.version.number));
      refreshBuild(openBuild.id);
    } catch (err) {
      setActionError(errorMessage(err, copy.versions.revertFailed));
    }
  }

  async function toggleShelf() {
    if (!openBuild) return;
    setActionError(null);
    try {
      changed(await updateBuild(openBuild.id, { on_shelf: !openBuild.on_shelf }));
    } catch (err) {
      setActionError(errorMessage(err, copy.build.shelfFailed));
    }
  }

  if (status.isError) {
    const off = status.error instanceof ApiError && status.error.status === 404;
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
        <PageHeader title={copy.title} />
        {off ? (
          <EmptyState icon={Box} title={copy.disabled} description={copy.disabledHint} />
        ) : (
          <ErrorState
            error={status.error}
            title={copy.loadFailed}
            onRetry={() => void status.refetch()}
            retrying={status.isFetching}
          />
        )}
      </div>
    );
  }
  if (status.isPending) {
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
        <PageHeader title={copy.title} description={copy.description} />
        <Skeleton className="h-96 w-full" />
      </div>
    );
  }

  const caps = status.data.caps;
  const spec = version.data?.spec ?? null;
  const stl = openBuild && shownNumber ? exportUrl(openBuild.id, shownNumber, "stl") : null;
  const json = openBuild && shownNumber ? exportUrl(openBuild.id, shownNumber, "json") : null;
  const title = openBuild ? openBuild.title || copy.untitled : null;

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      <PageHeader title={copy.title} description={copy.description} />

      <p role="status" aria-live="polite" className="sr-only" data-testid="workshop-live">
        {announcement}
      </p>
      <p aria-live="polite" className="sr-only" data-testid="workshop-receipt-live">
        {openBuild && receipt.data?.build === openBuild.id
          ? copy.receipt.updated(formatUsd(receipt.data.total_usd))
          : ""}
      </p>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_24rem]">
        <div className="flex min-w-0 flex-col gap-6">
          <Card>
            <CardContent className="flex flex-col gap-4">
              {openBuild ? (
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 flex-col gap-1">
                    <h2 className="truncate text-lg font-semibold" data-testid="workshop-build-title">
                      {title}
                    </h2>
                    {shownNumber ? (
                      <p className="text-xs text-muted-foreground">
                        {copy.versions.number(shownNumber)}
                        {shownNumber === currentNumber ? ` · ${copy.versions.current}` : null}
                      </p>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {!renaming ? (
                      <Button variant="outline" size="sm" onClick={() => setRenaming(true)}>
                        {copy.build.rename}
                      </Button>
                    ) : null}
                    <Button variant="outline" size="sm" aria-pressed={openBuild.on_shelf} onClick={() => void toggleShelf()}>
                      {openBuild.on_shelf ? copy.build.unshelve : copy.build.shelve}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        setOpenBuildId(null);
                        setViewingNumber(null);
                        setSelected(null);
                      }}
                    >
                      <X aria-hidden />
                      {copy.build.close}
                    </Button>
                  </div>
                  {renaming ? (
                    <div className="w-full">
                      <RenameForm
                        initial={openBuild.title}
                        onCancel={() => setRenaming(false)}
                        onSave={async (value) => {
                          changed(await updateBuild(openBuild.id, { title: value }));
                          setRenaming(false);
                        }}
                      />
                    </div>
                  ) : null}
                  {!openBuild.on_shelf ? (
                    <p className="w-full text-xs text-muted-foreground">
                      {copy.build.shelfHint(caps.unsaved_retention_days)}
                    </p>
                  ) : null}
                </div>
              ) : null}

              {callError ? (
                <Alert variant="destructive" role="alert">
                  <AlertDescription>{callError}</AlertDescription>
                </Alert>
              ) : null}
              {actionError ? (
                <Alert variant="destructive" role="alert">
                  <AlertDescription>{actionError}</AlertDescription>
                </Alert>
              ) : null}
              {activeCallId ? (
                <p className="text-sm text-muted-foreground" data-testid="workshop-call-progress">
                  {call.data
                    ? `${copy.call.kinds[call.data.kind] ?? call.data.kind} · ${copy.call.statuses[call.data.status] ?? call.data.status}`
                    : copy.call.statuses.pending}
                  {call.isError ? ` — ${copy.call.pollFailed}` : null}
                </p>
              ) : null}

              <StageArea
                hasBuild={openBuild !== null}
                unfinished={openBuild?.unfinished ?? false}
                loading={(version.isPending || mesh.isPending) && shownNumber !== null}
                failed={version.isError || mesh.isError}
                decoded={decoded}
                spec={spec}
                selected={selected}
                snapshotRef={snapshotRef}
                onSnapshotReady={setSnapshotReady}
              />

              {stl && json ? (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{copy.downloads.heading}</span>
                  <Button asChild variant="outline" size="sm">
                    <a href={stl} download aria-label={copy.downloads.stlLabel(shownNumber!)}>
                      <Download aria-hidden />
                      {copy.downloads.stl}
                    </a>
                  </Button>
                  <Button asChild variant="outline" size="sm">
                    <a href={json} download aria-label={copy.downloads.jsonLabel(shownNumber!)}>
                      <Download aria-hidden />
                      {copy.downloads.json}
                    </a>
                  </Button>
                </div>
              ) : null}
            </CardContent>
          </Card>

          {spec ? (
            <Card>
              <CardContent>
                <PartList parts={spec.parts} skipped={skipped} selected={selected} onSelect={setSelected} />
              </CardContent>
            </Card>
          ) : null}
        </div>

        <div className="flex min-w-0 flex-col gap-6">
          <Card>
            <CardContent className="flex flex-col gap-3">
              {draftGone ? (
                <p role="status" className="text-sm text-muted-foreground" data-testid="workshop-draft-gone">
                  {copy.drafts.gone}
                </p>
              ) : null}
              {draftMissing ? (
                <p role="status" className="text-sm text-muted-foreground" data-testid="workshop-draft-missing">
                  {copy.drafts.notFound}
                </p>
              ) : null}
              <PromptBox
                maxChars={caps.max_prompt_chars}
                canChange={currentNumber !== null}
                inFlight={inFlight}
                local={openBuild ? openBuild.provider_class === "local" : newLocal}
                localBusy={localBusy}
                onLocalChange={(value) => void setLocal(value)}
                onSend={send}
                prefill={prefill}
                lockNew={picture !== null}
                picture={
                  <ReferencePicker
                    workspaceId={workspaceId}
                    value={picture}
                    onChange={setPicture}
                    disabled={inFlight}
                    vision={status.data.vision}
                  />
                }
              />
              <DraftStrip
                workspaceId={workspaceId}
                openDraftId={openDraftId}
                onOpen={setOpenDraftId}
                onDismissed={(id) => setOpenDraftId((current) => (current === id ? null : current))}
              />
            </CardContent>
          </Card>

          {openBuild ? (
            <Card>
              <CardContent>
                {versions.isError && !versions.data ? (
                  <ErrorState
                    error={versions.error}
                    title={copy.versions.loadFailed}
                    onRetry={() => void versions.refetch()}
                    retrying={versions.isFetching}
                  />
                ) : versions.data ? (
                  <VersionTimeline
                    versions={versions.data.versions}
                    currentNumber={currentNumber}
                    viewing={shownNumber}
                    disabled={inFlight}
                    onView={(n) => {
                      setViewingNumber(n === currentNumber ? null : n);
                      setSelected(null);
                    }}
                    onRevert={revert}
                  />
                ) : (
                  <Skeleton className="h-24 w-full" />
                )}
              </CardContent>
            </Card>
          ) : null}

          {openBuild && !openBuild.unfinished ? (
            <Card>
              <CardContent>
                <FinishPanel
                  workspaceId={workspaceId}
                  buildId={openBuild.id}
                  versionNumber={shownNumber}
                  options={status.data.finish}
                  snapshotRef={snapshotRef}
                  stageReady={snapshotReady && spec !== null && decoded !== null && typeof decoded === "object"}
                />
              </CardContent>
            </Card>
          ) : null}

          {openBuild ? (
            <Card>
              <CardContent>
                {receipt.isError && !receipt.data ? (
                  <ErrorState
                    error={receipt.error}
                    title={copy.receipt.loadFailed}
                    onRetry={() => void receipt.refetch()}
                    retrying={receipt.isFetching}
                  />
                ) : receipt.data ? (
                  <ReceiptPanel receipt={receipt.data} />
                ) : (
                  <Skeleton className="h-24 w-full" />
                )}
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardContent>
              <Shelf
                workspaceId={workspaceId}
                openBuildId={openBuildId}
                trashDays={caps.trash_retention_days}
                onOpen={open}
                onChanged={changed}
              />
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}

function StageArea({
  hasBuild,
  unfinished,
  loading,
  failed,
  decoded,
  spec,
  selected,
  snapshotRef,
  onSnapshotReady,
}: {
  hasBuild: boolean;
  unfinished: boolean;
  loading: boolean;
  failed: boolean;
  decoded: DecodedMesh | "too_large" | "invalid" | null;
  spec: WorkshopSpec | null;
  selected: string | null;
  snapshotRef: React.RefObject<StageSnapshot | null>;
  onSnapshotReady: (ready: boolean) => void;
}) {
  const stage = copy.stage;
  const box = "flex aspect-[4/3] w-full items-center justify-center rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground sm:aspect-[16/10]";
  if (!hasBuild) return <div className={box}>{stage.empty}</div>;
  if (unfinished) return <div className={box}>{stage.unfinished}</div>;
  if (failed || decoded === "invalid") {
    return (
      <div className={box} role="alert">
        {stage.meshFailed}
      </div>
    );
  }
  if (decoded === "too_large") {
    return (
      <div className={box} role="alert">
        {stage.tooLarge}
      </div>
    );
  }
  if (loading || !decoded || !spec) {
    return (
      <div className={box} aria-busy="true">
        {stage.loading}
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      {decoded.skipped.length > 0 ? (
        <p role="alert" className="text-sm text-destructive">
          {stage.skipped(decoded.skipped.length)}
        </p>
      ) : null}
      <WorkshopStage
        spec={spec}
        mesh={decoded}
        selected={selected}
        snapshotRef={snapshotRef}
        onSnapshotReady={onSnapshotReady}
      />
    </div>
  );
}
