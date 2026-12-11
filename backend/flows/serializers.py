from rest_framework import serializers

from flows.models import Flow, FlowPollState, FlowRun, FlowStepRun, FlowVersion


class FlowVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = FlowVersion
        fields = [
            "id",
            "number",
            "status",
            "sha256",
            "definition",
            "effect_allowlist",
            "created_at",
            "approved_at",
        ]


class FlowSerializer(serializers.ModelSerializer):
    latest_version = serializers.SerializerMethodField()
    approved_version = serializers.SerializerMethodField()
    webhook_configured = serializers.SerializerMethodField()
    # Phase 20 D4: the owner's error flow and, when it would not run today,
    # why (`error_flow_disabled`, `not_error_flow`); "" otherwise.
    error_flow_warning = serializers.SerializerMethodField()
    # Phase 20 D5: the poll trigger's state -- timestamps, the last closed
    # outcome and the consecutive failures; never the seen digests.
    poll_state = serializers.SerializerMethodField()
    # Phase 20 closeout: a poll flow without a state row (never baselined)
    # shows the closed code of its last failed poll; "" otherwise, and
    # always "" in lists (`context={"summary": True}`: no per-row query).
    poll_failure = serializers.SerializerMethodField()

    class Meta:
        model = Flow
        fields = [
            "id",
            "workspace",
            "name",
            "description",
            "enabled",
            "created_at",
            "updated_at",
            "next_run_at",
            "webhook_configured",
            "webhook_secret_set_at",
            "latest_version",
            "approved_version",
            "deleted_at",
            "error_flow",
            "error_flow_warning",
            "poll_state",
            "poll_failure",
        ]

    def _poll_state(self, flow):
        # Reached through the flow the view already resolved with
        # `for_actor()`, and pinned to its workspace. The list views
        # `select_related("poll_state")` (one query for every row); a single
        # flow reads its row here.
        related = Flow.poll_state.related
        if related.is_cached(flow):
            state = related.get_cached_value(flow)
        else:
            state = FlowPollState.objects.filter(flow_id=flow.pk).first()
        if state is None or state.workspace_id != flow.workspace_id:
            return None
        return state

    def get_poll_state(self, flow):
        state = self._poll_state(flow)
        if state is None:
            return None
        return {
            "baselined_at": state.baselined_at,
            "last_polled_at": state.last_polled_at,
            "last_outcome": state.last_outcome,
            "failures": state.failures,
        }

    def get_poll_failure(self, flow):
        from flows import polling

        if self.context.get("summary"):
            return ""
        trigger = (self.get_approved_version(flow) or {}).get("trigger") or {}
        if trigger.get("kind") != polling.POLL or self._poll_state(flow) is not None:
            return ""
        return polling.last_stateless_failure(flow)

    def get_latest_version(self, flow):
        # Over the prefetched versions (the list view prefetches them).
        version = max(flow.versions.all(), key=lambda v: v.number, default=None)
        if version is None:
            return None
        return {"id": str(version.pk), "number": version.number, "status": version.status}

    def get_approved_version(self, flow):
        version = next(
            (v for v in flow.versions.all() if v.status == FlowVersion.Status.APPROVED), None
        )
        if version is None:
            return None
        definition = version.definition if isinstance(version.definition, dict) else {}
        trigger = definition.get("trigger")
        return {
            "id": str(version.pk),
            "number": version.number,
            "trigger": trigger if isinstance(trigger, dict) else {"kind": "manual"},
        }

    def get_error_flow_warning(self, flow):
        from flows.services import error_flow_warning

        return error_flow_warning(flow)

    def get_webhook_configured(self, flow):
        # Whether a secret is stored -- never the secret or its ciphertext.
        return bool(flow.webhook_secret)


class FlowStepRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = FlowStepRun
        fields = [
            "step_id",
            "path",
            "kind",
            "position",
            "status",
            "attempt",
            "output",
            "output_truncated",
            "error_code",
            "duration_ms",
        ]


class FlowRunSerializer(serializers.ModelSerializer):
    version = serializers.IntegerField(source="version.number", read_only=True)

    class Meta:
        model = FlowRun
        fields = [
            "id",
            "flow",
            "version",
            "trigger_kind",
            "trigger_depth",
            "status",
            "error_code",
            "created_at",
            "started_at",
            "finished_at",
            "messages",
            "step_count",
        ]


class FlowRunDetailSerializer(FlowRunSerializer):
    steps = FlowStepRunSerializer(many=True, read_only=True)

    class Meta(FlowRunSerializer.Meta):
        fields = [*FlowRunSerializer.Meta.fields, "input", "steps"]
