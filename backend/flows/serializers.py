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
            "latest_version",
        ]

    def get_latest_version(self, flow):
        version = flow.versions.order_by("-number").first()
        if version is None:
            return None
        return {"id": str(version.pk), "number": version.number, "status": version.status}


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
