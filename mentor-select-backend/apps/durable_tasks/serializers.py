from rest_framework import serializers

from apps.durable_tasks.models import DurableTask, DurableTaskAttempt


class DurableTaskAttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = DurableTaskAttempt
        fields = (
            "id", "attempt_number", "worker_id", "status", "result",
            "error_message", "started_at", "heartbeat_at",
            "lease_expires_at", "finished_at",
        )
        read_only_fields = fields


class DurableTaskSerializer(serializers.ModelSerializer):
    academic_year_id = serializers.SerializerMethodField()
    phase = serializers.SerializerMethodField()
    requested_by_name = serializers.SerializerMethodField()
    attempt_history = DurableTaskAttemptSerializer(many=True, read_only=True, source="attempts")

    def get_academic_year_id(self, obj):
        return obj.payload.get("academic_year_id")

    def get_phase(self, obj):
        return {
            "auto_assignment": "AUTO_ASSIGN",
            "first_round_auto_admission": "TEACHER_REVIEW",
        }.get(obj.task_type, "")

    def get_requested_by_name(self, obj):
        if not obj.requested_by_id:
            return "系统"
        return obj.requested_by.get_full_name() or obj.requested_by.username

    class Meta:
        model = DurableTask
        fields = ("id", "task_type", "status", "idempotency_key", "academic_year_id", "phase", "requested_by_name", "result",
                  "error_message", "attempt_count", "max_attempts", "worker_id",
                  "heartbeat_at", "lease_expires_at", "cancel_requested",
                  "requested_by", "retry_of_id", "created_at", "started_at", "finished_at",
                  "attempt_history")
        read_only_fields = fields
