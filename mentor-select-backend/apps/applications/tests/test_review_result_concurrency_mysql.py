"""MySQL-only race for the last quota seat while changing review decisions."""
from __future__ import annotations

import threading

import pytest
from django.db import connections
from django.utils import timezone

from apps.academic_year.models import AcademicYear
from apps.applications.models import Application, ApplicationReviewHistory
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.common.enums import (
    AcademicYearStatus,
    ApplicationRound,
    ApplicationStatus,
    SystemStateValue,
    UserRole,
    UserStatus,
)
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
        reason="MySQL InnoDB row locks are required; SQLite is not concurrency evidence.",
    ),
]


def test_two_rejected_applications_cannot_claim_the_last_seat():
    year = AcademicYear.objects.create(
        name="review-race-2026",
        start_year=2026,
        end_year=2027,
        status=AcademicYearStatus.ACTIVE.value,
    )
    teacher_user = User.objects.create_user(
        username="review_race_teacher",
        password="Local-Test-Only-123!",
        role=UserRole.TEACHER.value,
        status=UserStatus.ACTIVE.value,
    )
    teacher_profile = TeacherProfile.objects.create(
        user=teacher_user,
        teacher_number="RACE-T-01",
        name="并发测试导师",
        college="隔离学院",
    )
    major = Major.objects.create(name="隔离测试", normalized_name="隔离测试")
    teacher_profile.majors.add(major)
    students = []
    applications = []
    for index in range(2):
        user = User.objects.create_user(
            username=f"review_race_student_{index}",
            password="Local-Test-Only-123!",
            role=UserRole.STUDENT.value,
            status=UserStatus.ACTIVE.value,
        )
        student = StudentProfile.objects.create(
            user=user,
            student_number=f"RACE-S-{index:02d}",
            name=f"并发学生{index}",
            major="隔离测试",
            class_name="并发测试班",
        )
        students.append(student)
        applications.append(
            Application.objects.create(
                academic_year=year,
                student=student,
                teacher=teacher_profile,
                round=ApplicationRound.FIRST_ROUND.value,
                status=ApplicationStatus.REJECTED.value,
            )
        )
    SystemState.objects.create(
        academic_year=year,
        current_state=SystemStateValue.TEACHER_REVIEW.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(academic_year=year, teacher=teacher_profile, max_quota=1)

    barrier = threading.Barrier(2)
    results: list[tuple[str, str | None]] = [("unset", None), ("unset", None)]

    def worker(index: int) -> None:
        connections.close_all()
        try:
            operator = User.objects.get(pk=teacher_user.pk)
            barrier.wait(timeout=20)
            ApplicationService().change_review_result(
                applications[index].pk,
                ApplicationStatus.APPROVED.value,
                operator,
            )
            results[index] = ("approved", None)
        except BusinessException as exc:
            results[index] = ("business-rejected", str(exc.detail))
        except Exception as exc:  # must fail on DB/deadlock/unexpected errors
            results[index] = ("unexpected", type(exc).__name__)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "worker hung or deadlocked"
    assert sorted(item[0] for item in results) == ["approved", "business-rejected"]
    assert Admission.objects.filter(academic_year=year, teacher=teacher_profile).count() == 1
    assert Application.objects.filter(
        academic_year=year, status=ApplicationStatus.APPROVED.value
    ).count() == 1
    assert ApplicationReviewHistory.objects.filter(
        application__academic_year=year,
        from_status=ApplicationStatus.REJECTED.value,
        to_status=ApplicationStatus.APPROVED.value,
    ).count() == 1
