import threading
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.db import connections, transaction
from django.utils import timezone

from apps.applications.models import Application
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.assignments.services import AdmissionService
from apps.durable_tasks.models import DurableTask
from apps.common.enums import (
    AdmissionSource,
    ApplicationRound,
    ApplicationStatus,
    SystemStateValue,
)
from apps.common.exceptions import BusinessException, StateTransitionError
from apps.system.models import StateHistory, SystemState, SystemStateSchedule
from apps.system.repositories import SystemStateRepository
from apps.system.services import SystemStateService
from apps.teachers.models import TeacherQuota
from apps.users.models import User
from apps.common.enums import UserRole


_requires_mysql = pytest.mark.skipif(
    connections["default"].vendor != "mysql",
    reason="MySQL row-lock serialization cannot be proven on SQLite",
)


@pytest.mark.django_db
def test_forward_must_not_open_round2_with_pending_first_round(
    academic_year, student_profile, teacher_profile
):
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)
    service.forward(academic_year.id)
    Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    )
    with pytest.raises(StateTransitionError, match="仍有第一轮申请待导师审核"):
        service.forward(academic_year.id)
    assert (
        service.get_by_academic_year(academic_year.id).current_state
        == SystemStateValue.TEACHER_REVIEW.value
    )
    assert StateHistory.objects.filter(academic_year=academic_year).count() == 2


@pytest.mark.django_db
def test_forward_allows_round2_when_no_students_submitted(
    academic_year,
):
    """Unsubmitted students do not create a pending application to block the phase."""
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)
    service.forward(academic_year.id)

    state = service.forward(academic_year.id)

    assert state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value


@pytest.mark.django_db
def test_entering_teacher_review_enqueues_one_idempotent_auto_admission_task(academic_year):
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)  # INIT -> FIRST_ROUND_OPEN

    state = service.forward(academic_year.id)  # FIRST_ROUND_OPEN -> TEACHER_REVIEW

    tasks = DurableTask.objects.filter(
        task_type="first_round_auto_admission",
        payload__academic_year_id=academic_year.id,
    )
    assert state.current_state == SystemStateValue.TEACHER_REVIEW.value
    assert tasks.count() == 1
    assert tasks.get().status == "PENDING"


@pytest.mark.django_db
def test_forward_cannot_leave_auto_assign_while_durable_task_is_pending(academic_year):
    from apps.durable_tasks.services import DurableTaskService

    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    DurableTaskService.enqueue(
        "auto_assignment", {"academic_year_id": academic_year.id}, "guard-auto-assign-1",
    )

    with pytest.raises(BusinessException, match="任务仍在队列或执行中"):
        SystemStateService().forward(academic_year.id)


@pytest.mark.django_db
def test_forward_allows_round2_after_all_first_round_applications_resolved(
    academic_year, student_profile, teacher_profile
):
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)
    service.forward(academic_year.id)
    Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.REJECTED.value,
    )

    state = service.forward(academic_year.id)

    assert state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
    assert StateHistory.objects.filter(academic_year=academic_year).count() == 3


@pytest.mark.django_db
def test_auto_forward_must_not_open_round2_with_pending_first_round(
    academic_year, student_profile, teacher_profile
):
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)
    service.forward(academic_year.id)
    Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    )
    with pytest.raises(StateTransitionError):
        service.auto_forward(academic_year.id)
    assert (
        service.get_by_academic_year(academic_year.id).current_state
        == SystemStateValue.TEACHER_REVIEW.value
    )
    assert StateHistory.objects.filter(academic_year=academic_year).count() == 2


@pytest.mark.django_db
def test_scheduled_forward_defers_when_first_round_review_is_pending(
    academic_year, student_profile, teacher_profile
):
    service = SystemStateService()
    service.init_for_academic_year(academic_year.id)
    service.forward(academic_year.id)
    service.forward(academic_year.id)
    state = service.get_by_academic_year(academic_year.id)
    SystemState.objects.filter(pk=state.pk).update(
        state_changed_at=timezone.now() - timedelta(hours=2)
    )
    SystemStateSchedule.objects.create(
        academic_year=academic_year,
        teacher_review_end_at=timezone.now() - timedelta(minutes=30),
        auto_enabled=True,
    )
    Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    )

    with patch("apps.system.tasks.DistributedLock") as lock_class:
        lock = MagicMock()
        lock.acquire.return_value = True
        lock_class.return_value = lock
        from apps.system.tasks import check_and_progress_state

        progressed = check_and_progress_state()

    assert academic_year.id not in progressed
    assert (
        service.get_by_academic_year(academic_year.id).current_state
        == SystemStateValue.TEACHER_REVIEW.value
    )
    assert StateHistory.objects.filter(academic_year=academic_year).count() == 2
    lock.release.assert_called_once()


@pytest.mark.django_db(transaction=True)
@_requires_mysql
def test_round1_submission_serializes_with_phase_transition(
    academic_year, student_profile, teacher_profile
):
    """An in-flight round-1 submission cannot be hidden from the review gate."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    created = threading.Event()
    release_submission = threading.Event()
    transition_started = threading.Event()
    transition_lock_attempt = threading.Event()
    transition_finished = threading.Event()
    thread_errors = []
    transition_result = []

    def submit_in_uncommitted_transaction():
        connections.close_all()
        try:
            with transaction.atomic():
                ApplicationService().create(
                    {
                        "academic_year": academic_year.id,
                        "student": student_profile,
                        "teacher": teacher_profile,
                        "round": ApplicationRound.FIRST_ROUND.value,
                    }
                )
                created.set()
                if not release_submission.wait(timeout=15):
                    raise TimeoutError("submission test did not receive release")
        except Exception as exc:  # surface every thread error in the main test
            thread_errors.append(exc)
        finally:
            connections.close_all()

    def advance_phase():
        connections.close_all()
        try:
            transition_started.set()
            original_locking_read = (
                SystemStateRepository.get_by_academic_year_for_update
            )

            def mark_lock_attempt(repository, year_id):
                transition_lock_attempt.set()
                return original_locking_read(repository, year_id)

            with patch.object(
                SystemStateRepository,
                "get_by_academic_year_for_update",
                mark_lock_attempt,
            ):
                service = SystemStateService()
                service.forward(academic_year.id)
                try:
                    service.forward(academic_year.id)
                except StateTransitionError:
                    transition_result.append("blocked")
                else:
                    transition_result.append("advanced")
                transition_finished.set()
        except Exception as exc:  # surface every thread error in the main test
            thread_errors.append(exc)
            transition_finished.set()
        finally:
            connections.close_all()

    submitter = threading.Thread(target=submit_in_uncommitted_transaction)
    transition = threading.Thread(target=advance_phase)
    submitter.start()
    try:
        assert created.wait(timeout=10), "application was not created in test transaction"
        transition.start()
        assert transition_started.wait(timeout=5)
        assert transition_lock_attempt.wait(timeout=5), (
            "phase transition did not try to lock the shared state row"
        )
        assert not transition_finished.wait(timeout=1), (
            "phase transition must wait for the serialized application write"
        )
    finally:
        release_submission.set()
        submitter.join(timeout=20)
        if transition.ident is not None:
            transition.join(timeout=20)

    assert not submitter.is_alive()
    assert not transition.is_alive()
    assert not thread_errors, f"unexpected thread errors: {thread_errors!r}"
    assert transition_result == ["blocked"]
    assert SystemState.objects.get(academic_year=academic_year).current_state == (
        SystemStateValue.TEACHER_REVIEW.value
    )
    assert Application.objects.filter(
        academic_year=academic_year,
        student=student_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    ).exists()


@pytest.mark.django_db(transaction=True)
@_requires_mysql
def test_round2_cancellation_serializes_with_phase_transition(
    academic_year, student_profile, teacher_profile
):
    """A cancellation already in progress completes before round two closes."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.SECOND_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(
        academic_year=academic_year, teacher=teacher_profile, max_quota=1
    )
    application = Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.SECOND_ROUND.value,
        status=ApplicationStatus.APPROVED.value,
    )
    Admission.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND2.value,
        application=application,
    )

    cancelled = threading.Event()
    release_cancellation = threading.Event()
    transition_started = threading.Event()
    transition_lock_attempt = threading.Event()
    transition_finished = threading.Event()
    thread_errors = []

    def cancel_in_uncommitted_transaction():
        connections.close_all()
        try:
            with transaction.atomic():
                ApplicationService().cancel_second_round(
                    application.id, student_profile.user,
                    expected_version=application.version,
                )
                cancelled.set()
                if not release_cancellation.wait(timeout=15):
                    raise TimeoutError("cancellation test did not receive release")
        except Exception as exc:
            thread_errors.append(exc)
        finally:
            connections.close_all()

    def advance_phase():
        connections.close_all()
        try:
            transition_started.set()
            original_locking_read = (
                SystemStateRepository.get_by_academic_year_for_update
            )

            def mark_lock_attempt(repository, year_id):
                transition_lock_attempt.set()
                return original_locking_read(repository, year_id)

            with patch.object(
                SystemStateRepository,
                "get_by_academic_year_for_update",
                mark_lock_attempt,
            ):
                SystemStateService().forward(academic_year.id)
                transition_finished.set()
        except Exception as exc:
            thread_errors.append(exc)
            transition_finished.set()
        finally:
            connections.close_all()

    canceller = threading.Thread(target=cancel_in_uncommitted_transaction)
    transition = threading.Thread(target=advance_phase)
    canceller.start()
    try:
        assert cancelled.wait(timeout=10), "cancellation did not reach commit boundary"
        transition.start()
        assert transition_started.wait(timeout=5)
        assert transition_lock_attempt.wait(timeout=5), (
            "phase transition did not try to lock the shared state row"
        )
        assert not transition_finished.wait(timeout=1), (
            "phase transition must wait for the in-flight cancellation"
        )
    finally:
        release_cancellation.set()
        canceller.join(timeout=20)
        if transition.ident is not None:
            transition.join(timeout=20)

    assert not canceller.is_alive()
    assert not transition.is_alive()
    assert not thread_errors, f"unexpected thread errors: {thread_errors!r}"
    assert transition_finished.is_set()
    assert SystemState.objects.get(academic_year=academic_year).current_state == (
        SystemStateValue.AUTO_ASSIGN.value
    )
    assert not Application.objects.filter(pk=application.pk).exists()
    assert not Admission.objects.filter(application_id=application.pk).exists()


@pytest.mark.django_db(transaction=True)
@_requires_mysql
def test_manual_assignment_waits_for_phase_rollback_and_rechecks_state(
    academic_year, student_profile, teacher_profile
):
    """Manual allocation cannot use a stale AUTO_ASSIGN state during rollback."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(
        academic_year=academic_year, teacher=teacher_profile, max_quota=1
    )
    admin = User.objects.create_user(
        username="state_lock_admin", password="ValidPass123", role=UserRole.ADMIN.value
    )

    rollback_locked = threading.Event()
    release_rollback = threading.Event()
    manual_started = threading.Event()
    rollback_errors = []
    manual_results = []

    def rollback_phase():
        connections.close_all()
        try:
            original = SystemStateRepository.get_by_academic_year_for_update

            def hold_locked_state(repository, year_id):
                state = original(repository, year_id)
                if threading.current_thread().name == "rollback-phase":
                    rollback_locked.set()
                    if not release_rollback.wait(timeout=15):
                        raise TimeoutError("rollback test did not receive release")
                return state

            with patch.object(
                SystemStateRepository, "get_by_academic_year_for_update", hold_locked_state
            ):
                SystemStateService().rollback(
                    academic_year.id, "E2E rollback lock-order verification"
                )
        except Exception as exc:
            rollback_errors.append(exc)
        finally:
            connections.close_all()

    def attempt_manual_assignment():
        connections.close_all()
        try:
            manual_started.set()
            try:
                AdmissionService().manual_assign(
                    academic_year.id,
                    student_profile.user_id,
                    teacher_profile.user_id,
                    admin,
                )
            except StateTransitionError:
                manual_results.append("rejected-after-rollback")
            else:
                manual_results.append("assigned")
        except Exception as exc:
            rollback_errors.append(exc)
        finally:
            connections.close_all()

    rollback = threading.Thread(target=rollback_phase, name="rollback-phase")
    manual = threading.Thread(target=attempt_manual_assignment, name="manual-assignment")
    rollback.start()
    try:
        assert rollback_locked.wait(timeout=10), "rollback did not hold state lock"
        manual.start()
        assert manual_started.wait(timeout=5)
        manual.join(timeout=1)
        assert manual.is_alive(), "manual assignment must wait for rollback transaction"
    finally:
        release_rollback.set()
        rollback.join(timeout=20)
        if manual.ident is not None:
            manual.join(timeout=20)

    assert not rollback.is_alive()
    assert not manual.is_alive()
    assert not rollback_errors, f"unexpected thread errors: {rollback_errors!r}"
    assert manual_results == ["rejected-after-rollback"]
    assert SystemState.objects.get(academic_year=academic_year).current_state == (
        SystemStateValue.SECOND_ROUND_OPEN.value
    )
    assert not Admission.objects.filter(
        academic_year=academic_year, student=student_profile
    ).exists()


@pytest.mark.django_db(transaction=True)
@_requires_mysql
def test_round1_revoke_waits_for_phase_transition_and_rechecks_state(
    academic_year, student_profile, teacher_profile
):
    """A round-1 revoke that loses the state lock cannot delete a final admission."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.TEACHER_REVIEW.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(
        academic_year=academic_year, teacher=teacher_profile, max_quota=1
    )
    application = Application.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.APPROVED.value,
    )
    admission = Admission.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND1.value,
        application=application,
    )

    transition_locked = threading.Event()
    release_transition = threading.Event()
    revoke_started = threading.Event()
    transition_errors = []
    revoke_results = []

    def advance_phase():
        connections.close_all()
        try:
            original = SystemStateRepository.get_by_academic_year_for_update

            def hold_locked_state(repository, year_id):
                state = original(repository, year_id)
                if threading.current_thread().name == "advance-phase":
                    transition_locked.set()
                    if not release_transition.wait(timeout=15):
                        raise TimeoutError("transition test did not receive release")
                return state

            with patch.object(
                SystemStateRepository, "get_by_academic_year_for_update", hold_locked_state
            ):
                SystemStateService().forward(academic_year.id)
        except Exception as exc:
            transition_errors.append(exc)
        finally:
            connections.close_all()

    def revoke_admission():
        connections.close_all()
        try:
            revoke_started.set()
            try:
                ApplicationService().revoke_approval(
                    application.id, teacher_profile.user
                )
            except StateTransitionError:
                revoke_results.append("rejected-after-transition")
            else:
                revoke_results.append("revoked")
        except Exception as exc:
            transition_errors.append(exc)
        finally:
            connections.close_all()

    transition = threading.Thread(target=advance_phase, name="advance-phase")
    revoker = threading.Thread(target=revoke_admission, name="revoke-admission")
    transition.start()
    try:
        assert transition_locked.wait(timeout=10), "phase transition did not hold state lock"
        revoker.start()
        assert revoke_started.wait(timeout=5)
        revoker.join(timeout=1)
        revoke_waited_for_transition = revoker.is_alive()
    finally:
        release_transition.set()
        transition.join(timeout=20)
        if revoker.ident is not None:
            revoker.join(timeout=20)

    assert not transition.is_alive()
    assert not revoker.is_alive()
    assert not transition_errors, f"unexpected thread errors: {transition_errors!r}"
    assert revoke_waited_for_transition, "revoke must wait for phase transition"
    assert revoke_results == ["rejected-after-transition"]
    assert SystemState.objects.get(academic_year=academic_year).current_state == (
        SystemStateValue.SECOND_ROUND_OPEN.value
    )
    application.refresh_from_db()
    assert application.status == ApplicationStatus.APPROVED.value
    assert Admission.objects.filter(pk=admission.pk).exists()
