/**
 * Query keys. Every workspace-scoped key STARTS with the workspace id, so
 * switching workspace can only ever read the new workspace's cache entry
 * -- another workspace's cached rows are never rendered (there is no
 * `placeholderData: keepPreviousData` anywhere for the same reason).
 * Invalidating `[workspaceId]` drops everything cached for one workspace.
 *
 * Cross-workspace keys -- the activity summary and the approvals inbox
 * (aggregates over all of the actor's memberships) -- live under
 * `ALL_WORKSPACES`.
 */
export const ALL_WORKSPACES = "*all-workspaces*";

export const queryKeys = {
  workspace: (workspaceId: string) => [workspaceId] as const,
  agents: (workspaceId: string) => [workspaceId, "agents"] as const,
  agent: (workspaceId: string, agentId: string) => [workspaceId, "agents", agentId] as const,
  harnessJobs: (workspaceId: string) => [workspaceId, "harness", "jobs"] as const,
  harnessJob: (workspaceId: string, jobId: string) =>
    [workspaceId, "harness", "jobs", jobId] as const,
  implementationJobs: (workspaceId: string) =>
    [workspaceId, "harness", "implementation-jobs"] as const,
  implementationJob: (workspaceId: string, jobId: string) =>
    [workspaceId, "harness", "implementation-jobs", jobId] as const,
  harnessRepos: (workspaceId: string) => [workspaceId, "harness", "repos"] as const,
  pullRequest: (workspaceId: string, jobId: string) =>
    [workspaceId, "harness", "implementation-jobs", jobId, "pull-request"] as const,
  connectorBindings: (workspaceId: string) => [workspaceId, "connectors", "bindings"] as const,
  connectorReads: (workspaceId: string) => [workspaceId, "connectors", "reads"] as const,
  deployTargets: (workspaceId: string) => [workspaceId, "deploys", "targets"] as const,
  deployTargetHead: (workspaceId: string, targetId: string) =>
    [workspaceId, "deploys", "targets", targetId, "head"] as const,
  deployRuns: (workspaceId: string) => [workspaceId, "deploys", "runs"] as const,
  deployRun: (workspaceId: string, runId: string) =>
    [workspaceId, "deploys", "runs", runId] as const,
  trashTasks: (workspaceId: string) => [workspaceId, "trash", "tasks"] as const,
  trashDocuments: (workspaceId: string) => [workspaceId, "trash", "documents"] as const,
  trashFlows: (workspaceId: string) => [workspaceId, "trash", "flows"] as const,
  trashCredentials: (workspaceId: string) => [workspaceId, "trash", "credentials"] as const,
  trashFeeds: (workspaceId: string) => [workspaceId, "trash", "feeds"] as const,
  trashIntents: (workspaceId: string) => [workspaceId, "trash", "intents"] as const,
  trashBrowserHosts: (workspaceId: string) => [workspaceId, "trash", "browser-hosts"] as const,
  trashAttachments: (workspaceId: string) => [workspaceId, "trash", "attachments"] as const,
  // Phase 22 D10: limits and model availability; `personal` = for a
  // conversation that already holds personal data.
  attachmentStatus: (workspaceId: string, personal: boolean) =>
    [workspaceId, "attachments", "status", personal] as const,
  // Phase 19 D7: generated images (`trashed` = the trash view) and the form's options.
  mediaImages: (workspaceId: string, trashed: boolean) =>
    [workspaceId, "media", "images", trashed ? "trash" : "live"] as const,
  mediaOptions: (workspaceId: string) => [workspaceId, "media", "options"] as const,
  // Phase 7 D12: the Workshop pack (the nav probe is cross-workspace: the
  // pack is on or off for the whole installation).
  workshopProbe: () => [ALL_WORKSPACES, "workshop", "probe"] as const,
  workshop: (workspaceId: string) => [workspaceId, "workshop"] as const,
  workshopStatus: (workspaceId: string) => [workspaceId, "workshop", "status"] as const,
  workshopBuilds: (workspaceId: string, kind: string) =>
    [workspaceId, "workshop", "builds", "list", kind] as const,
  workshopBuild: (workspaceId: string, buildId: string) =>
    [workspaceId, "workshop", "builds", buildId] as const,
  workshopVersions: (workspaceId: string, buildId: string) =>
    [workspaceId, "workshop", "builds", buildId, "versions"] as const,
  workshopVersion: (workspaceId: string, buildId: string, number: number) =>
    [workspaceId, "workshop", "builds", buildId, "versions", number] as const,
  workshopMesh: (workspaceId: string, buildId: string, number: number) =>
    [workspaceId, "workshop", "builds", buildId, "versions", number, "mesh"] as const,
  workshopReceipt: (workspaceId: string, buildId: string) =>
    [workspaceId, "workshop", "builds", buildId, "receipt"] as const,
  workshopCall: (workspaceId: string, callId: string) =>
    [workspaceId, "workshop", "calls", callId] as const,
  // Phase 7b D4: the live voice drafts strip.
  workshopDrafts: (workspaceId: string) => [workspaceId, "workshop", "drafts"] as const,
  workshopFinishes: (workspaceId: string, buildId: string) =>
    [workspaceId, "workshop", "builds", buildId, "finishes"] as const,
  // Phase 7b D12: the "from the media library" chooser in the reference picker.
  workshopMediaChooser: (workspaceId: string) => [workspaceId, "workshop", "media-chooser"] as const,
  conversations: (workspaceId: string) => [workspaceId, "conversations"] as const,
  messages: (workspaceId: string, conversationId: string) =>
    [workspaceId, "conversations", conversationId, "messages"] as const,
  // Phase 17 D6: the /chat search box (the caller's own conversations).
  conversationSearch: (workspaceId: string, q: string) =>
    [workspaceId, "conversations", "search", q] as const,
  telegramLinkStatus: (workspaceId: string) =>
    [workspaceId, "integrations", "telegram", "link-status"] as const,
  // Phase 23 D9: one limit and one brain for the whole installation.
  brainStatus: () => [ALL_WORKSPACES, "brain", "status"] as const,
  // Phase 23 D10: the six setup items of the installation.
  setup: () => [ALL_WORKSPACES, "setup"] as const,
  // Phase 23 D11: always the owner's personal workspace, which the backend picks.
  intro: () => [ALL_WORKSPACES, "memory", "intro"] as const,
  schedules: (workspaceId: string) => [workspaceId, "proactive", "schedules"] as const,
  activitySummary: () => [ALL_WORKSPACES, "activity", "summary"] as const,
  // The cross-workspace approvals inbox (Phase 4 branch 5): one aggregate
  // over every membership, like the activity summary. Invalidating
  // `allApprovals()` refreshes the inbox under every filter and every
  // cached request detail.
  allApprovals: () => [ALL_WORKSPACES, "approvals"] as const,
  approvalInbox: (filters: Record<string, string>) =>
    [ALL_WORKSPACES, "approvals", "inbox", filters] as const,
  approvalDetail: (requestId: string) => [ALL_WORKSPACES, "approvals", "detail", requestId] as const,
  // Phase 8A branch 6. The morning card and the coding sessions span every
  // workspace the owner is in (the backend groups/labels each row by
  // workspace); the self anchors are repository text, not workspace data.
  learningDigest: () => [ALL_WORKSPACES, "memory", "learning", "digest"] as const,
  codingSessions: () => [ALL_WORKSPACES, "memory", "sessions"] as const,
  selfSources: () => [ALL_WORKSPACES, "memory", "self-sources"] as const,
  ingestionSources: (workspaceId: string) => [workspaceId, "memory", "ingestion", "sources"] as const,
  ingestionSource: (workspaceId: string, sourceId: string) =>
    [workspaceId, "memory", "ingestion", "sources", sourceId] as const,
  mappingRules: (workspaceId: string, sourceId: string) =>
    [workspaceId, "memory", "ingestion", "sources", sourceId, "rules"] as const,
  scrubTerms: (workspaceId: string) => [workspaceId, "memory", "ingestion", "scrub-terms"] as const,
  // Phase 8B branch 9: the temporal graph (per workspace) and the eval runs
  // (they live in the owner's personal workspace; one cross-workspace list).
  graph: (workspaceId: string) => [workspaceId, "memory", "graph"] as const,
  graphEntities: (workspaceId: string, q: string, kind: string) =>
    [workspaceId, "memory", "graph", "entities", { q, kind }] as const,
  graphEntity: (workspaceId: string, entityId: string) =>
    [workspaceId, "memory", "graph", "entity", entityId] as const,
  graphEntityFacts: (workspaceId: string, entityId: string, asOf: string) =>
    [workspaceId, "memory", "graph", "entity", entityId, "facts", asOf] as const,
  graphifyRuns: (workspaceId: string) => [workspaceId, "harness", "graphify-runs"] as const,
  evalRuns: () => [ALL_WORKSPACES, "memory", "evals", "runs"] as const,
  coreBlocks: (workspaceId: string) => [workspaceId, "memory", "core-blocks"] as const,
  coreBlockVersions: (workspaceId: string, label: string) =>
    [workspaceId, "memory", "core-blocks", label, "versions"] as const,
};
