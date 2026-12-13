from django.core.paginator import EmptyPage, Paginator
from django.db.models import Prefetch, Q
from rest_framework.decorators import action

from apps.common.enums import UserRole
from apps.common.exceptions import BusinessException, NotFoundError
from apps.common.error_codes import ErrorCode
from apps.common.permissions import IsAdmin, IsAuthenticated, IsStudent, IsTeacher
from apps.common.response import ApiResponse
from apps.common.viewsets import BaseApiResponseViewSet
from apps.students.models import StudentProfile
from apps.assignments.services import AutoAssignmentService
from .models import StudentTeam, TeamApplication, TeamApplicationMember, TeamInvitation, TeamMembership
from .serializers import (
    CreateTeamSerializer, InvitationResponseSerializer, TeamApplicationSerializer,
    TeamInviteSerializer, TeamInvitationSerializer, TeamSerializer,
    TeamManualAssignSerializer, TeamSubmitSerializer, TeamVersionSerializer,
)
from .services import TeamService


class TeamViewSet(BaseApiResponseViewSet):
    queryset = StudentTeam.objects.none()
    serializer_class = TeamSerializer
    service = TeamService()
    http_method_names = ["get", "post", "head", "options"]

    def get_permissions(self):
        if self.action in ("admin_list", "admin_detail", "assignment_options", "manual_assign_team"):
            return [IsAuthenticated(), IsAdmin()]
        if self.action in ("approve", "reject", "teacher_applications"):
            return [IsAuthenticated(), IsTeacher()]
        return [IsAuthenticated(), IsStudent()]

    def create(self, request, *args, **kwargs):
        serializer = CreateTeamSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        team = self.service.create_team(request.user, serializer.validated_data["academic_year_id"])
        return ApiResponse.created(data=self.service.team_detail(team, request.user.pk), message="队伍已创建")

    @action(detail=False, methods=["get"], url_path="mine")
    def mine(self, request):
        year_id = request.query_params.get("academic_year")
        if not year_id or not year_id.isdigit():
            raise BusinessException("academic_year 参数必填", code=ErrorCode.PARAM_INVALID)
        return ApiResponse.success(data=self.service.get_my_team(request.user, int(year_id)), message="查询成功")

    @action(detail=False, methods=["get"], url_path="history")
    def student_history(self, request):
        year_id = request.query_params.get("academic_year")
        if not year_id or not year_id.isdigit():
            raise BusinessException("academic_year 参数必填", code=ErrorCode.PARAM_INVALID)
        rows = self.service.student_history(request.user, int(year_id))
        return ApiResponse.success(data=TeamApplicationSerializer(rows, many=True).data, message="查询成功")

    @action(detail=False, methods=["get"], url_path="round-two-classmates")
    def round_two_classmates(self, request):
        year_id = request.query_params.get("academic_year")
        if not year_id or not year_id.isdigit():
            raise BusinessException("academic_year 参数必填", code=ErrorCode.PARAM_INVALID)
        query = request.query_params.get("search", "")[:100]
        try:
            page = max(1, int(request.query_params.get("page", "1")))
            page_size = min(50, max(1, int(request.query_params.get("page_size", "20"))))
        except ValueError:
            raise BusinessException("分页参数无效", code=ErrorCode.PARAM_INVALID)
        data = self.service.second_round_classmates(request.user, int(year_id), query, page, page_size)
        return ApiResponse.success(data=data, message="查询成功")

    @action(detail=True, methods=["get"], url_path="invitees")
    def invitees(self, request, pk=None):
        query = request.query_params.get("search", "")[:100]
        try:
            page = max(1, int(request.query_params.get("page", "1")))
            page_size = min(50, max(1, int(request.query_params.get("page_size", "20"))))
        except ValueError:
            raise BusinessException("分页参数无效", code=ErrorCode.PARAM_INVALID)
        return ApiResponse.success(data=self.service.invitee_directory(request.user, int(pk), query, page, page_size))

    @action(detail=True, methods=["post"], url_path="invitations")
    def invite(self, request, pk=None):
        serializer = TeamInviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = self.service.invite(
            request.user,
            int(pk),
            invitee_id=serializer.validated_data["student_id"],
            expected_version=serializer.validated_data["version"],
        )
        return ApiResponse.created(data=TeamInvitationSerializer(row).data, message="邀请已发送")

    @action(detail=False, methods=["get"], url_path="invitations/received")
    def received_invitations(self, request):
        rows = self.service.received_invitations(request.user)
        return ApiResponse.success(data=TeamInvitationSerializer(rows, many=True).data)

    @action(detail=False, methods=["get"], url_path="invitations/sent")
    def sent_invitations(self, request):
        rows = self.service.sent_invitations(request.user)
        return ApiResponse.success(data=TeamInvitationSerializer(rows, many=True).data)

    @action(detail=False, methods=["post"], url_path=r"invitations/(?P<invitation_id>[^/.]+)/revoke")
    def revoke_invitation(self, request, invitation_id=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        row = self.service.revoke_invitation(request.user, int(invitation_id), data.validated_data["version"])
        return ApiResponse.success(data=TeamInvitationSerializer(row).data, message="邀请已撤销")

    @action(detail=False, methods=["post"], url_path=r"invitations/(?P<invitation_id>[^/.]+)/accept")
    def accept_invitation(self, request, invitation_id=None):
        data = InvitationResponseSerializer(data=request.data); data.is_valid(raise_exception=True)
        row = self.service.respond_invitation(request.user, int(invitation_id), data.validated_data["version"], data.validated_data["team_version"], True)
        if row.status == TeamInvitation.Status.EXPIRED:
            raise BusinessException("邀请已过期，不能加入队伍", code=ErrorCode.CONFLICT)
        return ApiResponse.success(data=TeamInvitationSerializer(row).data, message="已加入队伍")

    @action(detail=False, methods=["post"], url_path=r"invitations/(?P<invitation_id>[^/.]+)/reject")
    def reject_invitation(self, request, invitation_id=None):
        data = InvitationResponseSerializer(data=request.data); data.is_valid(raise_exception=True)
        row = self.service.respond_invitation(request.user, int(invitation_id), data.validated_data["version"], data.validated_data["team_version"], False)
        return ApiResponse.success(data=TeamInvitationSerializer(row).data, message="已拒绝邀请")

    @action(detail=True, methods=["post"], url_path="leave")
    def leave(self, request, pk=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        team = self.service.change_membership(request.user, int(pk), data.validated_data["version"])
        return ApiResponse.success(data=self.service.team_detail(team, request.user.pk), message="队伍成员状态已更新")

    @action(detail=True, methods=["post"], url_path="dissolve")
    def dissolve(self, request, pk=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        team = self.service.change_membership(request.user, int(pk), data.validated_data["version"], dissolve=True)
        return ApiResponse.success(data=self.service.team_detail(team, request.user.pk), message="队伍已解散")

    @action(detail=True, methods=["post"], url_path=r"members/(?P<student_id>[^/.]+)/remove")
    def remove_member(self, request, pk=None, student_id=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        team = self.service.change_membership(request.user, int(pk), data.validated_data["version"], target_student_id=int(student_id))
        return ApiResponse.success(data=self.service.team_detail(team, request.user.pk), message="成员已移除")

    @action(detail=True, methods=["post"], url_path="applications")
    def submit_application(self, request, pk=None):
        data = TeamSubmitSerializer(data=request.data); data.is_valid(raise_exception=True)
        app = self.service.submit_application(request.user, int(pk), **{
            "teacher_id": data.validated_data["teacher_id"],
            "round_value": data.validated_data["round"],
            "expected_version": data.validated_data["version"],
        })
        return ApiResponse.created(data=TeamApplicationSerializer(app).data, message="队伍志愿已提交")

    @action(detail=False, methods=["post"], url_path=r"applications/(?P<application_id>[^/.]+)/cancel")
    def cancel_application(self, request, application_id=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        app = self.service.cancel_application(request.user, int(application_id), data.validated_data["version"])
        return ApiResponse.success(data=TeamApplicationSerializer(app).data, message="整队志愿已取消")

    @action(detail=False, methods=["post"], url_path=r"applications/(?P<application_id>[^/.]+)/approve")
    def approve(self, request, application_id=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        app = self.service.review(request.user, int(application_id), data.validated_data["version"], True)
        return ApiResponse.success(data=TeamApplicationSerializer(app).data, message=f"已整队录取 {app.member_snapshots.filter(submission_version=app.snapshot_version).count()} 名学生")

    @action(detail=False, methods=["post"], url_path=r"applications/(?P<application_id>[^/.]+)/reject")
    def reject(self, request, application_id=None):
        data = TeamVersionSerializer(data=request.data); data.is_valid(raise_exception=True)
        app = self.service.review(request.user, int(application_id), data.validated_data["version"], False)
        return ApiResponse.success(data=TeamApplicationSerializer(app).data, message="已整队拒绝")

    @action(detail=False, methods=["get"], url_path="teacher-applications")
    def teacher_applications(self, request):
        year_id = request.query_params.get("academic_year")
        member_snapshot_qs = TeamApplicationMember.objects.select_related("individual_application")
        qs = TeamApplication.objects.select_related("team", "teacher", "team__leader").prefetch_related(
            Prefetch("member_snapshots", queryset=member_snapshot_qs),
        )
        if year_id and year_id.isdigit():
            qs = qs.filter(academic_year_id=int(year_id))
        qs = qs.filter(teacher_id=request.user.pk).order_by("-submitted_at")
        rows = list(qs)
        student_ids = {
            member.student_id for row in rows for member in row.member_snapshots.all()
        }
        majors = dict(StudentProfile.objects.filter(pk__in=student_ids).values_list("pk", "major"))
        return ApiResponse.success(data=TeamApplicationSerializer(
            rows, many=True, context={"student_majors": majors},
        ).data)

    @action(detail=False, methods=["get"], url_path="admin/teams")
    def admin_list(self, request):
        qs = StudentTeam.objects.select_related("academic_year", "leader").prefetch_related(
            Prefetch("memberships", queryset=TeamMembership.objects.select_related("student", "student__user").order_by("created_at", "id")),
            Prefetch("applications", queryset=TeamApplication.objects.select_related("teacher", "team__leader").prefetch_related(
                Prefetch(
                    "member_snapshots",
                    queryset=TeamApplicationMember.objects.select_related("individual_application"),
                ),
            ).order_by("round")),
        )
        year = request.query_params.get("academic_year")
        status = request.query_params.get("status")
        q = request.query_params.get("q", "")[:100]
        class_name = request.query_params.get("class", "")[:64]
        if year and year.isdigit():
            qs = qs.filter(academic_year_id=int(year))
        if status and status.isdigit():
            qs = qs.filter(status=int(status))
        if q:
            qs = qs.filter(Q(team_no__icontains=q) | Q(leader__name__icontains=q) | Q(leader__student_number__icontains=q))
        if class_name:
            qs = qs.filter(memberships__student__class_name=class_name).distinct()
        try:
            page = max(1, int(request.query_params.get("page", "1")))
            page_size = min(100, max(1, int(request.query_params.get("page_size", "20"))))
        except ValueError:
            raise BusinessException("分页参数无效", code=ErrorCode.PARAM_INVALID)
        paginator = Paginator(qs.order_by("-created_at", "-id"), page_size)
        try:
            teams = list(paginator.page(page).object_list)
        except EmptyPage:
            teams = []
        classes = StudentProfile.objects.filter(team_memberships__team__status=StudentTeam.Status.ACTIVE).exclude(class_name__isnull=True).exclude(class_name="").values_list("class_name", flat=True).distinct().order_by("class_name")
        issues_by_team = {}
        for year_id in {team.academic_year_id for team in teams}:
            guard = AutoAssignmentService.team_assignment_guard(year_id)
            issues_by_team.update({item["team_id"]: item for item in guard["teams"]})
        result_rows = []
        for team in teams:
            row = self.service.team_detail(team)
            row["assignment_issue"] = issues_by_team.get(team.pk)
            result_rows.append(row)
        return ApiResponse.success(data={
            "count": paginator.count,
            "page": page,
            "page_size": page_size,
            "total_pages": paginator.num_pages,
            "classes": list(classes),
            "results": result_rows,
        })

    @action(detail=True, methods=["get"], url_path="admin-detail")
    def admin_detail(self, request, pk=None):
        team = StudentTeam.objects.filter(pk=pk).first()
        if not team: raise NotFoundError("队伍不存在")
        detail = self.service.team_detail(team)
        guard = AutoAssignmentService.team_assignment_guard(team.academic_year_id)
        detail["assignment_issue"] = next(
            (item for item in guard["teams"] if item["team_id"] == team.pk), None
        )
        detail["invitations"] = list(TeamInvitation.objects.filter(team=team).select_related("inviter", "invitee").order_by("-created_at").values("id", "inviter__name", "invitee__name", "status", "version", "created_at", "expires_at", "responded_at"))
        detail["operation_logs"] = list(team.operation_logs.order_by("-created_at").values("id", "actor_user_id", "action", "target_student_id", "detail", "created_at")[:200])
        return ApiResponse.success(data=detail)

    @action(detail=True, methods=["get"], url_path="assignment-options")
    def assignment_options(self, request, pk=None):
        return ApiResponse.success(data=self.service.final_assignment_options(request.user, int(pk)))

    @action(detail=True, methods=["post"], url_path="manual-assign")
    def manual_assign_team(self, request, pk=None):
        data = TeamManualAssignSerializer(data=request.data); data.is_valid(raise_exception=True)
        rows = self.service.manual_assign_team(
            request.user, int(pk), data.validated_data["teacher_id"], data.validated_data["version"],
        )
        return ApiResponse.created(
            data={"team_id": int(pk), "assigned_count": len(rows), "admission_ids": [row.pk for row in rows]},
            message=f"已为整队分配导师，共 {len(rows)} 名学生",
        )
