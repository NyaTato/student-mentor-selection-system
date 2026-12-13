import pytest
from django.utils import timezone

from apps.applications.models import Application
from apps.applications.tasks import run_first_round_auto_admission_task
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource, ApplicationRound, ApplicationStatus, SystemStateValue
from apps.common.exceptions import BusinessException
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teams.models import StudentTeam, TeamApplication, TeamApplicationMember, TeamMembership
from apps.teachers.models import Major, TeacherQuota
from apps.users.models import User


def _callbacks():
    return {"heartbeat": lambda: True, "cancelled": lambda: False}


@pytest.mark.django_db
def test_auto_admits_personal_application_idempotently(student_profile, teacher_profile, academic_year):
    SystemState.objects.create(academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value, state_changed_at=timezone.now())
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=3)
    application = Application.objects.create(academic_year=academic_year,
        student=student_profile, teacher=teacher_profile, round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value)
    result = run_first_round_auto_admission_task({"academic_year_id": academic_year.pk}, **_callbacks())
    application.refresh_from_db()
    assert result["auto_approved_count"] == 1
    assert result["total_candidate_count"] == 1
    assert result["failed_count"] == 0
    assert application.status == ApplicationStatus.APPROVED.value
    assert application.auto_approved is True
    assert Admission.objects.filter(application=application).count() == 1
    with pytest.raises(BusinessException, match="系统自动录取"):
        ApplicationService().revoke_approval(application.pk, teacher_profile.user)
    run_first_round_auto_admission_task({"academic_year_id": academic_year.pk}, **_callbacks())
    assert Admission.objects.filter(application=application).count() == 1


@pytest.mark.django_db
def test_reclaimed_task_result_includes_previously_committed_auto_admissions(
    student_profile, teacher_profile, academic_year,
):
    """A retry after worker death reports all committed batch admissions."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=3)
    prior = Application.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value, status=ApplicationStatus.APPROVED.value,
        auto_approved=True,
    )
    Admission.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND1.value, application=prior,
    )
    pending_user = User.objects.create_user(
        username="reclaimed_auto_student", password="SyntheticPass123!", role=1, status=1,
    )
    pending_student = StudentProfile.objects.create(
        user=pending_user, student_number="20990003", name="恢复任务合成学生",
        major=student_profile.major, class_name=student_profile.class_name,
    )
    Application.objects.create(
        academic_year=academic_year, student=pending_student, teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value, status=ApplicationStatus.PENDING.value,
    )

    result = run_first_round_auto_admission_task(
        {"academic_year_id": academic_year.pk}, **_callbacks(),
    )

    assert result["auto_approved_count"] == 2
    assert result["total_candidate_count"] == 2
    assert Admission.objects.filter(academic_year=academic_year).count() == 2


@pytest.mark.django_db
def test_mysql_ineligible_rows_are_counted_once_after_transactional_failures(
    student_profile, teacher_profile, academic_year,
):
    """A per-row rollback must not make a MySQL cursor yield the row again."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=2)
    student_profile.major = "未分配的合成专业"
    student_profile.save(update_fields=("major",))
    app = Application.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value, status=ApplicationStatus.PENDING.value,
    )

    result = run_first_round_auto_admission_task(
        {"academic_year_id": academic_year.pk}, **_callbacks(),
    )

    assert result["total_candidate_count"] == 1
    assert result["failed_count"] == 1
    assert result["failures"] == [{
        "application_id": app.pk,
        "reason": "导师未负责该学生所属专业",
    }]
    assert Admission.objects.filter(application=app).count() == 0


@pytest.mark.django_db
def test_exact_quota_is_reported_without_auto_decision(student_profile, teacher_profile, academic_year):
    SystemState.objects.create(academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value, state_changed_at=timezone.now())
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=1)
    app = Application.objects.create(academic_year=academic_year, student=student_profile,
        teacher=teacher_profile, round=1, status=ApplicationStatus.PENDING.value)
    result = run_first_round_auto_admission_task({"academic_year_id": academic_year.pk}, **_callbacks())
    app.refresh_from_db()
    assert app.status == ApplicationStatus.PENDING.value
    assert result["exact_quota"][0]["teacher_id"] == teacher_profile.user_id
    assert result["total_candidate_count"] == 1
    assert result["failed_count"] == 0
    assert Admission.objects.filter(application=app).count() == 0


@pytest.mark.django_db
def test_team_auto_admission_commits_as_whole_team(student_profile, teacher_profile, academic_year):
    SystemState.objects.create(academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value, state_changed_at=timezone.now())
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=4)
    second_user = User.objects.create_user(username="auto_team_member", password="TestPass123!", role=1, status=1)
    second = StudentProfile.objects.create(user=second_user, student_number="20990002", name="队员学生",
        major=student_profile.major, class_name=student_profile.class_name)
    team_major = Major.objects.get(normalized_name="计算机科学与技术")
    teacher_profile.majors.add(team_major)
    team = StudentTeam.objects.create(academic_year=academic_year, team_no="AUTO-TEAM",
        leader=student_profile, active_member_count=2)
    TeamMembership.objects.create(academic_year=academic_year, team=team, student=student_profile, role=1)
    TeamMembership.objects.create(academic_year=academic_year, team=team, student=second, role=2)
    team_app = TeamApplication.objects.create(team=team, academic_year=academic_year, teacher=teacher_profile,
        round=1, status=TeamApplication.Status.PENDING, submitted_by=student_profile.user, submitted_at=timezone.now())
    applications = []
    for position, student in enumerate((student_profile, second), start=1):
        applications.append(Application.objects.create(academic_year=academic_year, student=student,
            teacher=teacher_profile, round=1, status=ApplicationStatus.PENDING.value))
    for position, (student, app) in enumerate(zip((student_profile, second), applications), start=1):
        TeamApplicationMember.objects.create(team_application=team_app, submission_version=1,
            student=student, individual_application=app, position=position,
            student_name_snapshot=student.name, student_number_snapshot=student.student_number,
            class_name_snapshot=student.class_name)
    result = run_first_round_auto_admission_task({"academic_year_id": academic_year.pk}, **_callbacks())
    assert not result["failures"], result
    team_app.refresh_from_db()
    assert team_app.auto_approved is True
    for app in applications:
        app.refresh_from_db()
    assert all(app.status == ApplicationStatus.APPROVED.value and app.auto_approved for app in applications)
    assert Admission.objects.filter(application__in=applications).count() == 2
    assert result["auto_approved_count"] == 2
    assert result["total_candidate_count"] == 2
    assert result["failed_count"] == 0
    from apps.teams.services import TeamService
    with pytest.raises(BusinessException, match="系统自动录取"):
        TeamService().review(teacher_profile.user, team_app.pk, team_app.version, False)


@pytest.mark.django_db
def test_auto_admission_does_not_repair_approved_team_by_admitting_one_pending_member(
    student_profile, teacher_profile, academic_year,
):
    """Legacy team aggregate/member mismatch must fail closed, never split."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=3)
    team = StudentTeam.objects.create(
        academic_year=academic_year, team_no="LEGACY-APPROVED", leader=student_profile,
        active_member_count=1,
    )
    TeamMembership.objects.create(
        academic_year=academic_year, team=team, student=student_profile,
        role=TeamMembership.Role.LEADER,
    )
    team_app = TeamApplication.objects.create(
        team=team, academic_year=academic_year, teacher=teacher_profile, round=1,
        status=TeamApplication.Status.APPROVED, submitted_by=student_profile.user,
        submitted_at=timezone.now(),
    )
    application = Application.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value, status=ApplicationStatus.PENDING.value,
    )
    TeamApplicationMember.objects.create(
        team_application=team_app, submission_version=team_app.snapshot_version,
        student=student_profile, individual_application=application, position=1,
        student_name_snapshot=student_profile.name,
        student_number_snapshot=student_profile.student_number,
        class_name_snapshot=student_profile.class_name,
    )

    result = run_first_round_auto_admission_task(
        {"academic_year_id": academic_year.pk}, **_callbacks(),
    )
    application.refresh_from_db()
    team_app.refresh_from_db()
    assert application.status == ApplicationStatus.PENDING.value
    assert application.auto_approved is False
    assert team_app.status == TeamApplication.Status.APPROVED
    assert Admission.objects.filter(academic_year=academic_year).count() == 0
    assert result["auto_approved_count"] == 0
    assert result["failed_count"] == 1
    assert "有效队伍成员" in result["failures"][0]["reason"]


@pytest.mark.django_db
def test_persistent_worker_executes_first_round_auto_admission(student_profile, teacher_profile, academic_year):
    from apps.durable_tasks.models import DurableTask, TaskState
    from apps.durable_tasks.runner import run_once

    SystemState.objects.create(academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value, state_changed_at=timezone.now())
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=2)
    application = Application.objects.create(academic_year=academic_year, student=student_profile,
        teacher=teacher_profile, round=1, status=ApplicationStatus.PENDING.value)
    task = DurableTask.objects.create(task_type="first_round_auto_admission",
        idempotency_key=f"worker-first-round:{academic_year.pk}",
        payload={"academic_year_id": academic_year.pk})

    assert run_once("first-round-worker") is True

    task.refresh_from_db()
    application.refresh_from_db()
    assert task.status == TaskState.SUCCESS
    assert task.result["auto_approved_count"] == 1
    assert task.result["total_candidate_count"] == 1
    assert task.result["failed_count"] == 0
    assert application.auto_approved is True
