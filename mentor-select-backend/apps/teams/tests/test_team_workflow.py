import pytest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from django.db import close_old_connections, connection
from django.utils import timezone
from rest_framework.test import APIClient

from apps.applications.models import Application, ApplicationReviewHistory
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.assignments.services import AdmissionService
from apps.common.enums import AdmissionSource, ApplicationStatus, SystemStateValue, UserRole
from apps.common.exceptions import BusinessException
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teachers.models import TeacherProfile, TeacherQuota
from apps.teachers.models import Major
from apps.users.models import User
from apps.teams.models import (
    StudentTeam, TeamApplication, TeamApplicationMember, TeamInvitation,
    TeamMembership, TeamOperationLog,
)
from apps.teams.services import TeamService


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
    student_profile.major = "数字媒体技术"
    student_profile.save(update_fields=("major", "updated_at"))
    profiles = [student_profile]
    team_major, _ = Major.objects.get_or_create(
        name="数字媒体技术", defaults={"normalized_name": "数字媒体技术"},
    )
    teacher_profile.majors.add(team_major)
    for index in range(2, 8):
        user = User.objects.create_user(
            username=f"team_student_{index}", password="TestPass123!",
            role=UserRole.STUDENT.value, status=1,
        )
        profiles.append(StudentProfile.objects.create(
            user=user, student_number=f"2024{index:04d}",
            name=f"测试学生{index}", major="数字媒体技术",
            class_name="计科2401", phone=f"1370000000{index}",
        ))
    service = TeamService()
    return {
        "year": academic_year, "state": state, "quota": quota,
        "leader": student_profile, "students": profiles,
        "teacher": teacher_profile, "teacher_user": teacher_user,
        "service": service,
    }


def _invite_and_accept(ctx, team, profile):
    invitation = ctx["service"].invite(
        ctx["leader"].user, team.pk, profile.pk, team.version,
    )
    team.refresh_from_db()
    invitation = ctx["service"].respond_invitation(
        profile.user, invitation.pk, invitation.version, team.version, True,
    )
    team.refresh_from_db()
    return invitation


def _set_state(ctx, value):
    ctx["state"].current_state = value
    ctx["state"].save(update_fields=("current_state", "updated_at"))


def _make_team_with_members(ctx, profiles):
    leader = profiles[0]
    team = ctx["service"].create_team(leader.user, ctx["year"].pk)
    for profile in profiles[1:]:
        team.refresh_from_db()
        invitation = ctx["service"].invite(leader.user, team.pk, profile.pk, team.version)
        team.refresh_from_db()
        ctx["service"].respond_invitation(profile.user, invitation.pk, invitation.version, team.version, True)
    team.refresh_from_db()
    return team


def test_team_directory_applicant_count_tracks_submit_cancel_and_retry(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:5])
    client = APIClient()
    client.force_authenticate(user=ctx["leader"].user)
    path = f'/api/v2/teachers/profiles/directory/?academic_year={ctx["year"].pk}'

    def applicant_count():
        response = client.get(path)
        assert response.status_code == 200
        row = next(item for item in response.data["data"] if item["teacher_id"] == ctx["teacher"].user_id)
        return row["applicant_count"]

    assert applicant_count() == 0
    submitted = client.post(f"/api/v2/teams/{team.pk}/applications/", {
        "teacher_id": ctx["teacher"].pk, "round": 1, "version": team.version,
    }, format="json")
    assert submitted.status_code == 201
    assert submitted.data["data"]["integrity_warning"] is False
    application = TeamApplication.objects.get(pk=submitted.data["data"]["id"])
    assert applicant_count() == 5
    duplicate_submit = client.post(f"/api/v2/teams/{team.pk}/applications/", {
        "teacher_id": ctx["teacher"].pk, "round": 1, "version": team.version,
    }, format="json")
    assert duplicate_submit.status_code == 409
    assert TeamApplication.objects.filter(team=team).count() == 1
    assert TeamApplicationMember.objects.filter(
        team_application=application, submission_version=application.snapshot_version,
    ).count() == 5

    cancelled = ctx["service"].cancel_application(
        ctx["leader"].user, application.pk, application.version,
    )
    assert applicant_count() == 0
    with pytest.raises(BusinessException):
        ctx["service"].cancel_application(
            ctx["leader"].user, application.pk, application.version,
        )
    application.refresh_from_db()
    assert application.status == TeamApplication.Status.CANCELLED
    assert application.version == cancelled.version
    assert Admission.objects.filter(academic_year=ctx["year"], student__in=ctx["students"][:5]).count() == 0
    team.refresh_from_db()
    ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    assert applicant_count() == 5


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_team_application_submits_create_one_snapshot(team_context):
    """同一队长并发提交同队同轮志愿时，只能创建一份完整申请快照。"""
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:3])
    expected_version = team.version
    start = Barrier(2)

    def submit():
        close_old_connections()
        try:
            from apps.users.models import User
            start.wait(timeout=10)
            ctx["service"].submit_application(
                User.objects.get(pk=ctx["leader"].user_id), team.pk,
                ctx["teacher"].pk, 1, expected_version,
            )
            return "submitted"
        except BusinessException:
            return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: submit(), range(2)))

    assert outcomes.count("submitted") == 1
    assert outcomes.count("conflict") == 1
    applications = list(TeamApplication.objects.filter(team=team, round=1))
    assert len(applications) == 1
    application = applications[0]
    snapshots = TeamApplicationMember.objects.filter(
        team_application=application,
        submission_version=application.snapshot_version,
    )
    assert snapshots.count() == 3
    assert set(snapshots.values_list("student_id", flat=True)) == {
        profile.pk for profile in ctx["students"][:3]
    }
    assert Application.objects.filter(
        academic_year=ctx["year"], student__in=ctx["students"][:3], round=1,
    ).count() == 3
    assert TeamOperationLog.objects.filter(
        team=team, action="TEAM_APPLICATION_SUBMITTED",
    ).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_personal_and_team_submission_cannot_create_two_active_applications(team_context):
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    team = _make_team_with_members(ctx, [ctx["leader"]])
    expected_version = team.version
    start = Barrier(2)

    def submit_team():
        close_old_connections()
        try:
            from apps.users.models import User as Account
            user = Account.objects.get(pk=ctx["leader"].user_id)
            start.wait(timeout=10)
            return ctx["service"].submit_application(
                user, team.pk, ctx["teacher"].pk, 1, expected_version,
            )
        finally:
            close_old_connections()

    def submit_personal():
        close_old_connections()
        try:
            from apps.applications.services import ApplicationService
            from apps.students.models import StudentProfile as Profile
            from apps.teachers.models import TeacherProfile as Teacher
            student = Profile.objects.get(pk=ctx["leader"].pk)
            teacher = Teacher.objects.get(pk=ctx["teacher"].pk)
            start.wait(timeout=10)
            return ApplicationService().create({
                "academic_year": ctx["year"].pk,
                "student": student,
                "teacher": teacher,
                "round": 1,
            })
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        team_future = pool.submit(submit_team)
        personal_future = pool.submit(submit_personal)
        team_result = team_future.result(timeout=20)
        try:
            personal_future.result(timeout=20)
            personal_result = "created"
        except BusinessException:
            personal_result = "conflict"

    active = list(Application.objects.filter(
        academic_year=ctx["year"], student=ctx["leader"], round=1,
        status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
    ))
    assert team_result.status == TeamApplication.Status.PENDING
    assert personal_result == "conflict"
    assert len(active) == 1
    snapshot = TeamApplicationMember.objects.get(
        team_application=team_result,
        submission_version=team_result.snapshot_version,
        student=ctx["leader"],
    )
    assert snapshot.individual_application_id == active[0].pk


def test_changing_pending_team_teacher_updates_both_directory_counts(team_context):
    ctx = team_context
    other_user = User.objects.create_user(
        username="other_team_teacher", password="TestPass123!",
        role=UserRole.TEACHER.value, status=1,
    )
    other_teacher = TeacherProfile.objects.create(
        user=other_user, teacher_number="TT-OTHER", name="另一导师", college="计算机学院",
    )
    other_teacher.majors.set(ctx["teacher"].majors.all())
    TeacherQuota.objects.create(
        academic_year=ctx["year"], teacher=other_teacher, max_quota=5,
    )
    team = _make_team_with_members(ctx, ctx["students"][:3])
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    previous_version = app.version
    team.refresh_from_db()
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, other_teacher.pk, 1, team.version,
    )
    assert app.version == previous_version + 1
    assert app.teacher_id == other_teacher.pk
    assert TeamOperationLog.objects.filter(
        team=team, action="TEAM_APPLICATION_CHANGED",
    ).count() == 1
    client = APIClient()
    client.force_authenticate(user=ctx["leader"].user)
    response = client.get(f'/api/v2/teachers/profiles/directory/?academic_year={ctx["year"].pk}')
    assert response.status_code == 200
    counts = {row["teacher_id"]: row["applicant_count"] for row in response.data["data"]}
    assert counts[ctx["teacher"].pk] == 0
    assert counts[other_teacher.pk] == 3
    assert Application.objects.filter(
        pk__in=app.member_snapshots.values("individual_application_id"),
        teacher=other_teacher, status=ApplicationStatus.PENDING.value,
    ).count() == 3


def test_only_team_leader_can_submit_and_invalid_phase_is_explained(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    member_client = APIClient()
    member_client.force_authenticate(user=ctx["students"][1].user)
    path = f"/api/v2/teams/{team.pk}/applications/"
    denied = member_client.post(path, {
        "teacher_id": ctx["teacher"].pk, "round": 1, "version": team.version,
    }, format="json")
    assert denied.status_code == 403
    assert not TeamApplication.objects.filter(team=team).exists()

    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    leader_client = APIClient()
    leader_client.force_authenticate(user=ctx["leader"].user)
    blocked = leader_client.post(path, {
        "teacher_id": ctx["teacher"].pk, "round": 1, "version": team.version,
    }, format="json")
    assert blocked.status_code == 400
    assert "阶段" in str(blocked.data)
    assert not TeamApplication.objects.filter(team=team).exists()


def test_legacy_individual_review_cannot_split_team(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    app = ctx["service"].submit_application(ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version)
    member_application_id = TeamApplicationMember.objects.get(
        team_application=app, student=ctx["leader"], submission_version=app.snapshot_version,
    ).individual_application_id
    teacher_client = APIClient()
    teacher_client.force_authenticate(user=ctx["teacher_user"])
    individual_list = teacher_client.get(f'/api/v2/applications/?academic_year={ctx["year"].pk}')
    assert individual_list.status_code == 200
    assert member_application_id not in [row["id"] for row in individual_list.data["data"]["list"]]
    team_list = teacher_client.get(f'/api/v2/teams/teacher-applications/?academic_year={ctx["year"].pk}')
    assert team_list.status_code == 200
    assert app.pk in [row["id"] for row in team_list.data["data"]]
    team_row = next(row for row in team_list.data["data"] if row["id"] == app.pk)
    assert team_row["leader_name"] == ctx["leader"].name
    assert {member["major"] for member in team_row["members"]} == {"数字媒体技术"}
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    individual = ApplicationService()
    with pytest.raises(BusinessException, match="整队操作"):
        individual.approve(member_application_id, ctx["teacher_user"])
    with pytest.raises(BusinessException, match="整队操作"):
        individual.reject(member_application_id, ctx["teacher_user"])
    assert Application.objects.get(pk=member_application_id).status == ApplicationStatus.PENDING.value
    app = ctx["service"].review(ctx["teacher_user"], app.pk, app.version, True)
    with pytest.raises(BusinessException, match="整队操作"):
        individual.change_review_result(member_application_id, ApplicationStatus.REJECTED.value, ctx["teacher_user"])
    with pytest.raises(BusinessException, match="整队操作"):
        individual.revoke_approval(member_application_id, ctx["teacher_user"])
    assert Admission.objects.filter(application_id=member_application_id).count() == 1
    assert TeamApplication.objects.get(pk=app.pk).status == TeamApplication.Status.APPROVED


def test_team_review_decision_is_terminal_and_tracks_history(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    app = ctx["service"].review(ctx["teacher_user"], app.pk, app.version, True)
    assert Admission.objects.filter(application_id__in=app.member_snapshots.values("individual_application_id")).count() == 2
    admission_count = Admission.objects.count()
    review_history_count = ApplicationReviewHistory.objects.count()
    with pytest.raises(BusinessException, match="队伍志愿状态"):
        ctx["service"].review(ctx["teacher_user"], app.pk, app.version, True)
    assert Admission.objects.count() == admission_count
    assert ApplicationReviewHistory.objects.count() == review_history_count
    teacher_client = APIClient()
    teacher_client.force_authenticate(user=ctx["teacher_user"])
    admissions_response = teacher_client.get(
        f'/api/v2/assignments/admissions/?academic_year={ctx["year"].pk}'
    )
    assert admissions_response.status_code == 200
    assert {row["team_no"] for row in admissions_response.data["data"]["list"]} == {team.team_no}
    old_version = app.version
    rejected = ctx["service"].review(ctx["teacher_user"], app.pk, app.version, False)
    app.refresh_from_db()
    assert app.status == TeamApplication.Status.REJECTED
    assert Admission.objects.filter(
        application_id__in=app.member_snapshots.values("individual_application_id"),
    ).count() == 0
    assert Application.objects.filter(
        pk__in=app.member_snapshots.values("individual_application_id"),
        status=ApplicationStatus.REJECTED.value,
    ).count() == 2
    with pytest.raises(BusinessException):
        ctx["service"].review(ctx["teacher_user"], app.pk, rejected.version, False)
    with pytest.raises(BusinessException):
        ctx["service"].review(ctx["teacher_user"], app.pk, old_version, True)
    assert ApplicationReviewHistory.objects.filter(
        application_id__in=app.member_snapshots.values("individual_application_id")
    ).count() == 4
    assert TeamOperationLog.objects.filter(
        team_application=app, action="TEAM_REJECTED",
    ).count() == 1


@pytest.mark.parametrize("member_count", (2, 3))
def test_approved_team_can_be_rejected_and_release_exact_seats(team_context, member_count):
    ctx = team_context
    ctx["quota"].max_quota = 20
    ctx["quota"].save(update_fields=("max_quota", "updated_at"))
    original_profiles = ctx["students"][:member_count]
    team = _make_team_with_members(ctx, original_profiles)
    submitted = ctx["service"].submit_application(
        original_profiles[0].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    approved = ctx["service"].review(
        ctx["teacher_user"], submitted.pk, submitted.version, True,
    )
    assert approved.status == TeamApplication.Status.APPROVED

    snapshot_ids = list(approved.member_snapshots.filter(
        submission_version=approved.snapshot_version,
    ).order_by("student_id").values_list("id", "individual_application_id"))
    application_ids = [application_id for _, application_id in snapshot_ids]
    initial_review_ids = list(ApplicationReviewHistory.objects.filter(
        application_id__in=application_ids,
    ).order_by("id").values_list("id", flat=True))

    for index in range(20 - member_count):
        user = User.objects.create_user(
            username=f"approved_quota_fill_{member_count}_{index}",
            password="TestPass123!", role=UserRole.STUDENT.value, status=1,
        )
        profile = StudentProfile.objects.create(
            user=user, student_number=f"AQ{member_count}{index:05d}",
            name=f"名额占用学生{index}", major="数字媒体技术",
            class_name="计科2401",
        )
        Admission.objects.create(
            academic_year=ctx["year"], student=profile,
            teacher=ctx["teacher"], source=AdmissionSource.ADMIT_ROUND1.value,
        )
    assert Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count() == 20

    client = APIClient()
    client.force_authenticate(ctx["teacher_user"])
    rejected_response = client.post(
        f"/api/v2/teams/applications/{approved.pk}/reject/",
        {"version": approved.version}, format="json",
    )
    assert rejected_response.status_code == 200, rejected_response.data

    approved.refresh_from_db()
    assert approved.status == TeamApplication.Status.REJECTED
    assert Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count() == 20 - member_count
    assert Admission.objects.filter(application_id__in=application_ids).count() == 0
    assert Application.objects.filter(
        pk__in=application_ids, status=ApplicationStatus.REJECTED.value,
    ).count() == member_count
    assert list(approved.member_snapshots.filter(
        submission_version=approved.snapshot_version,
    ).order_by("student_id").values_list("id", "individual_application_id")) == snapshot_ids
    current_review_ids = list(ApplicationReviewHistory.objects.filter(
        application_id__in=application_ids,
    ).order_by("id").values_list("id", flat=True))
    assert current_review_ids[:len(initial_review_ids)] == initial_review_ids
    assert len(current_review_ids) == len(initial_review_ids) + member_count
    assert ApplicationReviewHistory.objects.filter(
        application_id__in=application_ids,
        from_status=ApplicationStatus.APPROVED.value,
        to_status=ApplicationStatus.REJECTED.value,
    ).count() == member_count
    assert TeamOperationLog.objects.filter(
        team_application=approved, action="TEAM_REJECTED",
    ).count() == 1

    before_repeat = Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count()
    with pytest.raises(BusinessException):
        ctx["service"].review(
            ctx["teacher_user"], approved.pk, approved.version, False,
        )
    assert Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count() == before_repeat

    _set_state(ctx, SystemStateValue.FIRST_ROUND_OPEN.value)
    replacement_profiles = ctx["students"][3:3 + member_count]
    replacement_team = _make_team_with_members(ctx, replacement_profiles)
    replacement = ctx["service"].submit_application(
        replacement_profiles[0].user, replacement_team.pk,
        ctx["teacher"].pk, 1, replacement_team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    newly_approved = ctx["service"].review(
        ctx["teacher_user"], replacement.pk, replacement.version, True,
    )
    assert newly_approved.status == TeamApplication.Status.APPROVED
    assert Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count() == 20


def test_review_rejects_legacy_approved_team_with_rejected_member_snapshots(team_context):
    """Legacy inconsistent rows must not be partially rewritten by a team review."""
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:3])
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)

    # Mirrors a production legacy shape: team row says approved while each
    # snapshot's individual application was independently rejected.
    app.status = TeamApplication.Status.APPROVED
    app.save(update_fields=("status", "updated_at"))
    members = list(app.member_snapshots.filter(submission_version=app.snapshot_version))
    Application.objects.filter(
        pk__in=[row.individual_application_id for row in members],
    ).update(status=ApplicationStatus.REJECTED.value)

    teacher_client = APIClient()
    teacher_client.force_authenticate(user=ctx["teacher_user"])
    listed = teacher_client.get(
        f'/api/v2/teams/teacher-applications/?academic_year={ctx["year"].pk}'
    )
    assert listed.status_code == 200
    row = next(item for item in listed.data["data"] if item["id"] == app.pk)
    assert row["integrity_warning"] is True

    with pytest.raises(BusinessException):
        ctx["service"].review(ctx["teacher_user"], app.pk, app.version, False)

    app.refresh_from_db()
    assert app.status == TeamApplication.Status.APPROVED
    assert Application.objects.filter(
        pk__in=[row.individual_application_id for row in members],
        status=ApplicationStatus.REJECTED.value,
    ).count() == len(members)
    assert Admission.objects.filter(
        application_id__in=[row.individual_application_id for row in members],
    ).count() == 0
    assert ApplicationReviewHistory.objects.filter(
        application_id__in=[row.individual_application_id for row in members],
    ).count() == 0


def test_team_approval_rolls_back_when_quota_is_insufficient(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    for profile in ctx["students"][2:6]:
        ctx["service"].admission_service.allocate(
            academic_year_id=ctx["year"].pk, student_id=profile.pk,
            teacher_id=ctx["teacher"].pk, source=AdmissionSource.MANUAL.value,
        )
    with pytest.raises(BusinessException):
        ctx["service"].review(ctx["teacher_user"], app.pk, app.version, True)
    app.refresh_from_db()
    assert app.status == TeamApplication.Status.PENDING
    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 4
    assert Application.objects.filter(
        pk__in=app.member_snapshots.values("individual_application_id"),
        status=ApplicationStatus.PENDING.value,
    ).count() == 2


def test_create_single_member_team_and_invitation_keeps_history(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    assert team.active_member_count == 1
    assert TeamMembership.objects.filter(team=team).count() == 1

    invitation = _invite_and_accept(ctx, team, ctx["students"][1])
    assert invitation.status == TeamInvitation.Status.ACCEPTED
    assert team.active_member_count == 2
    assert TeamInvitation.objects.filter(pk=invitation.pk).exists()


def test_invitation_rejection_keeps_history_without_joining(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    invitation = ctx["service"].invite(
        ctx["leader"].user, team.pk, ctx["students"][1].pk, team.version,
    )
    team.refresh_from_db()
    ctx["service"].respond_invitation(
        ctx["students"][1].user, invitation.pk, invitation.version,
        team.version, False,
    )
    team.refresh_from_db()
    invitation.refresh_from_db()
    assert invitation.status == TeamInvitation.Status.REJECTED
    assert team.active_member_count == 1
    assert TeamMembership.objects.filter(team=team).count() == 1
    assert TeamOperationLog.objects.filter(team=team, action="INVITATION_REJECTED").count() == 1


def test_invitation_expires_after_exactly_72_hours_and_can_be_reissued(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    invitee = ctx["students"][1]
    invitation = ctx["service"].invite(ctx["leader"].user, team.pk, invitee.pk, team.version)
    assert invitation.expires_at - invitation.created_at == timedelta(hours=72)
    team.refresh_from_db()

    with patch("apps.teams.services.timezone.now", return_value=invitation.expires_at + timedelta(seconds=1)):
        expired = ctx["service"].respond_invitation(
            invitee.user, invitation.pk, invitation.version, team.version, True,
        )
    assert expired.status == TeamInvitation.Status.EXPIRED
    assert not TeamMembership.objects.filter(academic_year=ctx["year"], student=invitee).exists()
    refreshed = ctx["service"].invite(ctx["leader"].user, team.pk, invitee.pk, team.version)
    assert refreshed.pk != invitation.pk
    invitation.refresh_from_db()
    assert invitation.status == TeamInvitation.Status.EXPIRED
    assert TeamInvitation.objects.filter(team=team, invitee=invitee).count() == 2


@pytest.mark.parametrize(("quota", "should_succeed", "expected_remaining"), [(4, False, 4), (5, True, 0), (6, True, 1)])
def test_admin_final_assignment_is_all_or_nothing_for_whole_team(team_context, admin_user, quota, should_succeed, expected_remaining):
    ctx = team_context
    ctx["quota"].max_quota = quota
    ctx["quota"].save(update_fields=("max_quota", "updated_at"))
    team = _make_team_with_members(ctx, ctx["students"][:5])
    _set_state(ctx, SystemStateValue.AUTO_ASSIGN.value)

    options = ctx["service"].final_assignment_options(admin_user, team.pk)
    assert options["member_count"] == 5
    teacher_option = next(row for row in options["teachers"] if row["teacher_id"] == ctx["teacher"].pk)
    assert teacher_option["remaining_quota"] == quota
    assert teacher_option["eligible"] is should_succeed
    if not should_succeed:
        with pytest.raises(BusinessException, match="剩余名额不足"):
            ctx["service"].manual_assign_team(admin_user, team.pk, ctx["teacher"].pk, team.version)
        assert Admission.objects.filter(academic_year=ctx["year"]).count() == 0
        return

    created = ctx["service"].manual_assign_team(admin_user, team.pk, ctx["teacher"].pk, team.version)
    assert len(created) == 5
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 5
    assert quota - Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == expected_remaining
    assert all(row.source == AdmissionSource.MANUAL.value for row in created)
    with pytest.raises(BusinessException, match="已有录取记录"):
        ctx["service"].manual_assign_team(admin_user, team.pk, ctx["teacher"].pk, team.version)
    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 5


def test_admin_final_assignment_api_and_student_forbidden(team_context, admin_user):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:5])
    _set_state(ctx, SystemStateValue.AUTO_ASSIGN.value)
    client = APIClient()
    client.force_authenticate(admin_user)

    options = client.get(f"/api/v2/teams/{team.pk}/assignment-options/")
    assert options.status_code == 200
    option = next(item for item in options.data["data"]["teachers"] if item["teacher_id"] == ctx["teacher"].pk)
    assert option["eligible"] is True
    assert option["remaining_quota"] == 5

    assigned = client.post(
        f"/api/v2/teams/{team.pk}/manual-assign/",
        {"teacher_id": ctx["teacher"].pk, "version": team.version},
        format="json",
    )
    assert assigned.status_code == 201
    assert assigned.data["data"]["assigned_count"] == 5
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 5
    admissions = client.get(f'/api/v2/assignments/admissions/?academic_year={ctx["year"].pk}')
    assert admissions.status_code == 200
    assert {row["team_no"] for row in admissions.data["data"]["list"]} == {team.team_no}

    student_client = APIClient()
    student_client.force_authenticate(ctx["students"][5].user)
    forbidden = student_client.post(
        f"/api/v2/teams/{team.pk}/manual-assign/",
        {"teacher_id": ctx["teacher"].pk, "version": team.version},
        format="json",
    )
    assert forbidden.status_code == 403
    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 5


def test_legacy_individual_admin_assignment_cannot_split_active_team(team_context, admin_user):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    _set_state(ctx, SystemStateValue.AUTO_ASSIGN.value)

    with pytest.raises(BusinessException, match="请使用整队分配"):
        AdmissionService().manual_assign(
            academic_year_id=ctx["year"].pk,
            student_id=ctx["leader"].pk,
            teacher_id=ctx["teacher"].pk,
            operator_user=admin_user,
        )
    assert not Admission.objects.filter(academic_year=ctx["year"]).exists()
    assert TeamMembership.objects.filter(team=team, student=ctx["leader"]).exists()


def test_rejected_team_cannot_be_individually_admitted_or_auto_allocated(team_context, admin_user):
    """Old individual paths must not revive one projection of a rejected team."""
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    application = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    member_ids = list(application.member_snapshots.values_list(
        "individual_application_id", flat=True,
    ))
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    application = ctx["service"].review(
        ctx["teacher_user"], application.pk, application.version, False,
    )
    assert application.status == TeamApplication.Status.REJECTED
    assert set(Application.objects.filter(pk__in=member_ids).values_list("status", flat=True)) == {
        ApplicationStatus.REJECTED.value,
    }

    individual = ApplicationService()
    for member_application_id in member_ids:
        with pytest.raises(BusinessException, match="队伍志愿"):
            individual.approve(member_application_id, ctx["teacher_user"])
        with pytest.raises(BusinessException, match="队伍志愿"):
            individual.change_review_result(
                member_application_id, ApplicationStatus.APPROVED.value,
                ctx["teacher_user"],
            )
        with pytest.raises(BusinessException, match="队伍志愿"):
            individual.revoke_approval(member_application_id, ctx["teacher_user"])

    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 0
    _set_state(ctx, SystemStateValue.AUTO_ASSIGN.value)
    with pytest.raises(BusinessException, match="请使用整队分配"):
        AdmissionService().manual_assign(
            academic_year_id=ctx["year"].pk,
            student_id=ctx["leader"].pk,
            teacher_id=ctx["teacher"].pk,
            operator_user=admin_user,
        )
    from apps.assignments.services import AutoAssignmentService
    guard = AutoAssignmentService.team_assignment_guard(ctx["year"].pk)
    assert guard["blocked"] is True
    assert guard["teams"][0]["team_id"] == team.pk
    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 0


def test_expired_invitation_api_returns_conflict_and_persists_expiration(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    invitation = ctx["service"].invite(ctx["leader"].user, team.pk, ctx["students"][1].pk, team.version)
    team.refresh_from_db()
    invitation.refresh_from_db()
    client = APIClient()
    client.force_authenticate(ctx["students"][1].user)

    with patch("apps.teams.services.timezone.now", return_value=invitation.expires_at + timedelta(seconds=1)):
        response = client.post(
            f"/api/v2/teams/invitations/{invitation.pk}/accept/",
            {"version": invitation.version, "team_version": team.version},
            format="json",
        )
    assert response.status_code == 409
    invitation.refresh_from_db()
    assert invitation.status == TeamInvitation.Status.EXPIRED
    assert not TeamMembership.objects.filter(academic_year=ctx["year"], student=ctx["students"][1]).exists()


def test_member_leave_and_leader_dissolve_preserve_invitation_history(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    member = ctx["students"][1]
    accepted = _invite_and_accept(ctx, team, member)
    team.refresh_from_db()
    team = ctx["service"].change_membership(member.user, team.pk, team.version)
    assert team.active_member_count == 1
    assert TeamInvitation.objects.get(pk=accepted.pk).status == TeamInvitation.Status.ACCEPTED

    pending = ctx["service"].invite(
        ctx["leader"].user, team.pk, ctx["students"][2].pk, team.version,
    )
    team.refresh_from_db()
    team = ctx["service"].change_membership(
        ctx["leader"].user, team.pk, team.version, dissolve=True,
    )
    pending.refresh_from_db()
    assert team.status == StudentTeam.Status.DISSOLVED
    assert team.active_member_count == 0
    assert TeamMembership.objects.filter(team=team).count() == 0
    assert pending.status == TeamInvitation.Status.REVOKED
    assert TeamInvitation.objects.filter(team=team, pk=accepted.pk).exists()


def test_rejected_team_application_projects_to_all_members_and_blocks_member_changes(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    _invite_and_accept(ctx, team, ctx["students"][1])
    team.refresh_from_db()
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    team.refresh_from_db()
    with pytest.raises(BusinessException, match="志愿已提交"):
        ctx["service"].change_membership(
            ctx["leader"].user, team.pk, team.version, dissolve=True,
        )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    rejected = ctx["service"].review(ctx["teacher_user"], app.pk, app.version, False)
    assert rejected.status == TeamApplication.Status.REJECTED
    assert Application.objects.filter(
        pk__in=TeamApplicationMember.objects.filter(
            team_application=app, submission_version=app.snapshot_version,
        ).values("individual_application_id"),
        status=ApplicationStatus.REJECTED.value,
    ).count() == 2
    assert ApplicationReviewHistory.objects.filter(
        to_status=ApplicationStatus.REJECTED.value,
    ).count() == 2
    assert Admission.objects.filter(academic_year=ctx["year"]).count() == 0


def test_rejected_team_application_can_be_resubmitted_without_rewriting_history(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    first = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    old_snapshot_ids = list(first.member_snapshots.filter(
        submission_version=first.snapshot_version,
    ).order_by("student_id").values_list("individual_application_id", flat=True))
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    rejected = ctx["service"].review(
        ctx["teacher_user"], first.pk, first.version, False,
    )
    assert rejected.status == TeamApplication.Status.REJECTED
    old_snapshot_version = rejected.snapshot_version
    old_review_ids = list(ApplicationReviewHistory.objects.filter(
        application_id__in=old_snapshot_ids,
    ).order_by("application_id", "id").values_list("id", flat=True))

    _set_state(ctx, SystemStateValue.FIRST_ROUND_OPEN.value)
    team.refresh_from_db()
    resubmitted = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )

    assert resubmitted.pk == first.pk
    assert resubmitted.status == TeamApplication.Status.PENDING
    assert resubmitted.snapshot_version > old_snapshot_version
    new_snapshot_ids = list(resubmitted.member_snapshots.filter(
        submission_version=resubmitted.snapshot_version,
    ).order_by("student_id").values_list("individual_application_id", flat=True))
    assert len(new_snapshot_ids) == len(old_snapshot_ids) == 2
    assert set(new_snapshot_ids).isdisjoint(old_snapshot_ids)
    assert set(Application.objects.filter(pk__in=old_snapshot_ids).values_list("status", flat=True)) == {
        ApplicationStatus.REJECTED.value,
    }
    assert set(Application.objects.filter(pk__in=new_snapshot_ids).values_list("status", flat=True)) == {
        ApplicationStatus.PENDING.value,
    }
    assert list(TeamApplicationMember.objects.filter(
        team_application=resubmitted, submission_version=old_snapshot_version,
    ).order_by("student_id").values_list("individual_application_id", flat=True)) == old_snapshot_ids
    assert list(ApplicationReviewHistory.objects.filter(
        application_id__in=old_snapshot_ids,
    ).order_by("application_id", "id").values_list("id", flat=True)) == old_review_ids


def test_invite_rejects_cross_class_and_duplicate_pending(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    other = ctx["students"][1]
    other.class_name = "计科2402"
    other.save(update_fields=("class_name", "updated_at"))
    with pytest.raises(BusinessException, match="本班"):
        ctx["service"].invite(ctx["leader"].user, team.pk, other.pk, team.version)

    other.class_name = ctx["leader"].class_name
    other.save(update_fields=("class_name", "updated_at"))
    ctx["service"].invite(ctx["leader"].user, team.pk, other.pk, team.version)
    team.refresh_from_db()
    with pytest.raises(BusinessException, match="已向该学生发送"):
        ctx["service"].invite(ctx["leader"].user, team.pk, other.pk, team.version)


def test_team_capacity_is_five_and_sixth_member_is_rejected(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    for profile in ctx["students"][1:5]:
        _invite_and_accept(ctx, team, profile)
    team.refresh_from_db()
    assert team.active_member_count == 5
    with pytest.raises(BusinessException, match="上限"):
        ctx["service"].invite(ctx["leader"].user, team.pk, ctx["students"][5].pk, team.version)


@pytest.mark.parametrize(("major", "limit"), [
    ("数字媒体技术", 5),
    ("动漫制作技术", 5),
    ("动漫技术", 5),
    ("大数据技术", 3),
])
def test_word4_team_capacity_uses_all_member_majors(team_context, major, limit):
    ctx = team_context
    for profile in ctx["students"]:
        profile.major = major
        profile.save(update_fields=("major", "updated_at"))
    catalogue, _ = Major.objects.get_or_create(name=major, normalized_name=major)
    ctx["teacher"].majors.set([catalogue])
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    for profile in ctx["students"][1:limit]:
        _invite_and_accept(ctx, team, profile)
    team.refresh_from_db()
    detail = ctx["service"].get_my_team(ctx["leader"].user, ctx["year"].pk)
    assert team.active_member_count == detail["max_members"] == limit
    with pytest.raises(BusinessException, match="上限"):
        ctx["service"].invite(ctx["leader"].user, team.pk, ctx["students"][limit].pk, team.version)


def test_extended_major_invitation_cannot_raise_mixed_team_limit(team_context):
    ctx = team_context
    ctx["leader"].major = "大数据技术"
    ctx["leader"].save(update_fields=("major", "updated_at"))
    for profile in ctx["students"][1:3]:
        profile.major = "大数据技术"
        profile.save(update_fields=("major", "updated_at"))
    ctx["students"][3].major = "数字媒体技术"
    ctx["students"][3].save(update_fields=("major", "updated_at"))
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    _invite_and_accept(ctx, team, ctx["students"][1])
    team.refresh_from_db()
    _invite_and_accept(ctx, team, ctx["students"][2])
    team.refresh_from_db()
    with pytest.raises(BusinessException, match="上限为 3 人"):
        ctx["service"].invite(ctx["leader"].user, team.pk, ctx["students"][3].pk, team.version)


def test_team_review_is_atomic_per_student_and_records_history(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    for profile in ctx["students"][1:5]:
        _invite_and_accept(ctx, team, profile)
        team.refresh_from_db()
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    teacher_client = APIClient()
    teacher_client.force_authenticate(ctx["teacher_user"])
    listed = teacher_client.get(f"/api/v2/teams/teacher-applications/?academic_year={ctx['year'].pk}")
    assert listed.status_code == 200
    application_data = listed.data["data"][0]
    assert application_data["team_no"] == team.team_no
    assert application_data["round_display"] == "第一轮"
    assert application_data["status_display"] == "待审核"
    assert {member["student_name"] for member in application_data["members"]} == {
        profile.name for profile in ctx["students"][:5]
    }
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    approved = ctx["service"].review(ctx["teacher_user"], app.pk, app.version, True)

    assert approved.status == TeamApplication.Status.APPROVED
    assert Application.objects.filter(academic_year=ctx["year"], status=ApplicationStatus.APPROVED.value).count() == 5
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 5
    assert ApplicationReviewHistory.objects.filter(to_status=ApplicationStatus.APPROVED.value).count() == 5
    assert TeamApplicationMember.objects.filter(team_application=app, submission_version=app.snapshot_version).count() == 5


def test_round_two_cancel_reapply_preserves_first_round_snapshot(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    _invite_and_accept(ctx, team, ctx["students"][1])
    historical_cancelled = Application.objects.create(
        academic_year=ctx["year"], student=ctx["leader"],
        teacher=ctx["teacher"], round=1,
        status=ApplicationStatus.CANCELLED.value,
    )
    first = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    ctx["service"].review(ctx["teacher_user"], first.pk, first.version, False)

    third = ctx["students"][2]
    Application.objects.create(
        academic_year=ctx["year"], student=third, teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.REJECTED.value,
    )
    _set_state(ctx, SystemStateValue.SECOND_ROUND_OPEN.value)
    team.refresh_from_db()
    _invite_and_accept(ctx, team, third)
    team.refresh_from_db()
    second = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 2, team.version,
    )
    historical_cancelled.refresh_from_db()
    assert historical_cancelled.status == ApplicationStatus.CANCELLED.value
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 3
    first_snapshot_ids = set(TeamApplicationMember.objects.filter(
        team_application=first, submission_version=first.snapshot_version,
    ).values_list("student_id", flat=True))
    assert first_snapshot_ids == {ctx["students"][0].pk, ctx["students"][1].pk}

    cancelled = ctx["service"].cancel_application(ctx["leader"].user, second.pk, second.version)
    assert cancelled.status == TeamApplication.Status.CANCELLED
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 0
    team.refresh_from_db()
    reissued = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 2, team.version,
    )
    assert reissued.version == second.version + 2
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 3


def test_cancelled_personal_application_does_not_block_team_application(team_context):
    ctx = team_context
    student = ctx["students"][0]
    personal = Application.objects.create(
        pk=240,
        academic_year=ctx["year"], student=student, teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.CANCELLED.value,
    )
    old_team = StudentTeam.objects.create(
        pk=214, academic_year=ctx["year"], team_no="HIST-214", leader=student,
        status=StudentTeam.Status.DISSOLVED, active_member_count=1,
        dissolved_at=timezone.now(),
    )
    old_submitted_at = timezone.now() - timedelta(days=2)
    old_cancelled_at = timezone.now() - timedelta(days=1)
    old_team_application = TeamApplication.objects.create(
        pk=127, team=old_team, academic_year=ctx["year"], teacher=ctx["teacher"],
        round=1, status=TeamApplication.Status.CANCELLED, version=2,
        snapshot_version=1, submitted_by=ctx["leader"].user,
        submitted_at=old_submitted_at, cancelled_at=old_cancelled_at,
    )
    old_snapshot = TeamApplicationMember.objects.create(
        team_application=old_team_application, submission_version=1,
        student=student, individual_application=personal, position=1,
        student_name_snapshot=student.name,
        student_number_snapshot=student.student_number,
        class_name_snapshot=student.class_name,
    )
    team = _make_team_with_members(ctx, [student])

    submitted = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )

    personal.refresh_from_db()
    assert submitted.status == TeamApplication.Status.PENDING
    assert personal.status == ApplicationStatus.CANCELLED.value
    snapshot = TeamApplicationMember.objects.get(
        team_application=submitted, submission_version=submitted.snapshot_version,
        student=student,
    )
    assert snapshot.individual_application_id != personal.pk
    assert snapshot.individual_application.status == ApplicationStatus.PENDING.value
    old_team_application.refresh_from_db()
    old_snapshot.refresh_from_db()
    assert old_team_application.pk == 127
    assert old_team_application.status == TeamApplication.Status.CANCELLED
    assert old_team_application.submitted_at == old_submitted_at
    assert old_team_application.cancelled_at == old_cancelled_at
    assert old_snapshot.individual_application_id == 240
    assert old_snapshot.submission_version == 1


def test_effective_personal_application_still_blocks_team_application(team_context):
    ctx = team_context
    student = ctx["students"][0]
    team = _make_team_with_members(ctx, [student])
    personal = Application.objects.create(
        academic_year=ctx["year"], student=student, teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.PENDING.value,
    )

    with pytest.raises(BusinessException, match="已存在个人志愿"):
        ctx["service"].submit_application(
            ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
        )

    personal.refresh_from_db()
    assert personal.status == ApplicationStatus.PENDING.value
    assert not TeamApplication.objects.filter(team=team).exists()
    assert Application.objects.filter(
        academic_year=ctx["year"], student=student, round=1,
        status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
    ).count() == 1


def test_cancel_refuses_inconsistent_approved_team_without_releasing_admissions(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    first = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    ctx["service"].review(ctx["teacher_user"], first.pk, first.version, False)

    third = ctx["students"][2]
    Application.objects.create(
        academic_year=ctx["year"], student=third, teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.REJECTED.value,
    )
    _set_state(ctx, SystemStateValue.SECOND_ROUND_OPEN.value)
    team.refresh_from_db()
    _invite_and_accept(ctx, team, third)
    team.refresh_from_db()
    second = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 2, team.version,
    )
    members = list(second.member_snapshots.filter(
        submission_version=second.snapshot_version,
    ))
    Application.objects.filter(
        pk__in=[row.individual_application_id for row in members],
    ).update(status=ApplicationStatus.REJECTED.value)

    team_view = ctx["service"].get_my_team(ctx["leader"].user, ctx["year"].pk)
    assert team_view["applications"][-1]["integrity_warning"] is True
    with pytest.raises(BusinessException, match="队伍申请成员快照与个人申请不一致"):
        ctx["service"].cancel_application(ctx["leader"].user, second.pk, second.version)

    second.refresh_from_db()
    assert second.status == TeamApplication.Status.APPROVED
    assert Admission.objects.filter(
        academic_year=ctx["year"], teacher=ctx["teacher"],
    ).count() == len(members)
    assert Application.objects.filter(
        pk__in=[row.individual_application_id for row in members],
        status=ApplicationStatus.REJECTED.value,
    ).count() == len(members)


def test_my_team_detail_includes_first_round_status_for_every_member(team_context):
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    Application.objects.create(
        academic_year=ctx["year"], student=ctx["students"][0], teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.CANCELLED.value,
    )
    Application.objects.create(
        academic_year=ctx["year"], student=ctx["students"][0], teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.REJECTED.value,
    )
    Application.objects.create(
        academic_year=ctx["year"], student=ctx["students"][1], teacher=ctx["teacher"],
        round=1, status=ApplicationStatus.PENDING.value,
    )
    Application.objects.create(
        academic_year=ctx["year"], student=ctx["students"][0], teacher=ctx["teacher"],
        round=2, status=ApplicationStatus.CANCELLED.value,
    )
    Application.objects.create(
        academic_year=ctx["year"], student=ctx["students"][1], teacher=ctx["teacher"],
        round=2, status=ApplicationStatus.PENDING.value,
    )

    detail = ctx["service"].get_my_team(ctx["leader"].user, ctx["year"].pk)

    statuses = {member["student_id"]: (member["first_round_application_status"], member["second_round_application_status"])
                for member in detail["members"]}
    assert statuses == {
        ctx["students"][0].pk: (ApplicationStatus.REJECTED.value, ApplicationStatus.CANCELLED.value),
        ctx["students"][1].pk: (ApplicationStatus.PENDING.value, ApplicationStatus.PENDING.value),
    }


def test_cancel_after_phase_transition_is_rejected_without_partial_updates(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    with pytest.raises(BusinessException, match="下一阶段"):
        ctx["service"].cancel_application(ctx["leader"].user, app.pk, app.version)
    app.refresh_from_db()
    assert app.status == TeamApplication.Status.PENDING
    assert Application.objects.filter(academic_year=ctx["year"], status=ApplicationStatus.PENDING.value).count() == 1


def test_dissolved_member_can_read_own_team_application_history_only(team_context):
    ctx = team_context
    team = ctx["service"].create_team(ctx["leader"].user, ctx["year"].pk)
    app = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    ctx["service"].cancel_application(ctx["leader"].user, app.pk, app.version)
    team.refresh_from_db()
    ctx["service"].change_membership(ctx["leader"].user, team.pk, team.version, dissolve=True)

    student_client = APIClient()
    student_client.force_authenticate(ctx["leader"].user)
    own_history = student_client.get(f"/api/v2/teams/history/?academic_year={ctx['year'].pk}")
    assert own_history.status_code == 200
    assert len(own_history.data["data"]) == 1
    assert own_history.data["data"][0]["team_no"] == team.team_no

    unrelated_client = APIClient()
    unrelated_client.force_authenticate(ctx["students"][1].user)
    unrelated_history = unrelated_client.get(f"/api/v2/teams/history/?academic_year={ctx['year'].pk}")
    assert unrelated_history.status_code == 200
    assert unrelated_history.data["data"] == []


def test_student_api_is_role_limited_and_admin_list_is_admin_only(team_context, admin_user):
    ctx = team_context
    student_client = APIClient()
    student_client.force_authenticate(ctx["leader"].user)
    response = student_client.post(
        "/api/v2/teams/", {"academic_year_id": ctx["year"].pk}, format="json",
    )
    assert response.status_code == 201
    personal = student_client.post(
        "/api/v2/applications/",
        {"academic_year": ctx["year"].pk, "teacher": ctx["teacher"].pk, "round": 1},
        format="json",
    )
    assert personal.status_code == 409
    invitation = student_client.post(
        f"/api/v2/teams/{response.data['data']['id']}/invitations/",
        {"student_id": ctx["students"][1].pk, "version": response.data["data"]["version"]},
        format="json",
    )
    assert invitation.status_code == 201

    teacher_client = APIClient()
    teacher_client.force_authenticate(ctx["teacher_user"])
    denied = teacher_client.post(
        "/api/v2/teams/", {"academic_year_id": ctx["year"].pk}, format="json",
    )
    assert denied.status_code == 403
    admin_client = APIClient()
    admin_client.force_authenticate(admin_user)
    listed = admin_client.get("/api/v2/teams/admin/teams/")
    assert listed.status_code == 200
    denied_admin = student_client.get("/api/v2/teams/admin/teams/")
    assert denied_admin.status_code == 403


@pytest.mark.django_db(transaction=True)
def test_two_teams_competing_for_same_student_only_one_invitation_can_be_accepted(team_context):
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    service = ctx["service"]
    leader_a, leader_b, invitee = ctx["students"][:3]
    team_a = service.create_team(leader_a.user, ctx["year"].pk)
    team_b = service.create_team(leader_b.user, ctx["year"].pk)
    invite_a = service.invite(leader_a.user, team_a.pk, invitee.pk, team_a.version)
    team_a.refresh_from_db()
    invite_b = service.invite(leader_b.user, team_b.pk, invitee.pk, team_b.version)
    team_a.refresh_from_db()
    team_b.refresh_from_db()
    start = Barrier(2)

    def accept(invitation_id, invitation_version, team_id, team_version):
        close_old_connections()
        try:
            from apps.users.models import User
            start.wait(timeout=10)
            service.respond_invitation(
                User.objects.get(pk=invitee.user_id), invitation_id,
                invitation_version, team_version, True,
            )
            return "accepted"
        except BusinessException:
            return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(
            lambda args: accept(*args),
            [
                (invite_a.pk, invite_a.version, team_a.pk, team_a.version),
                (invite_b.pk, invite_b.version, team_b.pk, team_b.version),
            ],
        ))

    assert outcomes.count("accepted") == 1
    assert TeamMembership.objects.filter(academic_year=ctx["year"], student=invitee).count() == 1
    assert TeamInvitation.objects.filter(invitee=invitee, status=TeamInvitation.Status.ACCEPTED).count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_students_competing_for_last_team_slot_only_one_can_join(team_context):
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    service = ctx["service"]
    team = service.create_team(ctx["leader"].user, ctx["year"].pk)
    for profile in ctx["students"][1:4]:
        _invite_and_accept(ctx, team, profile)
    team.refresh_from_db()
    invitation_rows = []
    for profile in ctx["students"][4:6]:
        invitation = service.invite(ctx["leader"].user, team.pk, profile.pk, team.version)
        team.refresh_from_db()
        invitation_rows.append((invitation, profile))
    expected_team_version = team.version
    start = Barrier(2)

    def accept(invitation_id, invitation_version, student_user_id):
        close_old_connections()
        try:
            from apps.users.models import User
            start.wait(timeout=10)
            service.respond_invitation(
                User.objects.get(pk=student_user_id), invitation_id,
                invitation_version, expected_team_version, True,
            )
            return "accepted"
        except BusinessException:
            return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(
            lambda args: accept(*args),
            [(invitation.pk, invitation.version, profile.user_id) for invitation, profile in invitation_rows],
        ))

    team.refresh_from_db()
    assert outcomes.count("accepted") == 1
    assert team.active_member_count == 5
    assert TeamMembership.objects.filter(team=team).count() == 5


@pytest.mark.django_db(transaction=True)
def test_concurrent_same_team_review_commits_one_terminal_decision(team_context):
    """Two simultaneous teacher actions on one review must produce one decision."""
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    team = _make_team_with_members(ctx, ctx["students"][:2])
    application = ctx["service"].submit_application(
        ctx["leader"].user, team.pk, ctx["teacher"].pk, 1, team.version,
    )
    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    barrier = Barrier(2)

    def approve():
        close_old_connections()
        try:
            from apps.users.models import User as Account
            actor = Account.objects.get(pk=ctx["teacher_user"].pk)
            barrier.wait(timeout=10)
            ctx["service"].review(actor, application.pk, application.version, True)
            return "approved"
        except BusinessException:
            return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: approve(), range(2)))

    assert outcomes.count("approved") == 1
    assert outcomes.count("conflict") == 1
    application.refresh_from_db()
    assert application.status == TeamApplication.Status.APPROVED
    assert TeamApplication.objects.filter(pk=application.pk).count() == 1
    assert Application.objects.filter(
        pk__in=application.member_snapshots.values("individual_application_id"),
        status=ApplicationStatus.APPROVED.value,
    ).count() == 2
    assert Admission.objects.filter(
        academic_year=ctx["year"], student__in=ctx["students"][:2],
    ).count() == 2
    assert ApplicationReviewHistory.objects.filter(
        application_id__in=application.member_snapshots.values("individual_application_id"),
    ).count() == 2


@pytest.mark.django_db(transaction=True)
def test_two_five_member_teams_compete_for_last_five_teacher_seats(team_context):
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    profiles = list(ctx["students"])
    for index in range(8, 11):
        account = User.objects.create_user(
            username=f"team_competitor_{index}", password="TestPass123!",
            role=UserRole.STUDENT.value, status=1,
        )
        profiles.append(StudentProfile.objects.create(
            user=account, student_number=f"2024{index:04d}",
            name=f"竞争学生{index}", major="数字媒体技术",
            class_name="计科2401",
        ))

    applications = []
    for group in (profiles[:5], profiles[5:10]):
        leader = group[0]
        team = ctx["service"].create_team(leader.user, ctx["year"].pk)
        for profile in group[1:]:
            team.refresh_from_db()
            invitation = ctx["service"].invite(
                leader.user, team.pk, profile.pk, team.version,
            )
            team.refresh_from_db()
            ctx["service"].respond_invitation(
                profile.user, invitation.pk, invitation.version, team.version, True,
            )
        team.refresh_from_db()
        app = ctx["service"].submit_application(
            group[0].user, team.pk, ctx["teacher"].pk, 1, team.version,
        )
        applications.append(app)

    _set_state(ctx, SystemStateValue.TEACHER_REVIEW.value)
    barrier = Barrier(2)

    def approve(application_id, version, teacher_user_id):
        close_old_connections()
        try:
            from apps.users.models import User as Account
            barrier.wait(timeout=10)
            ctx["service"].review(
                Account.objects.get(pk=teacher_user_id), application_id, version, True,
            )
            return "approved"
        except BusinessException:
            return "quota_conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(
            lambda app: approve(app.pk, app.version, ctx["teacher_user"].pk),
            applications,
        ))

    assert outcomes.count("approved") == 1
    assert outcomes.count("quota_conflict") == 1
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 5
    assert Application.objects.filter(
        academic_year=ctx["year"], status=ApplicationStatus.APPROVED.value,
    ).count() == 5
    assert TeamApplication.objects.filter(status=TeamApplication.Status.APPROVED).count() == 1
    assert TeamApplication.objects.filter(status=TeamApplication.Status.PENDING).count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_five_member_teams_compete_for_last_five_manual_assignment_seats(team_context, admin_user):
    if connection.vendor != "mysql":
        pytest.skip("Row-lock concurrency is validated against isolated MySQL, not SQLite")
    ctx = team_context
    ctx["quota"].max_quota = 5
    ctx["quota"].save(update_fields=("max_quota", "updated_at"))
    profiles = list(ctx["students"])
    for index in range(8, 11):
        account = User.objects.create_user(
            username=f"team_assign_competitor_{index}", password="TestPass123!",
            role=UserRole.STUDENT.value, status=1,
        )
        profiles.append(StudentProfile.objects.create(
            user=account, student_number=f"2025{index:04d}",
            name=f"分配竞争学生{index}", major="数字媒体技术", class_name="计科2401",
        ))
    teams = [_make_team_with_members(ctx, profiles[:5]), _make_team_with_members(ctx, profiles[5:10])]
    _set_state(ctx, SystemStateValue.AUTO_ASSIGN.value)
    barrier = Barrier(2)

    def assign(team_id, version, teacher_id, admin_id):
        close_old_connections()
        try:
            from apps.users.models import User as Account
            barrier.wait(timeout=10)
            ctx["service"].manual_assign_team(Account.objects.get(pk=admin_id), team_id, teacher_id, version)
            return "assigned"
        except BusinessException:
            return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(
            lambda team: assign(team.pk, team.version, ctx["teacher"].pk, admin_user.pk),
            teams,
        ))

    assert outcomes.count("assigned") == 1
    assert outcomes.count("conflict") == 1
    assert Admission.objects.filter(academic_year=ctx["year"], teacher=ctx["teacher"]).count() == 5
    assert TeamOperationLog.objects.filter(action="TEAM_MANUAL_ASSIGNED").count() == 1
