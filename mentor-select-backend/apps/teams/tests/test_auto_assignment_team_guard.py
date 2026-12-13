from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient
from apps.assignments.models import Admission, AutoAssignmentLog
from apps.assignments.services import AutoAssignmentService
from apps.common.enums import AdmissionSource, SystemStateValue, UserStatus
from apps.common.exceptions import BusinessException
from apps.system.models import SystemState
from apps.system.services import SystemStateService
from apps.teams.models import StudentTeam
from apps.teams.services import TeamService
from apps.teachers.models import TeacherQuota


@pytest.fixture
def team_context(db, academic_year, student_user, student_profile, teacher_user, teacher_profile):
    state = SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    quota = TeacherQuota.objects.create(
        academic_year=academic_year, teacher=teacher_profile, max_quota=5,
    )
    return {
        "year": academic_year,
        "state": state,
        "quota": quota,
        "leader": student_profile,
        "teacher": teacher_profile,
        "teacher_user": teacher_user,
        "service": TeamService(),
    }


def _lock():
    value = MagicMock()
    value.acquire.return_value = True
    return value


@pytest.mark.django_db
def test_auto_assignment_preview_and_run_block_unassigned_active_team(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    ctx["state"].current_state = SystemStateValue.AUTO_ASSIGN.value
    ctx["state"].save(update_fields=("current_state", "updated_at"))

    preview = AutoAssignmentService.preview(ctx["year"].pk)
    assert preview["team_assignment_blocked"] is True
    assert preview["pending_team_count"] == 1
    assert preview["team_issues"][0]["team_id"] == team.pk
    assert "整队最终分配" in preview["team_issues"][0]["reason"]

    with patch("apps.assignments.services.DistributedLock", return_value=_lock()):
        with pytest.raises(BusinessException, match="先在.*人工分配"):
            AutoAssignmentService.run(ctx["year"].pk)

    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 0
    assert AutoAssignmentLog.objects.filter(academic_year=ctx["year"]).count() == 0


@pytest.mark.django_db
def test_auto_assignment_guard_allows_fully_assigned_active_team(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    Admission.objects.create(
        academic_year=ctx["year"],
        student=ctx["leader"],
        teacher=ctx["teacher"],
        source=AdmissionSource.MANUAL.value,
    )
    ctx["state"].current_state = SystemStateValue.AUTO_ASSIGN.value
    ctx["state"].save(update_fields=("current_state", "updated_at"))

    guard = AutoAssignmentService.team_assignment_guard(ctx["year"].pk)
    assert guard["blocked"] is False
    assert guard["pending_team_count"] == 0
    assert not guard["teams"]
    assert team.status == StudentTeam.Status.ACTIVE


@pytest.mark.django_db
def test_auto_assignment_guard_explains_inactive_member(team_context):
    ctx = team_context
    ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    ctx["leader"].user.status = UserStatus.DISABLED.value
    ctx["leader"].user.save(update_fields=("status", "updated_at"))

    guard = AutoAssignmentService.team_assignment_guard(ctx["year"].pk)
    assert guard["blocked"] is True
    assert guard["pending_team_count"] == 1
    assert "已停用" in guard["teams"][0]["reason"]


@pytest.mark.django_db
def test_auto_assignment_guard_explains_membership_count_mismatch(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    StudentTeam.objects.filter(pk=team.pk).update(active_member_count=2)

    guard = AutoAssignmentService.team_assignment_guard(ctx["year"].pk)
    assert guard["blocked"] is True
    assert "数量与有效成员记录不一致" in guard["teams"][0]["reason"]


@pytest.mark.django_db
def test_auto_assignment_guard_explains_dissolved_team_with_live_application(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    application = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    StudentTeam.objects.filter(pk=team.pk).update(status=StudentTeam.Status.DISSOLVED)

    guard = AutoAssignmentService.team_assignment_guard(ctx["year"].pk)
    assert guard["blocked"] is True
    assert guard["teams"][0]["team_id"] == team.pk
    assert "已解散队伍仍存在有效志愿" in guard["teams"][0]["reason"]
    assert application.status == 1


@pytest.mark.django_db
def test_running_auto_assignment_serializes_system_phase_rollback(team_context, admin_user):
    ctx = team_context
    state = ctx["state"]
    state.current_state = SystemStateValue.AUTO_ASSIGN.value
    state.save(update_fields=("current_state", "updated_at"))
    AutoAssignmentLog.objects.create(
        academic_year=ctx["year"],
        status=0,
        total_unassigned=0,
        triggered_by=admin_user,
        started_at=timezone.now(),
    )

    with pytest.raises(BusinessException, match="自动分配正在运行"):
        SystemStateService().rollback(
            ctx["year"].pk, "正在运行期间不允许回退阶段", operator_user=admin_user,
        )
    state.refresh_from_db()
    assert state.current_state == SystemStateValue.AUTO_ASSIGN.value


@pytest.mark.django_db
def test_admin_team_list_exposes_assignment_anomaly(team_context, admin_user):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    StudentTeam.objects.filter(pk=team.pk).update(active_member_count=2)
    client = APIClient()
    client.force_authenticate(admin_user)

    response = client.get(f"/api/v2/teams/admin/teams/?academic_year={ctx['year'].pk}")
    assert response.status_code == 200
    row = response.data["data"]["results"][0]
    assert row["assignment_issue"]["team_id"] == team.pk
    assert "成员数量" in row["assignment_issue"]["reason"]
