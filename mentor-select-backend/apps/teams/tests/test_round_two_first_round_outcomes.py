from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.applications.models import Application
from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource, ApplicationRound, ApplicationStatus, SystemStateValue, UserRole, UserStatus
from apps.common.exceptions import BusinessException
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teachers.models import Major
from apps.teams.services import TeamService
from apps.users.models import User


@pytest.fixture
def round_two_context(db, academic_year, student_user, student_profile, teacher_user, teacher_profile):
    state = SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    major, _ = Major.objects.get_or_create(
        name="数字媒体技术", defaults={"normalized_name": "数字媒体技术"},
    )
    teacher_profile.majors.add(major)
    student_profile.major = "数字媒体技术"
    student_profile.save(update_fields=("major", "updated_at"))
    students = [student_profile]
    for index in range(2, 8):
        user = User.objects.create_user(
            username=f"round_two_student_{index}", password="TestPass123!",
            role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
        )
        students.append(StudentProfile.objects.create(
            user=user, student_number=f"2025{index:04d}", name=f"第二轮学生{index}",
            major="数字媒体技术", class_name=student_profile.class_name,
        ))
    return {
        "year": academic_year, "state": state, "leader": student_profile,
        "students": students, "teacher": teacher_profile, "service": TeamService(),
    }


def _application(ctx, student, status):
    return Application.objects.create(
        academic_year=ctx["year"], student=student, teacher=ctx["teacher"],
        round=1, status=status,
    )


def _open_round_two(ctx):
    ctx["state"].current_state = SystemStateValue.SECOND_ROUND_OPEN.value
    ctx["state"].save(update_fields=("current_state", "updated_at"))


@pytest.mark.django_db
def test_second_round_create_and_invite_use_latest_lifecycle_row(round_two_context):
    ctx = round_two_context
    leader, invitee, no_history_invitee = ctx["students"][:3]
    cancelled = _application(ctx, leader, ApplicationStatus.CANCELLED.value)
    rejected = _application(ctx, leader, ApplicationStatus.REJECTED.value)
    # Historical/backfilled timestamps must not make an older row appear current.
    Application.objects.filter(pk=rejected.pk).update(created_at=timezone.now() - timedelta(days=3))

    _open_round_two(ctx)
    team = ctx["service"].create_team(leader.user, ctx["year"].pk)
    old_invitee_cancelled = _application(ctx, invitee, ApplicationStatus.CANCELLED.value)
    invitee_rejected = _application(ctx, invitee, ApplicationStatus.REJECTED.value)
    Application.objects.filter(pk=invitee_rejected.pk).update(created_at=timezone.now() - timedelta(days=2))

    invitation = ctx["service"].invite(leader.user, team.pk, invitee.pk, team.version)
    team.refresh_from_db()
    no_history_invitation = ctx["service"].invite(leader.user, team.pk, no_history_invitee.pk, team.version)

    assert invitation.invitee_id == invitee.pk
    assert no_history_invitation.invitee_id == no_history_invitee.pk
    assert cancelled.status == ApplicationStatus.CANCELLED.value
    assert old_invitee_cancelled.status == ApplicationStatus.CANCELLED.value


@pytest.mark.django_db
def test_cancelled_or_missing_first_round_choice_allows_second_round_team(round_two_context):
    ctx = round_two_context
    cancelled_student, no_history_student = ctx["students"][:2]
    cancelled = _application(ctx, cancelled_student, ApplicationStatus.CANCELLED.value)
    _open_round_two(ctx)

    team = ctx["service"].create_team(cancelled_student.user, ctx["year"].pk)
    assert team.leader_id == cancelled_student.pk
    cancelled.refresh_from_db()
    assert cancelled.status == ApplicationStatus.CANCELLED.value
    no_history_team = ctx["service"].create_team(no_history_student.user, ctx["year"].pk)
    assert no_history_team.leader_id == no_history_student.pk


@pytest.mark.django_db
def test_create_team_api_accepts_cancelled_first_round_without_admission(round_two_context):
    ctx = round_two_context
    student = ctx["students"][0]
    cancelled = _application(ctx, student, ApplicationStatus.CANCELLED.value)
    _open_round_two(ctx)
    client = APIClient()
    client.force_authenticate(user=student.user)

    response = client.post("/api/v2/teams/", {"academic_year_id": ctx["year"].pk}, format="json")

    assert response.status_code == 201
    cancelled.refresh_from_db()
    assert cancelled.status == ApplicationStatus.CANCELLED.value


@pytest.mark.django_db
def test_active_second_round_personal_application_still_blocks_team_creation(round_two_context):
    ctx = round_two_context
    student = ctx["students"][0]
    Application.objects.create(
        academic_year=ctx["year"], student=student, teacher=ctx["teacher"],
        round=ApplicationRound.SECOND_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    )
    _open_round_two(ctx)

    with pytest.raises(BusinessException):
        ctx["service"].create_team(student.user, ctx["year"].pk)


@pytest.mark.django_db
def test_second_round_rejects_admitted_but_allows_pending_for_create_and_invite(round_two_context):
    ctx = round_two_context
    leader, admitted, pending_creator, pending_invitee = ctx["students"][:4]
    _application(ctx, leader, ApplicationStatus.REJECTED.value)
    admitted_old_rejection = _application(ctx, admitted, ApplicationStatus.REJECTED.value)
    admitted_application = _application(ctx, admitted, ApplicationStatus.APPROVED.value)
    Admission.objects.create(
        academic_year=ctx["year"], student=admitted, teacher=ctx["teacher"],
        source=AdmissionSource.ADMIT_ROUND1.value, application=admitted_application,
    )
    _application(ctx, pending_creator, ApplicationStatus.PENDING.value)
    _application(ctx, pending_invitee, ApplicationStatus.PENDING.value)
    _open_round_two(ctx)

    team = ctx["service"].create_team(leader.user, ctx["year"].pk)
    with pytest.raises(BusinessException):
        ctx["service"].create_team(admitted.user, ctx["year"].pk)
    pending_team = ctx["service"].create_team(pending_creator.user, ctx["year"].pk)
    assert pending_team.leader_id == pending_creator.pk
    with pytest.raises(BusinessException):
        ctx["service"].invite(leader.user, team.pk, admitted.pk, team.version)
    invitation = ctx["service"].invite(leader.user, team.pk, pending_invitee.pk, team.version)
    assert invitation.invitee_id == pending_invitee.pk
    team.refresh_from_db()
    ctx["service"].respond_invitation(
        pending_invitee.user, invitation.pk, invitation.version, team.version, True,
    )
    assert team.memberships.filter(student=pending_invitee).exists()

    admitted_old_rejection.refresh_from_db()
    assert admitted_old_rejection.status == ApplicationStatus.REJECTED.value


@pytest.mark.django_db
def test_second_round_invitee_directory_shows_actual_admission_and_pending_status(round_two_context):
    ctx = round_two_context
    leader, admitted, pending, rejected, cancelled, unverified, no_history = ctx["students"][:7]
    _application(ctx, leader, ApplicationStatus.REJECTED.value)
    admitted_application = _application(ctx, admitted, ApplicationStatus.APPROVED.value)
    Admission.objects.create(
        academic_year=ctx["year"], student=admitted, teacher=ctx["teacher"],
        source=AdmissionSource.ADMIT_ROUND1.value, application=admitted_application,
    )
    _application(ctx, pending, ApplicationStatus.PENDING.value)
    _application(ctx, rejected, ApplicationStatus.REJECTED.value)
    _application(ctx, cancelled, ApplicationStatus.CANCELLED.value)
    _application(ctx, unverified, ApplicationStatus.APPROVED.value)
    _open_round_two(ctx)
    team = ctx["service"].create_team(leader.user, ctx["year"].pk)

    results = ctx["service"].invitee_directory(leader.user, team.pk)["results"]
    by_student = {row["student_id"]: row for row in results}

    assert by_student[admitted.pk]["first_round_admission_status"] == "ADMITTED"
    assert by_student[admitted.pk]["first_round_teacher_names"] == [ctx["teacher"].name]
    assert by_student[admitted.pk]["eligible_for_invite"] is False
    assert by_student[pending.pk]["first_round_admission_status"] == "PENDING"
    assert by_student[pending.pk]["eligible_for_invite"] is True
    assert by_student[rejected.pk]["first_round_admission_status"] == "UNSELECTED"
    assert by_student[rejected.pk]["eligible_for_invite"] is True
    assert by_student[cancelled.pk]["first_round_admission_status"] == "UNSELECTED"
    assert by_student[cancelled.pk]["eligible_for_invite"] is True
    assert by_student[unverified.pk]["first_round_admission_status"] == "UNVERIFIED"
    assert by_student[unverified.pk]["eligible_for_invite"] is False
    assert by_student[no_history.pk]["first_round_admission_status"] == "UNSELECTED"
    assert by_student[no_history.pk]["eligible_for_invite"] is True

    client = APIClient()
    client.force_authenticate(user=leader.user)
    response = client.get(f"/api/v2/teams/{team.pk}/invitees/")
    assert response.status_code == 200
    api_rows = {row["student_id"]: row for row in response.data["data"]["results"]}
    assert api_rows[admitted.pk]["first_round_teacher_names"] == [ctx["teacher"].name]
    assert api_rows[pending.pk]["first_round_admission_status"] == "PENDING"
    assert api_rows[rejected.pk]["eligible_for_invite"] is True


@pytest.mark.django_db
def test_no_team_student_can_view_class_first_round_outcomes(round_two_context):
    ctx = round_two_context
    leader, admitted, pending, rejected, cancelled, no_history = ctx["students"][:6]
    _application(ctx, leader, ApplicationStatus.REJECTED.value)
    approved = _application(ctx, admitted, ApplicationStatus.APPROVED.value)
    Admission.objects.create(
        academic_year=ctx["year"], student=admitted, teacher=ctx["teacher"],
        source=AdmissionSource.ADMIT_ROUND1.value, application=approved,
    )
    _application(ctx, pending, ApplicationStatus.PENDING.value)
    _application(ctx, rejected, ApplicationStatus.REJECTED.value)
    _application(ctx, cancelled, ApplicationStatus.CANCELLED.value)
    _open_round_two(ctx)

    client = APIClient()
    client.force_authenticate(user=leader.user)
    response = client.get(f"/api/v2/teams/round-two-classmates/?academic_year={ctx['year'].pk}")
    assert response.status_code == 200
    rows = {row["student_id"]: row for row in response.data["data"]["results"]}
    assert rows[admitted.pk]["first_round_admission_status"] == "ADMITTED"
    assert rows[admitted.pk]["first_round_teacher_names"] == [ctx["teacher"].name]
    assert rows[pending.pk]["first_round_admission_status"] == "PENDING"
    assert rows[pending.pk]["eligible_for_second_round"] is True
    assert rows[rejected.pk]["first_round_admission_status"] == "UNSELECTED"
    assert rows[rejected.pk]["eligible_for_second_round"] is True
    assert rows[cancelled.pk]["first_round_admission_status"] == "UNSELECTED"
    assert rows[cancelled.pk]["eligible_for_second_round"] is True
    assert rows[no_history.pk]["first_round_admission_status"] == "UNSELECTED"
    assert rows[no_history.pk]["eligible_for_second_round"] is True
    assert rows[leader.pk]["is_self"] is True
