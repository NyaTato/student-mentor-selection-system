from django.db import transaction
from django.utils import timezone

from apps.applications.models import Application, ApplicationReviewHistory
from apps.assignments.services import AdmissionService
from apps.common.enums import AdmissionSource, ApplicationRound, ApplicationStatus, SystemStateValue
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import BusinessException
from apps.system.models import SystemState
from apps.teams.models import TeamApplication, TeamApplicationMember, TeamOperationLog
from apps.teachers.models import TeacherQuota


def _approve_personal(application_id):
    with transaction.atomic():
        hint = Application.objects.filter(pk=application_id).values("student_id", "academic_year_id").first()
        if not hint:
            return False
        AdmissionService().lock_student(hint["student_id"])
        state = SystemState.objects.select_for_update().get(academic_year_id=hint["academic_year_id"])
        app = Application.objects.select_for_update().get(pk=application_id)
        if app.auto_approved or app.status != ApplicationStatus.PENDING.value:
            return False
        # A team member's individual Application row is only a projection of
        # the team decision. Never let this personal path repair or split a
        # team outcome, including legacy rows whose aggregate is already
        # APPROVED/REJECTED while the projection is still PENDING.
        from apps.teams.models import TeamMembership

        if TeamMembership.objects.filter(
            academic_year_id=app.academic_year_id,
            student_id=app.student_id,
        ).exists():
            raise BusinessException("有效队伍成员不能通过个人自动录取", code=ErrorCode.CONFLICT)
        if state.current_state != SystemStateValue.TEACHER_REVIEW.value:
            raise BusinessException("系统阶段已变化，停止自动录取")
        AdmissionService().allocate(
            academic_year_id=app.academic_year_id, student_id=app.student_id,
            teacher_id=app.teacher_id, source=AdmissionSource.ADMIT_ROUND1.value,
            application=app,
        )
        app.status = ApplicationStatus.APPROVED.value
        app.auto_approved = True
        app.version += 1
        app.save(update_fields=("status", "auto_approved", "version", "updated_at"))
        ApplicationReviewHistory.objects.create(
            application=app, from_status=ApplicationStatus.PENDING.value,
            to_status=ApplicationStatus.APPROVED.value, operator_user_id=0,
        )
        return True


def _approve_team(team_app_id):
    with transaction.atomic():
        hint = TeamApplication.objects.filter(pk=team_app_id).values(
            "team_id", "academic_year_id", "teacher_id", "snapshot_version",
        ).first()
        if not hint:
            return 0
        snapshots = list(TeamApplicationMember.objects.filter(
            team_application_id=team_app_id, submission_version=hint["snapshot_version"],
        ).order_by("student_id"))
        member_ids = [row.student_id for row in snapshots]
        admission_service = AdmissionService()
        for student_id in member_ids:
            admission_service.lock_student(student_id)
        state = SystemState.objects.select_for_update().get(academic_year_id=hint["academic_year_id"])
        team_app = TeamApplication.objects.select_for_update().get(pk=team_app_id)
        if team_app.auto_approved or team_app.status != TeamApplication.Status.PENDING:
            return 0
        if state.current_state != SystemStateValue.TEACHER_REVIEW.value:
            raise BusinessException("系统阶段已变化，停止整队自动录取")
        if not snapshots or len(snapshots) > 5:
            raise BusinessException("队伍快照为空或超过人数上限，拒绝拆分处理")
        members = list(Application.objects.select_for_update().filter(
            pk__in=[row.individual_application_id for row in snapshots],
        ).order_by("student_id"))
        if len(members) != len(snapshots) or any(
            app.status != ApplicationStatus.PENDING.value or app.teacher_id != team_app.teacher_id
            for app in members
        ):
            raise BusinessException("队伍成员申请不完整或状态已变化，拒绝整队录取")
        team = team_app.team
        if len(snapshots) != team.active_member_count:
            raise BusinessException("队伍当前成员数与提交快照不一致，拒绝录取")
        for app in members:
            admission_service.allocate(
                academic_year_id=team_app.academic_year_id, student_id=app.student_id,
                teacher_id=team_app.teacher_id, source=AdmissionSource.ADMIT_ROUND1.value,
                application=app,
            )
            app.status = ApplicationStatus.APPROVED.value
            app.auto_approved = True
            app.version += 1
            app.save(update_fields=("status", "auto_approved", "version", "updated_at"))
            ApplicationReviewHistory.objects.create(
                application=app, from_status=ApplicationStatus.PENDING.value,
                to_status=ApplicationStatus.APPROVED.value, operator_user_id=0,
            )
        team_app.status = TeamApplication.Status.APPROVED
        team_app.auto_approved = True
        team_app.version += 1
        team_app.save(update_fields=("status", "auto_approved", "version", "updated_at"))
        TeamOperationLog.objects.create(
            team=team, team_application=team_app, actor_user_id=0,
            action="AUTO_APPROVED", detail={"member_count": len(members), "source": "first_round_task"},
        )
        return len(members)


def run_first_round_auto_admission_task(payload, *, heartbeat, cancelled):
    from apps.durable_tasks.services import TaskCancelled
    year_id = int(payload["academic_year_id"])
    applications = Application.objects.filter(
        academic_year_id=year_id, round=ApplicationRound.FIRST_ROUND.value,
    ).exclude(status=ApplicationStatus.CANCELLED.value)
    total_candidates = applications.count()
    teacher_ids = list(applications.values_list("teacher_id", flat=True).distinct())
    quota_map = {
        row.teacher_id: row.max_quota
        for row in TeacherQuota.objects.filter(academic_year_id=year_id, deleted_at__isnull=True)
    }
    # Reclaimed durable tasks may resume after earlier per-application
    # transactions committed. Count those committed automatic decisions so
    # the final task result reports the whole batch, not only the last attempt.
    approved = applications.filter(
        status=ApplicationStatus.APPROVED.value, auto_approved=True,
    ).count()
    manual_review = 0
    exact_boundary = []
    failures = []

    def result_summary():
        return {
            "academic_year_id": year_id,
            "total_candidate_count": total_candidates,
            "auto_approved_count": approved,
            "manual_review_count": manual_review,
            "failed_count": len(failures),
            "exact_quota": exact_boundary,
            "failures": failures,
            "completed_at": timezone.now().isoformat(),
        }

    for teacher_id in teacher_ids:
        if not heartbeat() or cancelled():
            raise TaskCancelled(result=result_summary())
        total = applications.filter(teacher_id=teacher_id).count()
        quota = quota_map.get(teacher_id, 0)
        if total == quota:
            exact_boundary.append({"teacher_id": teacher_id, "applicant_count": total, "quota": quota,
                                   "reason": "需学校确认名额相等时的规则"})
            manual_review += total
            continue
        if total > quota or quota <= 0:
            manual_review += total
            continue

        team_apps = list(TeamApplication.objects.filter(
            academic_year_id=year_id, teacher_id=teacher_id,
            round=ApplicationRound.FIRST_ROUND.value,
            status=TeamApplication.Status.PENDING, auto_approved=False,
        ).order_by("id"))
        current_team_application_ids = [app.pk for app in team_apps]
        team_member_ids = set(TeamApplicationMember.objects.filter(
            team_application_id__in=current_team_application_ids,
        ).values_list("individual_application_id", flat=True))
        for team_app in team_apps:
            if not heartbeat() or cancelled():
                raise TaskCancelled(result=result_summary())
            try:
                approved += _approve_team(team_app.pk)
            except Exception as exc:
                failures.append({"team_application_id": team_app.pk, "reason": str(exc)[:500]})
        pending_personal = applications.filter(
            teacher_id=teacher_id, status=ApplicationStatus.PENDING.value,
        ).exclude(pk__in=team_member_ids).order_by("id")
        # Materialize before entering per-application transactions. On MySQL,
        # mutating rows while a streaming cursor is being consumed can cause
        # the same still-pending rows to be yielded repeatedly after a failed
        # approval, inflating failure counts and doing unbounded duplicate work.
        pending_personal_ids = list(pending_personal.values_list("id", flat=True))
        for app_id in pending_personal_ids:
            if not heartbeat() or cancelled():
                raise TaskCancelled(result=result_summary())
            try:
                approved += int(_approve_personal(app_id))
            except Exception as exc:
                failures.append({"application_id": app_id, "reason": str(exc)[:500]})
    return result_summary()
