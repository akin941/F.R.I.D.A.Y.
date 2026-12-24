"""The closed set of stable error codes the API emits (Phase 4 branch 3).

Every API error body carries a `code` from this set next to the legacy
English `detail`. Clients key their own (Turkish) messages off `code` and
must never show `detail` except as a technical detail.

This module is the single source of truth for the vocabulary:

- `core.tests.test_error_codes` enumerates every code the backend can emit
  (the generic ones below plus each domain exception class's `code`) and
  asserts it is listed here;
- the frontend's catalog test reads THIS FILE and asserts every code has a
  Turkish entry in `frontend/src/lib/i18n/tr.ts`.

Keep it a flat literal: the frontend test parses the quoted strings.
Adding a code = add it here + a Turkish message in the frontend catalog.
"""

# Generic codes: DRF's own `default_code` values (validation, auth,
# throttling, routing), plus the status-derived fallbacks
# `core.api_errors` assigns to hand-built error responses.
GENERIC_ERROR_CODES = frozenset(
    {
        "invalid",
        "parse_error",
        "authentication_failed",
        "not_authenticated",
        "permission_denied",
        # `core.permissions.IsWebChannel` / `IsOwner` (Phase 4 branch 2).
        "channel_forbidden",
        "owner_required",
        # A valid PAT of the wrong `kind` for the endpoint (Phase 4 branch 6:
        # an `openai` token on a CLI surface, or a `cli` token on the facade).
        "token_kind_forbidden",
        "not_found",
        "method_not_allowed",
        "not_acceptable",
        "unsupported_media_type",
        "throttled",
        "throttle_backend_unavailable",
        # The node voice backstops (Phase 11 D11/D12): `default_code`s of
        # the `accounts.voice_live` API exceptions.
        "voice.trigger_invalid",
        "voice.always_on_not_permitted",
        "voice.live_muted",
        # simplejwt puts this in the body itself for a bad/expired JWT.
        "token_not_valid",
        "conflict",
        "error",
        "service_unavailable",
    }
)

# Domain codes, emitted by the per-app `_service_error_response` helpers
# from the domain exception's `code` attribute.
DOMAIN_ERROR_CODES = frozenset(
    {
        "approval.permission_denied",
        "approval.agent_forbidden",
        "approval.channel_forbidden",
        "approval.invalid_transition",
        "approval.expired",
        "connector.permission_denied",
        "connector.invalid_transition",
        # Phase 17 D4: the owner's browser allowlist.
        "browser_host.invalid",
        "browser_host.conflict",
        "agent.permission_denied",
        "agent.invalid_transition",
        "deploy.permission_denied",
        "deploy.invalid_transition",
        "deploy.ci_required",
        "harness.permission_denied",
        "harness.invalid_transition",
        "harness.skill_not_attachable",
        # Phase 18 D4: a learned (knowledge) skill is never mounted.
        "harness.knowledge_skill_not_attachable",
        # `github_open_pr` from a pushed job (Phase 5 branch 5).
        "harness.pull_request_not_ready",
        "harness.pull_request_exists",
        "harness.github_unavailable",
        "knowledge.permission_denied",
        "knowledge.duplicate",
        "knowledge.invalid_upload",
        "memory.permission_denied",
        "memory.invalid_transition",
        "memory.duplicate",
        "memory.changed",
        "memory.seen_required",
        # Core memory blocks (Phase 8A branch 2, D7).
        "memory.core_block.permission_denied",
        "memory.core_block.invalid",
        "memory.core_block.stale_version",
        "memory.core_block.weekly_cap",
        # The temporal graph (Phase 8B branch 1, D2/D3).
        "memory.graph.invalid",
        "memory.graph.permission_denied",
        "memory.graph.supersede_order",
        "memory.graph.supersede_target_changed",
        "memory.graph.system_row",
        "task.permission_denied",
        "task.invalid_transition",
        "task.draft_already_confirmed",
        # The voice endpoints (Phase 6 branch 2, `voice.services`).
        "voice.unsupported_audio",
        "voice.upload_too_large",
        "voice.no_local_provider",
        "voice.stt_failed",
        "voice.tts_failed",
        "voice.budget_exceeded",
        # SKILL.md instruction skills (Phase 12 branch 5, D13/D14).
        "skill.invalid",
        "skill.bundle_refused",
        "skill.bundle_too_large",
        "skill.host_execution_refused",
        "skill.version_changed",
        "skill.invalid_state",
        "skill.limit",
        "skill.name_mismatch",
        # The static skill scanner (Phase 18 D2, ADR-022).
        "skill.scan_dangerous",
        "skill.scan_unacknowledged",
        # Knowledge skills from `/öğren` (Phase 18 D4, ADR-022 decision 3).
        "skill.knowledge_reference_changed",
        "skill.learn_limit",
        "skill.learn_unsupported_file",
        # Standing intents (Phase 18 D6, ADR-022 decision 5).
        "intent.invalid",
        "intent.permission_denied",
        "intent.subject_invalid",
        "intent.limit",
        "intent.invalid_transition",
        "intent.draft_already_confirmed",
        # The learning timeline (Phase 18 D7).
        "journey.invalid",
        "journey.permission_denied",
        # Wake-route aliases (Phase 12 branch 3, D8).
        "wake_alias.unknown_route",
        "wake_alias.invalid_length",
        "wake_alias.conflict",
        "wake_alias.limit",
        # Rooms and node labels (Phase 13 branch 1, D2/D3).
        "label.invalid",
        "label.limit",
        "label.conflict",
        "label.unknown_room",
        "room.in_use",
        # The Home Assistant entity allowlist (Phase 13 branch 5, D11).
        "ha_entity.invalid",
        "ha_entity.not_allowed",
        "ha_entity.conflict",
        "ha_entity.read_failed",
        # The credential vault and the owner's feeds (Phase 15 D2/D4).
        "credential.invalid",
        "credential.conflict",
        "credential_key_missing",
        "feed.invalid",
        "feed.conflict",
        # The direct media class (Phase 13b branch 1b, ADR-018 D5/D6).
        "ha_entity.direct_not_allowed",
        "ha_direct.invalid",
        "workspace.permission_denied",
        # Channels (Phase 16 D1/D2/D8).
        "channel.invalid",
        "channel.permission_denied",
        "channel.conflict",
        "channel.pairing_not_pending",
        "channel.pairing_code_mismatch",
        "channel.pairing_locked",
        # Chat attachments (Phase 22 branch 1, D11). `attachment_invalid`
        # carries a closed `reason`.
        "attachments_disabled",
        "attachment_personal_only",
        "attachment_not_found",
        "attachment_invalid",
        "attachment_unsupported_type",
        "attachment_too_large",
        "attachment_daily_cap",
        "attachment_storage_full",
        # ... in a message (branch 2, D3-D6); the last five also as the
        # `error_type` of the SSE error.
        "attachment_not_supported_here",
        "attachment_too_many",
        "attachment_private_ack_required",
        "attachment_vision_required",
        "attachment_local_model_required",
        "attachment_personal_model_required",
        "attachment_model_cooling",
        # Phase 23: the conversation holds a file kept from the cloud.
        "conversation_local_only",
        "no_provider",
        # Branch 4a: one PDF is read at a time.
        "attachment_busy",
        # Branch 5 (D9): a document's text into the knowledge base.
        "attachment_not_a_document",
        "attachment_cloud_confirm_required",
    }
)

# Module-pack codes (ADR-002, ADR-026): emitted by the module packs (`backend/apps`).
# Strings only -- the kernel never imports a pack; each code lands in the
# branch that defines the exception class emitting it (Phase 7 brief D8),
# and the pack's own tests check its classes against this block.
MODULE_PACK_ERROR_CODES = frozenset(
    {
        # Phase 7 branch 1 (Workshop): the validator / patch applier, a
        # no-op revert or patch, a moved base, the version cap, one call in
        # flight per workspace.
        "workshop_invalid_output",
        "workshop_no_change",
        "workshop_stale_base",
        "workshop_version_limit",
        "workshop_busy",
        # Phase 7 branch 2a (Workshop builder): the router, the caps (spent
        # build, this call's worst case over the build's remaining cap, the
        # day, any other budget), the instruction length, the unattended
        # denial, the provider outcomes, a lost worker.
        "workshop_classify_failed",
        "workshop_build_cap",
        "workshop_call_over_cap",
        "workshop_daily_cap",
        "workshop_budget_exceeded",
        "workshop_prompt_too_long",
        "workshop_unattended_denied",
        "workshop_provider_unavailable",
        "workshop_provider_error",
        "workshop_call_lost",
        # Phase 7b branch 3 (Workshop picture-in, brief D14): a refused
        # picture (reason: one of `ai_core.images.REASONS`), an upload over
        # AI_VISION_MAX_BYTES, the per-day and storage caps, and no
        # vision-capable provider row for the call's class.
        "workshop_reference_invalid",
        "workshop_reference_too_large",
        "workshop_reference_daily_cap",
        "workshop_reference_storage_full",
        "workshop_vision_unavailable",
        # Phase 7b branch 5 (Workshop studio finish, brief D14): a finish of
        # the build still waiting for its card or job, and no image row that
        # takes a reference picture for the class (media's `no_provider`).
        "workshop_finish_pending",
        "workshop_finish_unavailable",
    }
)

ERROR_CODES = GENERIC_ERROR_CODES | DOMAIN_ERROR_CODES | MODULE_PACK_ERROR_CODES
