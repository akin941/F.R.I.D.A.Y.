from rest_framework import serializers

from flows.models import Flow, FlowRun, FlowStepRun, FlowVersion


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
        ]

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
