"""MySQL-only optimistic-lock race tests for application updates."""
from __future__ import annotations

import threading

import pytest
from django.db import connections
from django.db.models import F
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.academic_year.models import AcademicYear
from apps.applications.models import Application
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.common.enums import (
    AdmissionSource,
    AcademicYearStatus,
    ApplicationRound,
    ApplicationStatus,
    SystemStateValue,
    UserRole,
    UserStatus,
)
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import BusinessException
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teachers.models import Major, TeacherProfile, TeacherQuota
from apps.users.models import User


try:
    _VENDOR = connections["default"].vendor
except Exception:  # pragma: no cover - missing test database configuration
    _VENDOR = "unknown"

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        _VENDOR != "mysql",
        reason="Optimistic-lock race requires independent MySQL transactions.",
    ),
]


def test_two_same_version_first_round_updates_return_one_conflict():
    year = AcademicYear.objects.create(
        name="opt-lock-2026",
        start_year=2026,
        end_year=2027,
        status=AcademicYearStatus.ACTIVE.value,
    )
    student_user = User.objects.create_user(
        username="opt_lock_student",
        password="Local-Test-Only-123!",
        role=UserRole.STUDENT.value,
        status=UserStatus.ACTIVE.value,
    )
    student_profile = StudentProfile.objects.create(
        user=student_user,
        student_number="OPT-S-2026",
        name="乐观锁测试学生",
        major="隔离测试",
        class_name="OPT-班级",
    )
    major = Major.objects.create(name="隔离测试", normalized_name="隔离测试")
    teachers = []
    for index in range(3):
        user = User.objects.create_user(
            username=f"opt_lock_teacher_{index}",
            password="Local-Test-Only-123!",
            role=UserRole.TEACHER.value,
            status=UserStatus.ACTIVE.value,
        )
        profile = TeacherProfile.objects.create(
            user=user,
            teacher_number=f"OPT-T-{index}",
            name=f"隔离导师{index}",
            college="隔离学院",
        )
        profile.majors.add(major)
        teachers.append((user, profile))

    SystemState.objects.create(
        academic_year=year,
        current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    application = Application.objects.create(
        academic_year=year,
        student=student_profile,
        teacher=teachers[0][1],
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
        version=1,
    )

    refresh = RefreshToken.for_user(student_user)
    refresh["auth_version"] = student_user.auth_token_version
    token = str(refresh.access_token)
    barrier = threading.Barrier(2)
    results: list[int | str] = ["unset", "unset"]

    def worker(index: int) -> None:
        connections.close_all()
        try:
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            barrier.wait(timeout=10)
            response = client.post(
                "/api/v2/applications/",
                {
                    "academic_year": year.pk,
                    "teacher": teachers[index + 1][0].pk,
                    "round": ApplicationRound.FIRST_ROUND.value,
                    "version": 1,
                },
                format="json",
            )
            results[index] = response.status_code
        except Exception as exc:  # surface worker errors to the main test
            results[index] = f"ERROR:{type(exc).__name__}:{exc}"
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert all(not thread.is_alive() for thread in threads), "request threads did not finish"
    assert sorted(results) == [201, 409], f"expected one update and one stale conflict; got {results!r}"
    application.refresh_from_db()
    assert application.version == 2
    assert application.teacher_id in {teachers[1][0].pk, teachers[2][0].pk}
    assert Application.objects.filter(
        academic_year=year,
        student=student_profile,
        round=ApplicationRound.FIRST_ROUND.value,
    ).count() == 1


def test_round2_cancel_racing_reapply_keeps_application_and_seat_consistent():
    year = AcademicYear.objects.create(
        name="round2-race-2026",
        start_year=2026,
        end_year=2027,
        status=AcademicYearStatus.ACTIVE.value,
    )
    student_user = User.objects.create_user(
        username="round2_race_student",
        password="Local-Test-Only-123!",
        role=UserRole.STUDENT.value,
        status=UserStatus.ACTIVE.value,
    )
    student = StudentProfile.objects.create(
        user=student_user,
        student_number="R2-RACE-S",
        name="二轮并发学生",
        major="隔离测试",
        class_name="R2-班级",
    )
    teacher_user = User.objects.create_user(
        username="round2_race_teacher",
        password="Local-Test-Only-123!",
        role=UserRole.TEACHER.value,
        status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user,
        teacher_number="R2-RACE-T",
        name="二轮并发导师",
        college="隔离学院",
    )
    major = Major.objects.create(name="隔离测试", normalized_name="隔离测试")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=1)
    SystemState.objects.create(
        academic_year=year,
        current_state=SystemStateValue.SECOND_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    Application.objects.create(
        academic_year=year,
        student=student,
        teacher=teacher,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.REJECTED.value,
    )
    service = ApplicationService()
    initial = service.create(
        {
            "academic_year": year,
            "student": student,
            "teacher": teacher,
            "round": ApplicationRound.SECOND_ROUND.value,
        }
    )
    barrier = threading.Barrier(2)
    results: dict[str, object] = {}

    def cancel() -> None:
        connections.close_all()
        try:
            barrier.wait(timeout=10)
            service.cancel_second_round(
                initial.id, student_user, expected_version=initial.version
            )
            results["cancel"] = "ok"
        except Exception as exc:
            results["cancel"] = exc
        finally:
            connections.close_all()

    def reapply() -> None:
        connections.close_all()
        try:
            barrier.wait(timeout=10)
            service.create(
                {
                    "academic_year": year,
                    "student": student,
                    "teacher": teacher,
                    "round": ApplicationRound.SECOND_ROUND.value,
                }
            )
            results["reapply"] = "created"
        except BusinessException as exc:
            results["reapply"] = exc.default_code
        except Exception as exc:
            results["reapply"] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=cancel), threading.Thread(target=reapply)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert all(not thread.is_alive() for thread in threads), "round2 race threads did not finish"
    assert results.get("cancel") == "ok", f"cancel failed: {results!r}"
    assert results.get("reapply") in {
        "created",
        ErrorCode.APPLICATION_DUPLICATE,
    }, f"unexpected reapply result: {results!r}"

    current = list(
        Application.objects.filter(
            academic_year=year,
            student=student,
            round=ApplicationRound.SECOND_ROUND.value,
        )
    )
    admissions = list(
        Admission.objects.filter(
            academic_year=year,
            student=student,
            source=AdmissionSource.ADMIT_ROUND2.value,
        )
    )
    historical = next((row for row in current if row.pk == initial.pk), None)
    assert historical is not None
    assert historical.status == ApplicationStatus.CANCELLED.value
    approved = [row for row in current if row.status == ApplicationStatus.APPROVED.value]
    assert len(approved) == len(admissions)
    if approved:
        assert approved[0].pk != initial.pk
        assert admissions[0].application_id == approved[0].id
    assert len(admissions) <= 1


def test_stale_round2_cancel_version_does_not_release_seat():
    year = AcademicYear.objects.create(
        name="r2-stale-2026",
        start_year=2026,
        end_year=2027,
        status=AcademicYearStatus.ACTIVE.value,
    )
    student_user = User.objects.create_user(
        username="round2_stale_student",
        password="Local-Test-Only-123!",
        role=UserRole.STUDENT.value,
        status=UserStatus.ACTIVE.value,
    )
    student = StudentProfile.objects.create(
        user=student_user,
        student_number="R2-STALE-S",
        name="陈旧版本测试学生",
        major="隔离测试",
        class_name="R2-STALE-班级",
    )
    teacher_user = User.objects.create_user(
        username="round2_stale_teacher",
        password="Local-Test-Only-123!",
        role=UserRole.TEACHER.value,
        status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user,
        teacher_number="R2-STALE-T",
        name="陈旧版本测试导师",
        college="隔离学院",
    )
    major = Major.objects.create(name="隔离测试", normalized_name="隔离测试")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=1)
    SystemState.objects.create(
        academic_year=year,
        current_state=SystemStateValue.SECOND_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    Application.objects.create(
        academic_year=year,
        student=student,
        teacher=teacher,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.REJECTED.value,
    )
    app = ApplicationService().create({
        "academic_year": year,
        "student": student,
        "teacher": teacher,
        "round": ApplicationRound.SECOND_ROUND.value,
    })
    stale_version = app.version
    Application.objects.filter(pk=app.pk).update(version=F("version") + 1)

    with pytest.raises(BusinessException) as exc:
        ApplicationService().cancel_second_round(
            app.pk, student_user, expected_version=stale_version
        )

    assert exc.value.default_code == ErrorCode.VERSION_CONFLICT
    app.refresh_from_db()
    assert app.status == ApplicationStatus.APPROVED.value
    assert Admission.objects.filter(application=app).count() == 1
    assert Admission.objects.filter(academic_year=year, teacher=teacher).count() == 1
