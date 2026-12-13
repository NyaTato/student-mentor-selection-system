from rest_framework import serializers
from django.utils import timezone

from .models import StudentTeam, TeamApplication, TeamInvitation


class CreateTeamSerializer(serializers.Serializer):
    academic_year_id = serializers.IntegerField(min_value=1)


class TeamInviteSerializer(serializers.Serializer):
    student_id = serializers.IntegerField(min_value=1)
    version = serializers.IntegerField(min_value=1)


class TeamVersionSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)


class InvitationResponseSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    team_version = serializers.IntegerField(min_value=1)


class TeamSubmitSerializer(serializers.Serializer):
    teacher_id = serializers.IntegerField(min_value=1)
    round = serializers.ChoiceField(choices=(1, 2))
    version = serializers.IntegerField(min_value=1)


class TeamManualAssignSerializer(serializers.Serializer):
    teacher_id = serializers.IntegerField(min_value=1)
    version = serializers.IntegerField(min_value=1)


class TeamApplicationSerializer(serializers.ModelSerializer):
    team_no = serializers.CharField(source="team.team_no", read_only=True)
    leader_name = serializers.CharField(source="team.leader.name", read_only=True)
    teacher_name = serializers.CharField(source="teacher.name", read_only=True)
    teacher_id = serializers.IntegerField(read_only=True)
    round_display = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    members = serializers.SerializerMethodField()
    integrity_warning = serializers.SerializerMethodField()

    class Meta:
        model = TeamApplication
        fields = ("id", "team", "team_no", "leader_name", "academic_year", "teacher", "teacher_id", "teacher_name", "round", "round_display", "status", "status_display", "auto_approved", "version", "submitted_at", "member_count", "members", "integrity_warning")

    def get_round_display(self, obj):
        return obj.get_round_display()

    def get_status_display(self, obj):
        return obj.get_status_display()

    def get_member_count(self, obj):
        return sum(1 for row in obj.member_snapshots.all() if row.submission_version == obj.snapshot_version)

    def get_members(self, obj):
        rows = sorted(
            (row for row in obj.member_snapshots.all() if row.submission_version == obj.snapshot_version),
            key=lambda row: row.position,
        )
        majors = self.context.get("student_majors", {})
        return [{"student_id": row.student_id, "student_name": row.student_name_snapshot,
                 "student_number": row.student_number_snapshot, "class_name": row.class_name_snapshot,
                 "major": majors.get(row.student_id, "")}
                for row in rows]

    def get_integrity_warning(self, obj):
        return obj.has_integrity_warning()


class TeamInvitationSerializer(serializers.ModelSerializer):
    team_no = serializers.CharField(source="team.team_no", read_only=True)
    leader_name = serializers.CharField(source="team.leader.name", read_only=True)
    member_count = serializers.IntegerField(source="team.active_member_count", read_only=True)
    team_version = serializers.IntegerField(source="team.version", read_only=True)
    invitee_name = serializers.CharField(source="invitee.name", read_only=True)
    invitee_student_number = serializers.CharField(source="invitee.student_number", read_only=True)
    remaining_seconds = serializers.SerializerMethodField()
    is_expired = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = TeamInvitation
        fields = ("id", "team", "team_no", "leader_name", "invitee_name", "invitee_student_number", "member_count", "team_version", "status", "version", "created_at", "expires_at", "responded_at", "remaining_seconds", "is_expired")

    def get_status(self, obj):
        if obj.status == TeamInvitation.Status.PENDING and obj.expires_at <= timezone.now():
            return TeamInvitation.Status.EXPIRED
        return obj.status

    def get_remaining_seconds(self, obj):
        if obj.status != TeamInvitation.Status.PENDING:
            return 0
        return max(0, int((obj.expires_at - timezone.now()).total_seconds()))

    def get_is_expired(self, obj):
        return obj.status == TeamInvitation.Status.EXPIRED or obj.expires_at <= timezone.now()


class TeamSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudentTeam
        fields = ("id", "team_no", "academic_year", "leader", "status", "active_member_count", "version", "created_at", "updated_at")
        read_only_fields = fields
