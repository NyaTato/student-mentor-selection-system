from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.utils import timezone

from apps.applications.models import Application, ApplicationReviewHistory
from apps.assignments.models import Admission
from apps.common.enums import (
    AdmissionSource, ApplicationRound, ApplicationStatus, SystemStateValue,
    UserRole, UserStatus,
)
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import BusinessException, NotFoundError
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teachers.models import TeacherProfile, TeacherQuota
from apps.users.models import User
from apps.assignments.services import AdmissionService
from .models import (
    StudentTeam, TeamApplication, TeamApplicationMember, TeamInvitation,
    TeamMembership, TeamOperationLog,
)

INVITATION_TTL_HOURS = 72
# Word-4 calls the second major “动漫技术”; the system's canonical catalogue
# name, used by roster and API records, is “动漫制作技术”.
FIVE_MEMBER_MAJORS = frozenset({"数字媒体技术", "动漫技术", "动漫制作技术"})


class TeamService:
    """Transactional team workflow. MySQL rows/constraints are authoritative."""

    admission_service = AdmissionService()

    @staticmethod
    def _conflict(message):
        raise BusinessException(message, code=ErrorCode.CONFLICT)

    @staticmethod
    def _version(actual, expected, label):
        if actual != expected:
            raise BusinessException(f"{label}已更新，请刷新后重试", code=ErrorCode.VERSION_CONFLICT)

    @staticmethod
    def _lock_students(ids):
        ordered = sorted(set(int(value) for value in ids))
        rows = list(StudentProfile.objects.select_for_update().filter(pk__in=ordered).order_by("pk"))
        if len(rows) != len(ordered):
            raise NotFoundError("学生档案不存在")
        return {row.pk: row for row in rows}

    @staticmethod
    def _lock_state(year_id):
        state = SystemState.objects.select_for_update().filter(academic_year_id=year_id).first()
        if state is None:
            raise NotFoundError("该学年尚未初始化系统阶段")
        return state

    @staticmethod
    def _log(team, actor, action, target=None, application=None, detail=None):
        return TeamOperationLog.objects.create(
            team=team, team_application=application, actor_user_id=actor.pk,
            action=action, target_student_id=target, detail=detail or {},
        )

    @staticmethod
    def _student_for_user(user_id):
        profile = StudentProfile.objects.select_related("user").filter(pk=user_id, deleted_at__isnull=True).first()
        if not profile or profile.user.role != UserRole.STUDENT.value:
            raise NotFoundError("学生档案不存在")
        if profile.user.status != UserStatus.ACTIVE.value or not profile.user.is_active:
            raise BusinessException("学生账号已停用", code=ErrorCode.PERMISSION_DENIED)
        return profile

    @staticmethod
    def _has_membership_for_update(academic_year_id, student_id):
        # Locking reads are required here: under MySQL REPEATABLE READ a prior
        # consistent read may have established a snapshot before this request
        # waited for the student's serialization lock.
        return TeamMembership.objects.select_for_update().filter(
            academic_year_id=academic_year_id, student_id=student_id,
        ).values_list("pk", flat=True).first() is not None

    @staticmethod
    def _active_personal_application_for_update(academic_year_id, student_id, round_value):
        return Application.objects.select_for_update().filter(
            academic_year_id=academic_year_id, student_id=student_id,
            round=round_value,
            status__in=(ApplicationStatus.PENDING, ApplicationStatus.APPROVED),
        ).values_list("pk", flat=True).first() is not None

    @staticmethod
    def _latest_first_round_status(academic_year_id, student_id):
        """Resolve the current first-round outcome without letting history win.

        A real first-round admission takes precedence over old rejected rows.
        Otherwise an active application (pending/approved) takes precedence
        over terminal history. PK order is the insertion order for terminal
        attempts; created_at may be imported or backfilled and is not a safe
        lifecycle sequence.
        """
        if Admission.objects.filter(
            academic_year_id=academic_year_id,
            student_id=student_id,
            source=AdmissionSource.ADMIT_ROUND1.value,
        ).exists():
            return ApplicationStatus.APPROVED.value
        applications = Application.objects.filter(
            academic_year_id=academic_year_id,
            student_id=student_id,
            round=ApplicationRound.FIRST_ROUND.value,
        )
        active_statuses = list(applications.filter(
            status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
        ).order_by("-pk").values_list("status", flat=True)[:2])
        if active_statuses:
            # Fail closed if legacy/corrupt data has more than one active row.
            if ApplicationStatus.PENDING.value in active_statuses:
                return ApplicationStatus.PENDING.value
            return ApplicationStatus.APPROVED.value
        return applications.order_by("-pk").values_list("status", flat=True).first()

    @staticmethod
    def _eligible_for_second_round(status):
        # Round two is an independent opportunity: students with no first-round
        # choice, a pending first-round choice, or a terminal non-admission may
        # proceed. A real admission and an unmatched approval remain blocked.
        return status in (
            None,
            ApplicationStatus.PENDING.value,
            ApplicationStatus.REJECTED.value,
            ApplicationStatus.CANCELLED.value,
        )

    @classmethod
    def _first_round_outcomes(cls, academic_year_id, students):
        student_ids = [student.pk for student in students]
        if not student_ids:
            return {}

        admissions = {}
        for row in Admission.objects.filter(
            academic_year_id=academic_year_id,
            student_id__in=student_ids,
            source=AdmissionSource.ADMIT_ROUND1.value,
        ).select_related("teacher").order_by("student_id", "id"):
            admissions.setdefault(row.student_id, []).append(row.teacher.name)

        active = {}
        for student_id, status in Application.objects.filter(
            academic_year_id=academic_year_id,
            student_id__in=student_ids,
            round=ApplicationRound.FIRST_ROUND.value,
            status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
        ).order_by("student_id", "-pk").values_list("student_id", "status"):
            active.setdefault(student_id, status)

        terminal = {}
        for student_id, status in Application.objects.filter(
            academic_year_id=academic_year_id,
            student_id__in=student_ids,
            round=ApplicationRound.FIRST_ROUND.value,
        ).exclude(
            status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
        ).order_by("student_id", "-pk").values_list("student_id", "status"):
            terminal.setdefault(student_id, status)

        outcomes = {}
        for student_id in student_ids:
            names = admissions.get(student_id, [])
            active_status = active.get(student_id)
            final_status = active_status if active_status is not None else terminal.get(student_id)
            if names:
                display_status = "ADMITTED"
            elif active_status == ApplicationStatus.PENDING.value:
                display_status = "PENDING"
            elif active_status == ApplicationStatus.APPROVED.value:
                display_status = "UNVERIFIED"
            else:
                display_status = "UNSELECTED"
            outcomes[student_id] = {
                "status": display_status,
                "teacher_names": names,
                "eligible": not names and cls._eligible_for_second_round(final_status),
            }
        return outcomes

    @staticmethod
    def _create_membership(**kwargs):
        try:
            # Keep the unique DB constraints as the final protection for any
            # writer that does not follow this service's student-row lock.
            with transaction.atomic():
                return TeamMembership.objects.create(**kwargs)
        except IntegrityError as exc:
            raise BusinessException("该学生已加入其他队伍", code=ErrorCode.CONFLICT) from exc

    @staticmethod
    def _team_member_ids(team_id):
        return list(TeamMembership.objects.filter(team_id=team_id).order_by("student_id").values_list("student_id", flat=True))

    @staticmethod
    def max_members_for_majors(majors):
        names = [str(major or "").strip() for major in majors]
        # Mixed-major teams use the strictest applicable limit so an invitation
        # from an extended-cap major cannot raise an ordinary team's limit.
        return 5 if names and all(name in FIVE_MEMBER_MAJORS for name in names) else 3

    @classmethod
    def max_members_for_team(cls, team, additional_major=None):
        majors = list(TeamMembership.objects.filter(team=team).values_list("student__major", flat=True))
        if additional_major is not None:
            majors.append(additional_major)
        return cls.max_members_for_majors(majors)

    @staticmethod
    def _assert_member_mutable(team, round_value, state):
        active = team.applications.filter(status__in=(TeamApplication.Status.PENDING, TeamApplication.Status.APPROVED)).exists()
        if active:
            raise BusinessException("队伍志愿已提交或已录取，请按当前阶段规则先处理整队志愿", code=ErrorCode.STATE_NOT_ALLOWED)
        if round_value == ApplicationRound.FIRST_ROUND.value:
            allowed = state.current_state == SystemStateValue.FIRST_ROUND_OPEN.value
        else:
            allowed = state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
        if not allowed:
            raise BusinessException("当前阶段不允许调整队伍成员", code=ErrorCode.STATE_NOT_ALLOWED)

    @transaction.atomic
    def create_team(self, user, academic_year_id):
        profile = self._student_for_user(user.pk)
        self._lock_students([profile.pk])
        state = self._lock_state(academic_year_id)
        if state.current_state not in (SystemStateValue.FIRST_ROUND_OPEN.value, SystemStateValue.SECOND_ROUND_OPEN.value):
            raise BusinessException("当前阶段不允许创建队伍", code=ErrorCode.STATE_NOT_ALLOWED)
        if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value:
            first_status = self._latest_first_round_status(academic_year_id, profile.pk)
            if not self._eligible_for_second_round(first_status):
                self._conflict("第二轮组队仅限第一轮未录取且已结束审核的学生")
        if self._has_membership_for_update(academic_year_id, profile.pk):
            self._conflict("你已加入该学年的有效队伍")
        current_round = (
            ApplicationRound.SECOND_ROUND.value
            if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
            else ApplicationRound.FIRST_ROUND.value
        )
        if self._active_personal_application_for_update(academic_year_id, profile.pk, current_round):
            self._conflict("已有有效个人志愿，不能同时创建队伍")
        team = StudentTeam.objects.create(
            academic_year_id=academic_year_id,
            team_no=f"T{academic_year_id}-{uuid4().hex[:8].upper()}",
            leader=profile, active_member_count=1,
        )
        self._create_membership(
            academic_year_id=academic_year_id, team=team, student=profile,
            role=TeamMembership.Role.LEADER,
        )
        self._log(team, user, "TEAM_CREATED", target=profile.pk)
        return team

    def get_my_team(self, user, academic_year_id):
        profile = self._student_for_user(user.pk)
        membership = TeamMembership.objects.select_related("team", "team__leader").filter(
            academic_year_id=academic_year_id, student=profile,
            team__status=StudentTeam.Status.ACTIVE,
        ).first()
        if not membership:
            return None
        return self.team_detail(membership.team, viewer_user_id=user.pk)

    def student_history(self, user, academic_year_id):
        profile = self._student_for_user(user.pk)
        application_ids = TeamApplicationMember.objects.filter(
            student_id=profile.pk,
            team_application__academic_year_id=academic_year_id,
        ).values_list("team_application_id", flat=True).distinct()
        return TeamApplication.objects.filter(pk__in=application_ids).select_related(
            "team", "team__leader", "teacher",
        ).prefetch_related(Prefetch(
            "member_snapshots",
            queryset=TeamApplicationMember.objects.select_related("individual_application"),
        )).order_by("-submitted_at", "-pk")

    def team_detail(self, team, viewer_user_id=None):
        # Reuse rows preloaded by admin/teacher list endpoints to avoid per-team queries.
        if "academic_year" not in team._state.fields_cache:
            team = StudentTeam.objects.select_related("academic_year", "leader").get(pk=team.pk)
        prefetched = getattr(team, "_prefetched_objects_cache", {})
        members = list(team.memberships.all()) if "memberships" in prefetched else list(
            TeamMembership.objects.filter(team=team).select_related("student", "student__user").order_by("created_at", "id")
        )
        applications = list(team.applications.all()) if "applications" in prefetched else list(
            team.applications.select_related("teacher").prefetch_related(Prefetch(
                "member_snapshots",
                queryset=TeamApplicationMember.objects.select_related("individual_application"),
            )).order_by("round")
        )
        member_ids = [membership.student_id for membership in members]
        round_statuses = {
            (student_id, round_value): status
            for student_id, round_value, status in Application.objects.filter(
            academic_year_id=team.academic_year_id,
            student_id__in=member_ids,
            round__in=(ApplicationRound.FIRST_ROUND.value, ApplicationRound.SECOND_ROUND.value),
            ).order_by("created_at", "pk").values_list("student_id", "round", "status")
        }
        return {
            "id": team.pk, "team_no": team.team_no, "academic_year": team.academic_year_id,
            "academic_year_name": team.academic_year.name, "leader_id": team.leader_id,
            "status": team.status, "status_display": team.get_status_display(),
            "active_member_count": team.active_member_count,
            "max_members": self.max_members_for_majors([member.student.major for member in members]),
            "version": team.version,
            "is_leader": viewer_user_id == team.leader_id,
            "members": [{
                "student_id": m.student_id, "name": m.student.name,
                "student_number": m.student.student_number,
                "class_name": m.student.class_name, "major": m.student.major, "role": m.role,
                "first_round_application_status": round_statuses.get((m.student_id, ApplicationRound.FIRST_ROUND.value)),
                "second_round_application_status": round_statuses.get((m.student_id, ApplicationRound.SECOND_ROUND.value)),
                "role_display": m.get_role_display(), "joined_at": m.created_at,
            } for m in members],
            "applications": [{
                "id": a.pk, "round": a.round, "round_display": a.get_round_display(),
                "teacher_id": a.teacher_id, "teacher_name": a.teacher.name,
                "status": a.status, "status_display": a.get_status_display(),
                "integrity_warning": a.has_integrity_warning(),
                "version": a.version, "submitted_at": a.submitted_at,
                "member_count": sum(1 for row in a.member_snapshots.all() if row.submission_version == a.snapshot_version),
            } for a in applications],
        }

    @transaction.atomic
    def invite(self, user, team_id, invitee_id, expected_version):
        team_hint = StudentTeam.objects.filter(pk=team_id).values("academic_year_id", "leader_id").first()
        if not team_hint:
            raise NotFoundError("队伍不存在")
        ids = [team_hint["leader_id"], invitee_id]
        self._lock_students(ids)
        state = self._lock_state(team_hint["academic_year_id"])
        team = StudentTeam.objects.select_for_update().filter(pk=team_id).first()
        if not team or team.status != StudentTeam.Status.ACTIVE:
            raise NotFoundError("有效队伍不存在")
        if team.leader_id != user.pk:
            raise BusinessException("仅队长可以邀请成员", code=ErrorCode.PERMISSION_DENIED)
        self._version(team.version, expected_version, "队伍")
        self._assert_member_mutable(team, 2 if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value else 1, state)
        inviter = StudentProfile.objects.select_related("user").get(pk=user.pk)
        invitee = StudentProfile.objects.select_related("user").filter(pk=invitee_id, deleted_at__isnull=True).first()
        if not invitee or invitee.user.role != UserRole.STUDENT.value or invitee.user.status != UserStatus.ACTIVE.value or not invitee.user.is_active:
            raise BusinessException("受邀学生不存在或未启用", code=ErrorCode.STUDENT_NOT_FOUND)
        if invitee_id == inviter.pk:
            self._conflict("不能邀请自己")
        if not inviter.class_name or inviter.class_name != invitee.class_name:
            raise BusinessException("只能邀请本班符合条件的学生", code=ErrorCode.PERMISSION_DENIED)
        if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value:
            first_status = self._latest_first_round_status(team.academic_year_id, invitee_id)
            if not self._eligible_for_second_round(first_status):
                self._conflict("被邀请学生不符合第二轮资格")
        if self._has_membership_for_update(team.academic_year_id, invitee_id):
            self._conflict("该学生已加入其他队伍")
        current_round = (
            ApplicationRound.SECOND_ROUND.value
            if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
            else ApplicationRound.FIRST_ROUND.value
        )
        if self._active_personal_application_for_update(team.academic_year_id, invitee_id, current_round):
            self._conflict("该学生已有有效个人志愿，暂不能邀请")
        max_members = self.max_members_for_team(team, invitee.major)
        if team.active_member_count >= max_members:
            self._conflict(f"当前专业组合的队伍人数上限为 {max_members} 人")
        now = timezone.now()
        TeamInvitation.objects.filter(team=team, invitee_id=invitee_id, status=TeamInvitation.Status.PENDING, expires_at__lte=now).update(
            status=TeamInvitation.Status.EXPIRED, open_slot=None, responded_at=now, version=models_f("version") + 1,
        )
        if TeamInvitation.objects.filter(team=team, invitee_id=invitee_id, status=TeamInvitation.Status.PENDING).exists():
            self._conflict("已向该学生发送有效邀请")
        invitation = TeamInvitation.objects.create(
            team=team, inviter=inviter, invitee=invitee,
            expires_at=now + timedelta(hours=INVITATION_TTL_HOURS),
        )
        # TimeStampedModel sets created_at in the database save path. Anchor the
        # deadline to that persisted aware timestamp so the lifetime is exactly 72h.
        invitation.expires_at = invitation.created_at + timedelta(hours=INVITATION_TTL_HOURS)
        invitation.save(update_fields=("expires_at",))
        team.version += 1
        team.save(update_fields=("version", "updated_at"))
        self._log(team, user, "INVITATION_SENT", target=invitee_id)
        return invitation

    @transaction.atomic
    def respond_invitation(self, user, invitation_id, expected_version, expected_team_version, accept):
        hint = TeamInvitation.objects.filter(pk=invitation_id).values("team_id", "team__academic_year_id", "invitee_id").first()
        if not hint:
            raise NotFoundError("邀请不存在")
        member_ids = [hint["invitee_id"]]
        self._lock_students(member_ids)
        state = self._lock_state(hint["team__academic_year_id"])
        team = StudentTeam.objects.select_for_update().filter(pk=hint["team_id"]).first()
        invitation = TeamInvitation.objects.select_for_update().select_related("invitee", "inviter").filter(pk=invitation_id).first()
        if not team or not invitation:
            raise NotFoundError("邀请或队伍不存在")
        if invitation.invitee_id != user.pk:
            raise BusinessException("只能处理发给自己的邀请", code=ErrorCode.PERMISSION_DENIED)
        self._version(invitation.version, expected_version, "邀请")
        if invitation.status != TeamInvitation.Status.PENDING:
            self._conflict("该邀请已处理")
        now = timezone.now()
        if invitation.expires_at <= now:
            invitation.status = TeamInvitation.Status.EXPIRED
            invitation.open_slot = None
            invitation.responded_at = now
            invitation.version += 1
            invitation.save(update_fields=("status", "open_slot", "responded_at", "version", "updated_at"))
            return invitation
        if team.status != StudentTeam.Status.ACTIVE:
            self._conflict("队伍已解散")
        invitee = StudentProfile.objects.select_related("user").get(pk=user.pk)
        inviter = invitation.inviter
        if not inviter.class_name or inviter.class_name != invitee.class_name:
            raise BusinessException("邀请仅对同班学生有效", code=ErrorCode.PERMISSION_DENIED)
        if accept:
            if state.current_state not in (SystemStateValue.FIRST_ROUND_OPEN.value, SystemStateValue.SECOND_ROUND_OPEN.value):
                self._conflict("当前阶段不允许接受队伍邀请")
            round_value = 2 if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value else 1
            self._assert_member_mutable(team, round_value, state)
            self._version(team.version, expected_team_version, "队伍")
            if self._has_membership_for_update(team.academic_year_id, user.pk):
                self._conflict("你已加入其他队伍")
            current_round = (
                ApplicationRound.SECOND_ROUND.value
                if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
                else ApplicationRound.FIRST_ROUND.value
            )
            if self._active_personal_application_for_update(team.academic_year_id, user.pk, current_round):
                self._conflict("已有有效个人志愿，不能同时加入队伍")
            if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value:
                first_status = self._latest_first_round_status(team.academic_year_id, user.pk)
                if not self._eligible_for_second_round(first_status):
                    self._conflict("你不符合第二轮组队资格")
            max_members = self.max_members_for_team(team, invitee.major)
            if team.active_member_count >= max_members:
                self._conflict(f"当前专业组合的队伍人数上限为 {max_members} 人")
            self._create_membership(
                academic_year_id=team.academic_year_id, team=team,
                student=invitee, role=TeamMembership.Role.MEMBER,
            )
            team.active_member_count += 1
            action = "INVITATION_ACCEPTED"
        else:
            action = "INVITATION_REJECTED"
        invitation.status = TeamInvitation.Status.ACCEPTED if accept else TeamInvitation.Status.REJECTED
        invitation.open_slot = None
        invitation.responded_at = now
        invitation.version += 1
        invitation.save(update_fields=("status", "open_slot", "responded_at", "version", "updated_at"))
        team.version += 1
        team.save(update_fields=("active_member_count", "version", "updated_at"))
        self._log(team, user, action, target=user.pk)
        return invitation

    @transaction.atomic
    def change_membership(self, user, team_id, expected_version, target_student_id=None, dissolve=False):
        hint = StudentTeam.objects.filter(pk=team_id).values("academic_year_id", "leader_id").first()
        if not hint:
            raise NotFoundError("队伍不存在")
        ids = [hint["leader_id"], user.pk]
        if target_student_id:
            ids.append(target_student_id)
        self._lock_students(ids)
        state = self._lock_state(hint["academic_year_id"])
        team = StudentTeam.objects.select_for_update().filter(pk=team_id).first()
        if not team:
            raise NotFoundError("队伍不存在")
        self._version(team.version, expected_version, "队伍")
        round_value = 2 if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value else 1
        self._assert_member_mutable(team, round_value, state)
        membership = TeamMembership.objects.select_for_update().filter(team=team, student_id=user.pk).first()
        if not membership:
            raise BusinessException("你不是该队伍成员", code=ErrorCode.PERMISSION_DENIED)
        if dissolve or membership.role == TeamMembership.Role.LEADER:
            if team.leader_id != user.pk:
                raise BusinessException("仅队长可以解散队伍", code=ErrorCode.PERMISSION_DENIED)
            members = list(TeamMembership.objects.select_for_update().filter(team=team).order_by("student_id"))
            for row in members:
                self._log(team, user, "MEMBER_REMOVED_BY_DISSOLUTION", target=row.student_id)
            TeamMembership.objects.filter(team=team).delete()
            TeamInvitation.objects.filter(team=team, status=TeamInvitation.Status.PENDING).update(
                status=TeamInvitation.Status.REVOKED,
                open_slot=None,
                responded_at=timezone.now(),
                version=models_f("version") + 1,
            )
            team.status = StudentTeam.Status.DISSOLVED
            team.active_member_count = 0
            team.dissolved_at = timezone.now()
            self._log(team, user, "TEAM_DISSOLVED")
        elif target_student_id:
            if team.leader_id != user.pk or target_student_id == team.leader_id:
                raise BusinessException("仅队长可以移除普通成员", code=ErrorCode.PERMISSION_DENIED)
            removed = TeamMembership.objects.select_for_update().filter(team=team, student_id=target_student_id, role=TeamMembership.Role.MEMBER).first()
            if not removed:
                raise NotFoundError("普通成员不存在")
            removed.delete()
            team.active_member_count -= 1
            self._log(team, user, "MEMBER_REMOVED", target=target_student_id)
        else:
            membership.delete()
            team.active_member_count -= 1
            self._log(team, user, "MEMBER_LEFT", target=user.pk)
        team.version += 1
        team.save(update_fields=("status", "active_member_count", "dissolved_at", "version", "updated_at"))
        return team

    @transaction.atomic
    def submit_application(self, user, team_id, teacher_id, round_value, expected_version):
        hint = StudentTeam.objects.filter(pk=team_id).values("academic_year_id", "leader_id").first()
        if not hint:
            raise NotFoundError("队伍不存在")
        member_ids = self._team_member_ids(team_id)
        self._lock_students([*member_ids, hint["leader_id"]])
        state = self._lock_state(hint["academic_year_id"])
        team = StudentTeam.objects.select_for_update().filter(pk=team_id).first()
        if not team or team.status != StudentTeam.Status.ACTIVE:
            raise NotFoundError("有效队伍不存在")
        if team.leader_id != user.pk:
            raise BusinessException("仅队长可以提交队伍志愿", code=ErrorCode.PERMISSION_DENIED)
        self._version(team.version, expected_version, "队伍")
        required_state = SystemStateValue.FIRST_ROUND_OPEN if round_value == 1 else SystemStateValue.SECOND_ROUND_OPEN
        if state.current_state != required_state:
            raise BusinessException("当前阶段不允许提交该轮队伍志愿", code=ErrorCode.STATE_NOT_ALLOWED)
        members = list(StudentProfile.objects.select_related("user").filter(pk__in=member_ids).order_by("pk"))
        max_members = self.max_members_for_majors([member.major for member in members])
        if not members or len(members) > max_members or len(members) != team.active_member_count:
            self._conflict("队伍成员状态异常，请联系管理员")
        if any(m.user.role != UserRole.STUDENT.value or m.user.status != UserStatus.ACTIVE.value or not m.user.is_active for m in members):
            self._conflict("队伍包含未启用学生，暂不能提交")
        from apps.teachers.services import TeacherProfileService
        if any(not TeacherProfileService.is_eligible_for_major(teacher_id, member.major) for member in members):
            raise BusinessException("导师未负责队伍所有成员所属专业", code=ErrorCode.PERMISSION_DENIED)
        teacher = TeacherProfile.objects.select_related("user").filter(pk=teacher_id, deleted_at__isnull=True).first()
        if not teacher or teacher.user.role != UserRole.TEACHER.value or teacher.user.status != UserStatus.ACTIVE.value or not teacher.user.is_active:
            raise BusinessException("导师不存在或未启用", code=ErrorCode.PERMISSION_DENIED)
        if round_value == 2:
            for member in members:
                first_status = self._latest_first_round_status(team.academic_year_id, member.pk)
                if not self._eligible_for_second_round(first_status):
                    self._conflict("队伍所有成员均须满足第二轮资格")
        app = TeamApplication.objects.select_for_update().filter(team=team, academic_year_id=team.academic_year_id, round=round_value).first()
        if app and app.status in (
            TeamApplication.Status.PENDING,
            TeamApplication.Status.APPROVED,
        ):
            if app.status == TeamApplication.Status.PENDING and round_value == 1:
                if app.teacher_id == teacher_id:
                    self._conflict("该导师已是当前队伍志愿，请勿重复提交")
                snapshots = list(TeamApplicationMember.objects.filter(
                    team_application=app, submission_version=app.snapshot_version,
                ).order_by("student_id"))
                if [row.student_id for row in snapshots] != member_ids:
                    self._conflict("队伍成员与志愿快照不一致，不能修改")
                previous_teacher_id = app.teacher_id
                for snapshot in snapshots:
                    individual = Application.objects.select_for_update().get(
                        pk=snapshot.individual_application_id,
                    )
                    if (individual.student_id != snapshot.student_id
                            or individual.teacher_id != previous_teacher_id
                            or individual.status != ApplicationStatus.PENDING.value):
                        self._conflict("成员志愿状态已变化，未修改整队志愿")
                    individual.teacher = teacher
                    individual.version += 1
                    individual.save(update_fields=("teacher", "version", "updated_at"))
                app.teacher = teacher
                app.version += 1
                app.submitted_at = timezone.now()
                app.save(update_fields=("teacher", "version", "submitted_at", "updated_at"))
                team.version += 1
                team.save(update_fields=("version", "updated_at"))
                self._log(team, user, "TEAM_APPLICATION_CHANGED", application=app, detail={
                    "from_teacher_id": previous_teacher_id, "to_teacher_id": teacher_id,
                    "member_count": len(snapshots), "student_ids": member_ids,
                })
                return app
            self._conflict("该轮队伍志愿已提交，不能重复提交")
        previous_submission = None
        if app:
            previous_submission = {
                "previous_status": app.status,
                "previous_teacher_id": app.teacher_id,
                "previous_snapshot_version": app.snapshot_version,
            }
        next_version = (app.version + 1) if app else 1
        projection_rows = []
        for index, member in enumerate(members, start=1):
            individual = Application.objects.select_for_update().filter(
                academic_year_id=team.academic_year_id, student_id=member.pk, round=round_value,
                status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
            ).first()
            if individual:
                self._conflict(f"成员 {member.student_number} 已存在个人志愿，不能与队伍申请并存")
            individual = Application.objects.create(
                academic_year_id=team.academic_year_id, student=member,
                teacher=teacher, round=round_value,
                status=ApplicationStatus.APPROVED.value if round_value == 2 else ApplicationStatus.PENDING.value,
            )
            projection_rows.append((member, individual, index))
        if app:
            app.teacher = teacher
            app.status = TeamApplication.Status.APPROVED if round_value == 2 else TeamApplication.Status.PENDING
            app.version = next_version
            app.submitted_by = user
            app.submitted_at = timezone.now()
            app.cancelled_at = None
            app.snapshot_version = next_version
            app.save()
        else:
            app = TeamApplication.objects.create(
                team=team, academic_year_id=team.academic_year_id,
                teacher=teacher, round=round_value,
                status=TeamApplication.Status.APPROVED if round_value == 2 else TeamApplication.Status.PENDING,
                version=1, submitted_by=user, submitted_at=timezone.now(),
                snapshot_version=1,
            )
        TeamApplicationMember.objects.bulk_create([
            TeamApplicationMember(
                team_application=app, submission_version=next_version,
                student=member, individual_application=individual, position=index,
                student_name_snapshot=member.name,
                student_number_snapshot=member.student_number,
                class_name_snapshot=member.class_name,
            ) for member, individual, index in projection_rows
        ])
        TeamInvitation.objects.filter(team=team, status=TeamInvitation.Status.PENDING).update(
            status=TeamInvitation.Status.REVOKED, open_slot=None,
            responded_at=timezone.now(), version=models_f("version") + 1,
        )
        if round_value == 2:
            for member, individual, _ in projection_rows:
                self.admission_service.create_for_application(
                    academic_year_id=team.academic_year_id,
                    student_id=member.pk, teacher_id=teacher_id,
                    source=AdmissionSource.ADMIT_ROUND2.value,
                    application=individual,
                )
        team.version += 1
        team.save(update_fields=("version", "updated_at"))
        self._log(team, user, "TEAM_APPLICATION_SUBMITTED", application=app, detail={
            "round": round_value, "member_count": len(members), "version": app.version,
            "snapshot_version": app.snapshot_version, "teacher_id": teacher_id,
            "student_ids": [member.pk for member in members],
            "previous_submission": previous_submission,
        })
        return app

    @transaction.atomic
    def cancel_application(self, user, application_id, expected_version):
        hint = TeamApplication.objects.filter(pk=application_id).values("team_id", "academic_year_id", "round", "team__leader_id").first()
        if not hint:
            raise NotFoundError("队伍志愿不存在")
        snapshot_version = TeamApplication.objects.filter(pk=application_id).values_list("snapshot_version", flat=True).first()
        snapshot = TeamApplicationMember.objects.filter(team_application_id=application_id, submission_version=snapshot_version).values_list("student_id", flat=True)
        self._lock_students([*snapshot, hint["team__leader_id"]])
        state = self._lock_state(hint["academic_year_id"])
        team = StudentTeam.objects.select_for_update().get(pk=hint["team_id"])
        app = TeamApplication.objects.select_for_update().get(pk=application_id)
        if app.auto_approved:
            raise BusinessException("该队伍为系统自动录取，不能由导师更改", code=ErrorCode.PERMISSION_DENIED)
        if team.leader_id != user.pk:
            raise BusinessException("仅队长可以取消整队志愿", code=ErrorCode.PERMISSION_DENIED)
        self._version(app.version, expected_version, "队伍志愿")
        required = SystemStateValue.FIRST_ROUND_OPEN if app.round == 1 else SystemStateValue.SECOND_ROUND_OPEN
        if state.current_state != required:
            raise BusinessException("系统已进入下一阶段，不能取消该轮志愿", code=ErrorCode.STATE_NOT_ALLOWED)
        if app.status not in (TeamApplication.Status.PENDING, TeamApplication.Status.APPROVED):
            self._conflict("该队伍志愿当前不可取消")
        if app.round == ApplicationRound.FIRST_ROUND.value and app.status == TeamApplication.Status.APPROVED:
            self._conflict("第一轮已录取志愿不能通过取消操作撤销")
        members = list(TeamApplicationMember.objects.filter(team_application=app, submission_version=app.snapshot_version).select_related("individual_application").order_by("student_id"))
        for snapshot_row in members:
            individual = Application.objects.select_for_update().get(pk=snapshot_row.individual_application_id)
            if (
                individual.student_id != snapshot_row.student_id
                or individual.teacher_id != app.teacher_id
                or individual.academic_year_id != app.academic_year_id
                or individual.status != app.expected_individual_status
            ):
                self._conflict("队伍申请成员快照与个人申请不一致")
            if app.round == 2:
                TeacherQuota.objects.select_for_update().filter(academic_year_id=app.academic_year_id, teacher_id=app.teacher_id, deleted_at__isnull=True).first()
                self.admission_service.delete_for_application(individual)
            individual.status = ApplicationStatus.CANCELLED.value
            individual.version += 1
            individual.save(update_fields=("status", "version", "updated_at"))
        app.status = TeamApplication.Status.CANCELLED
        app.cancelled_at = timezone.now()
        app.version += 1
        app.save(update_fields=("status", "cancelled_at", "version", "updated_at"))
        team.version += 1
        team.save(update_fields=("version", "updated_at"))
        self._log(team, user, "TEAM_APPLICATION_CANCELLED", application=app, detail={
            "round": app.round, "member_count": len(members),
            "snapshot_version": app.snapshot_version, "teacher_id": app.teacher_id,
            "student_ids": [row.student_id for row in members],
        })
        return app

    @transaction.atomic
    def review(self, user, application_id, expected_version, approve):
        hint = TeamApplication.objects.filter(pk=application_id).values("team_id", "academic_year_id", "round", "teacher_id", "team__leader_id", "snapshot_version").first()
        if not hint:
            raise NotFoundError("队伍志愿不存在")
        snapshot_rows = list(TeamApplicationMember.objects.filter(team_application_id=application_id, submission_version=hint["snapshot_version"]).order_by("student_id"))
        member_ids = [row.student_id for row in snapshot_rows]
        self._lock_students(member_ids)
        state = self._lock_state(hint["academic_year_id"])
        team = StudentTeam.objects.select_for_update().get(pk=hint["team_id"])
        app = TeamApplication.objects.select_for_update().get(pk=application_id)
        if app.auto_approved:
            raise BusinessException("该队伍为系统自动录取，不能由导师更改", code=ErrorCode.PERMISSION_DENIED)
        if user.role != UserRole.TEACHER.value or hint["teacher_id"] != user.pk:
            raise BusinessException("仅该申请对应导师可审核", code=ErrorCode.PERMISSION_DENIED)
        self._version(app.version, expected_version, "队伍志愿")
        if app.round != 1 or state.current_state != SystemStateValue.TEACHER_REVIEW.value:
            raise BusinessException("仅导师筛选阶段允许审核第一轮队伍志愿", code=ErrorCode.STATE_NOT_ALLOWED)
        reversing_approval = (
            not approve and app.status == TeamApplication.Status.APPROVED
        )
        if approve and app.status != TeamApplication.Status.PENDING:
            self._conflict("队伍志愿状态或成员快照已变化")
        if not approve and app.status not in (
            TeamApplication.Status.PENDING,
            TeamApplication.Status.APPROVED,
        ):
            self._conflict("队伍志愿状态或成员快照已变化")
        if len(member_ids) != team.active_member_count:
            self._conflict("队伍志愿状态或成员快照已变化")
        target_team_status = TeamApplication.Status.APPROVED if approve else TeamApplication.Status.REJECTED
        expected_individual_status = (
            ApplicationStatus.APPROVED.value
            if reversing_approval else ApplicationStatus.PENDING.value
        )
        rows = []
        for snap in snapshot_rows:
            individual = Application.objects.select_for_update().get(pk=snap.individual_application_id)
            if individual.student_id != snap.student_id or individual.status != expected_individual_status or individual.teacher_id != app.teacher_id:
                self._conflict("队伍成员申请状态不一致，未执行任何审核")
            rows.append(individual)
        if not rows:
            self._conflict("队伍申请成员快照为空")
        if reversing_approval:
            # Serialize seat release with all admission paths and verify every
            # snapshot has exactly its own first-round admission before writing.
            self.admission_service.lock_seat_invariant(
                app.academic_year_id, app.teacher_id,
            )
            for individual in rows:
                admission = Admission.objects.select_for_update().filter(
                    application_id=individual.pk,
                ).first()
                if (
                    admission is None
                    or admission.academic_year_id != app.academic_year_id
                    or admission.student_id != individual.student_id
                    or admission.teacher_id != app.teacher_id
                    or admission.source != AdmissionSource.ADMIT_ROUND1.value
                ):
                    self._conflict("队伍成员缺少唯一对应的第一轮录取记录，未执行任何修改")
            for individual in rows:
                deleted = self.admission_service.repository.delete_by_application(
                    individual.pk,
                    sources=(AdmissionSource.ADMIT_ROUND1.value,),
                )
                if deleted != 1:
                    self._conflict("队伍成员录取记录发生变化，未完成整队拒绝")
        elif approve:
            for individual in rows:
                self.admission_service.create_for_application(
                    academic_year_id=app.academic_year_id, student_id=individual.student_id,
                    teacher_id=app.teacher_id, source=AdmissionSource.ADMIT_ROUND1.value,
                    application=individual,
                )
        target = ApplicationStatus.APPROVED if approve else ApplicationStatus.REJECTED
        for individual in rows:
            previous = individual.status
            individual.status = target
            individual.version += 1
            individual.save(update_fields=("status", "version", "updated_at"))
            ApplicationReviewHistory.objects.create(
                application=individual, from_status=previous, to_status=target,
                operator_user_id=user.pk,
            )
        previous_status = app.status
        app.status = target_team_status
        app.version += 1
        app.save(update_fields=("status", "version", "updated_at"))
        self._log(team, user, "TEAM_APPROVED" if approve else "TEAM_REJECTED", application=app, detail={
            "member_count": len(rows), "from_status": previous_status,
            "to_status": app.status,
        })
        return app

    def second_round_classmates(self, user, academic_year_id, query="", page=1, page_size=20):
        student = self._student_for_user(user.pk)
        state = SystemState.objects.filter(academic_year_id=academic_year_id).first()
        if not state or state.current_state != SystemStateValue.SECOND_ROUND_OPEN.value:
            raise BusinessException("当前阶段不提供第二轮录取结果", code=ErrorCode.STATE_NOT_ALLOWED)
        if not student.class_name:
            return {"count": 0, "page": max(1, page), "page_size": page_size, "results": []}
        qs = StudentProfile.objects.filter(
            class_name=student.class_name, deleted_at__isnull=True,
            user__role=UserRole.STUDENT.value, user__status=UserStatus.ACTIVE.value,
            user__is_active=True,
        ).order_by("student_number")
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(student_number__icontains=query))
        total = qs.count()
        page = max(1, page)
        rows = list(qs[(page - 1) * page_size: page * page_size])
        outcomes = self._first_round_outcomes(academic_year_id, rows)
        return {"count": total, "page": page, "page_size": page_size, "results": [
            {
                "student_id": row.pk,
                "name": row.name,
                "student_number": row.student_number,
                "class_name": row.class_name,
                "is_self": row.pk == student.pk,
                "first_round_admission_status": outcomes[row.pk]["status"],
                "first_round_teacher_names": outcomes[row.pk]["teacher_names"],
                "eligible_for_second_round": outcomes[row.pk]["eligible"],
            }
            for row in rows
        ]}

    def invitee_directory(self, user, team_id, query="", page=1, page_size=20):
        team = StudentTeam.objects.select_related("leader").filter(pk=team_id).first()
        if not team:
            raise NotFoundError("队伍不存在")
        if team.leader_id != user.pk:
            raise BusinessException("仅队长可以搜索邀请对象", code=ErrorCode.PERMISSION_DENIED)
        state = SystemState.objects.filter(academic_year_id=team.academic_year_id).first()
        if not state or state.current_state not in (
            SystemStateValue.FIRST_ROUND_OPEN.value,
            SystemStateValue.SECOND_ROUND_OPEN.value,
        ) or team.status != StudentTeam.Status.ACTIVE:
            raise BusinessException("当前阶段不允许邀请队员", code=ErrorCode.STATE_NOT_ALLOWED)
        self._assert_member_mutable(
            team,
            2 if state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value else 1,
            state,
        )
        leader = StudentProfile.objects.get(pk=user.pk)
        if not leader.class_name:
            return {"count": 0, "page": max(1, page), "page_size": page_size, "results": []}
        now = timezone.now()
        pending_invitation = TeamInvitation.objects.filter(
            team_id=team.pk,
            invitee_id=OuterRef("pk"),
            status=TeamInvitation.Status.PENDING,
            expires_at__gt=now,
        )
        qs = StudentProfile.objects.filter(
            class_name=leader.class_name, deleted_at__isnull=True,
            user__role=UserRole.STUDENT.value, user__status=UserStatus.ACTIVE.value,
            user__is_active=True,
        ).annotate(
            has_pending_invitation=Exists(pending_invitation),
        ).exclude(pk=user.pk).order_by("student_number")
        second_round = state.current_state == SystemStateValue.SECOND_ROUND_OPEN.value
        if not second_round:
            active_personal_application = Application.objects.filter(
                academic_year_id=team.academic_year_id,
                student_id=OuterRef("pk"),
                round=ApplicationRound.FIRST_ROUND.value,
                status__in=(ApplicationStatus.PENDING, ApplicationStatus.APPROVED),
            )
            qs = qs.exclude(
                team_memberships__academic_year_id=team.academic_year_id,
            ).exclude(Exists(active_personal_application))
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(student_number__icontains=query))
        total = qs.count()
        page = max(1, page)
        rows = list(qs[(page - 1) * page_size: page * page_size])
        row_ids = [row.pk for row in rows]
        first_round_results = {}
        eligible_status = {}
        if second_round and row_ids:
            outcomes = self._first_round_outcomes(team.academic_year_id, rows)

            member_ids = set(TeamMembership.objects.filter(
                academic_year_id=team.academic_year_id, student_id__in=row_ids,
            ).values_list("student_id", flat=True))
            current_team_member_ids = set(TeamMembership.objects.filter(
                team_id=team.pk, student_id__in=row_ids,
            ).values_list("student_id", flat=True))
            personal_ids = set(Application.objects.filter(
                academic_year_id=team.academic_year_id, student_id__in=row_ids,
                round=ApplicationRound.SECOND_ROUND.value,
                status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
            ).values_list("student_id", flat=True))
            team_majors = list(TeamMembership.objects.filter(
                team_id=team.pk,
            ).values_list("student__major", flat=True))
            eligible_capacity = {
                row.pk: team.active_member_count < self.max_members_for_majors([*team_majors, row.major])
                for row in rows
            }
            for row in rows:
                outcome = outcomes[row.pk]
                admission_names = outcome["teacher_names"]
                display_status = outcome["status"]

                reason = None
                if display_status in ("ADMITTED", "UNVERIFIED"):
                    reason = "第一轮已录取或录取记录待核实"
                elif not outcome["eligible"]:
                    reason = "第一轮结果不符合第二轮组队资格"
                elif row.pk in current_team_member_ids:
                    reason = "已在当前队伍"
                elif row.pk in member_ids:
                    reason = "已加入其他队伍"
                elif row.pk in personal_ids:
                    reason = "已有有效个人志愿"
                elif row.has_pending_invitation:
                    reason = "已有待处理邀请"
                elif not eligible_capacity[row.pk]:
                    reason = "当前队伍人数已达上限"
                eligible_status[row.pk] = reason is None
                first_round_results[row.pk] = (display_status, admission_names, reason)
        return {"count": total, "page": page, "page_size": page_size, "results": [
            {"student_id": row.pk, "name": row.name, "student_number": row.student_number, "class_name": row.class_name,
             "has_pending_invitation": row.has_pending_invitation,
             **({
                 "first_round_admission_status": first_round_results[row.pk][0],
                 "first_round_teacher_names": first_round_results[row.pk][1],
                 "eligible_for_invite": eligible_status[row.pk],
                 "invite_disabled_reason": first_round_results[row.pk][2],
             } if second_round else {})}
            for row in rows
        ]}

    def received_invitations(self, user):
        self._student_for_user(user.pk)
        now = timezone.now()
        TeamInvitation.objects.filter(invitee_id=user.pk, status=TeamInvitation.Status.PENDING, expires_at__lte=now).update(
            status=TeamInvitation.Status.EXPIRED, open_slot=None, responded_at=now, version=models_f("version") + 1,
        )
        return TeamInvitation.objects.filter(invitee_id=user.pk).select_related(
            "team", "team__leader", "inviter", "team__academic_year",
        ).order_by("-created_at")

    def sent_invitations(self, user):
        now = timezone.now()
        TeamInvitation.objects.filter(
            team__leader_id=user.pk, status=TeamInvitation.Status.PENDING,
            expires_at__lte=now,
        ).update(status=TeamInvitation.Status.EXPIRED, open_slot=None, responded_at=now, version=models_f("version") + 1)
        return TeamInvitation.objects.filter(team__leader_id=user.pk).select_related(
            "team", "team__leader", "invitee", "team__academic_year",
        ).order_by("-created_at")

    def final_assignment_options(self, user, team_id):
        if user.role != UserRole.ADMIN.value:
            raise BusinessException("仅管理员可查看整队分配选项", code=ErrorCode.PERMISSION_DENIED)
        team = StudentTeam.objects.filter(pk=team_id).first()
        if not team:
            raise NotFoundError("队伍不存在")
        state = SystemState.objects.filter(academic_year_id=team.academic_year_id).first()
        member_ids = list(TeamMembership.objects.filter(team=team).order_by("student_id").values_list("student_id", flat=True))
        members = list(StudentProfile.objects.select_related("user").filter(pk__in=member_ids).order_by("pk"))
        admissions = list(Admission.objects.filter(academic_year_id=team.academic_year_id, student_id__in=member_ids).select_related("teacher").values("student_id", "teacher_id", "teacher__name"))
        pending_apps = TeamApplication.objects.filter(team=team, status=TeamApplication.Status.PENDING).exists()
        assigned = bool(admissions)
        eligible = bool(
            team.status == StudentTeam.Status.ACTIVE
            and len(members) == team.active_member_count
            and 1 <= len(members) <= self.max_members_for_majors([member.major for member in members])
            and not assigned
            and not pending_apps
            and state and state.current_state in (SystemStateValue.AUTO_ASSIGN.value, SystemStateValue.FINISHED.value)
            and all(m.user.role == UserRole.STUDENT.value and m.user.status == UserStatus.ACTIVE.value and m.user.is_active for m in members)
        )
        reason = ""
        if team.status != StudentTeam.Status.ACTIVE:
            reason = "队伍已解散"
        elif len(members) != team.active_member_count or not members:
            reason = "队伍成员数据不完整"
        elif len(members) > self.max_members_for_majors([member.major for member in members]):
            reason = "队伍人数超过当前专业规则上限"
        elif assigned:
            reason = "队伍成员已有录取记录，不能重复分配"
        elif pending_apps:
            reason = "队伍仍有待审核志愿，不能进行最终分配"
        elif not state or state.current_state not in (SystemStateValue.AUTO_ASSIGN.value, SystemStateValue.FINISHED.value):
            reason = "当前阶段不允许最终分配"
        elif not all(m.user.role == UserRole.STUDENT.value and m.user.status == UserStatus.ACTIVE.value and m.user.is_active for m in members):
            reason = "队伍中有未启用学生，不能分配"
        counts = dict(Admission.objects.filter(academic_year_id=team.academic_year_id).values("teacher_id").annotate(count=Count("id")).values_list("teacher_id", "count"))
        teacher_options = []
        quotas = TeacherQuota.objects.filter(academic_year_id=team.academic_year_id, deleted_at__isnull=True).select_related("teacher", "teacher__user").order_by("teacher__name")
        for quota in quotas:
            teacher = quota.teacher
            if teacher.deleted_at is not None or teacher.user.role != UserRole.TEACHER.value or teacher.user.status != UserStatus.ACTIVE.value or not teacher.user.is_active:
                continue
            remaining = max(0, quota.max_quota - counts.get(teacher.pk, 0))
            teacher_options.append({"teacher_id": teacher.pk, "teacher_name": teacher.name, "max_quota": quota.max_quota, "remaining_quota": remaining, "eligible": remaining >= len(members)})
        return {"team_id": team.pk, "team_no": team.team_no, "leader_name": team.leader.name, "member_count": len(members), "max_members": self.max_members_for_majors([member.major for member in members]), "members": [{"student_id": m.pk, "name": m.name, "student_number": m.student_number, "class_name": m.class_name, "major": m.major} for m in members], "eligible": eligible, "reason": reason, "assigned": assigned, "assignment_teacher": admissions[0]["teacher__name"] if assigned and admissions else None, "version": team.version, "teachers": teacher_options}

    @transaction.atomic
    def manual_assign_team(self, user, team_id, teacher_id, expected_version):
        if user.role != UserRole.ADMIN.value:
            raise BusinessException("仅管理员可执行整队最终分配", code=ErrorCode.PERMISSION_DENIED)
        hint = StudentTeam.objects.filter(pk=team_id).values("academic_year_id", "leader_id").first()
        if not hint:
            raise NotFoundError("队伍不存在")
        member_ids = list(TeamMembership.objects.filter(team_id=team_id).order_by("student_id").values_list("student_id", flat=True))
        self._lock_students([*member_ids, hint["leader_id"]])
        state = self._lock_state(hint["academic_year_id"])
        if state.current_state not in (SystemStateValue.AUTO_ASSIGN.value, SystemStateValue.FINISHED.value):
            raise BusinessException("当前阶段不允许最终分配", code=ErrorCode.STATE_NOT_ALLOWED)
        team = StudentTeam.objects.select_for_update().filter(pk=team_id).first()
        if not team or team.status != StudentTeam.Status.ACTIVE:
            raise NotFoundError("有效队伍不存在")
        self._version(team.version, expected_version, "队伍")
        current_member_ids = list(TeamMembership.objects.select_for_update().filter(team=team).order_by("student_id").values_list("student_id", flat=True))
        members = self._lock_students(current_member_ids)
        current_majors = [profile.major for profile in members.values()]
        max_members = self.max_members_for_majors(current_majors)
        if not current_member_ids or len(current_member_ids) > max_members or len(current_member_ids) != team.active_member_count:
            self._conflict("队伍成员数据不完整，未执行分配")
        if TeamApplication.objects.select_for_update().filter(team=team, status=TeamApplication.Status.PENDING).exists():
            self._conflict("队伍仍有待审核志愿，不能进行最终分配")
        if Admission.objects.select_for_update().filter(academic_year_id=team.academic_year_id, student_id__in=current_member_ids).exists():
            self._conflict("队伍成员已有录取记录，不能重复分配")
        profiles = list(StudentProfile.objects.select_related("user").filter(pk__in=current_member_ids).order_by("pk"))
        if any(p.user.role != UserRole.STUDENT.value or p.user.status != UserStatus.ACTIVE.value or not p.user.is_active for p in profiles):
            self._conflict("队伍中有未启用学生，未执行分配")
        quota = TeacherQuota.objects.select_for_update().filter(academic_year_id=team.academic_year_id, teacher_id=teacher_id, deleted_at__isnull=True).first()
        if not quota:
            self._conflict("该导师本学年未配置名额")
        admitted_count = self.admission_service.repository.count_by_teacher_current(teacher_id, team.academic_year_id)
        remaining = quota.max_quota - admitted_count
        if remaining < len(profiles):
            self._conflict(f"导师剩余名额不足：队伍需要 {len(profiles)} 个，当前仅剩 {max(0, remaining)} 个")
        created = []
        for profile in profiles:
            created.append(self.admission_service.allocate(
                academic_year_id=team.academic_year_id,
                student_id=profile.pk,
                teacher_id=teacher_id,
                source=AdmissionSource.MANUAL.value,
            ))
        self._log(team, user, "TEAM_MANUAL_ASSIGNED", application=None, detail={
            "teacher_id": teacher_id, "member_count": len(created),
            "student_ids": current_member_ids, "admission_ids": [row.pk for row in created],
        })
        return created

    @transaction.atomic
    def revoke_invitation(self, user, invitation_id, expected_version):
        hint = TeamInvitation.objects.filter(pk=invitation_id).values("team_id", "team__academic_year_id", "team__leader_id").first()
        if not hint:
            raise NotFoundError("邀请不存在")
        self._lock_students([hint["team__leader_id"]])
        self._lock_state(hint["team__academic_year_id"])
        team = StudentTeam.objects.select_for_update().get(pk=hint["team_id"])
        row = TeamInvitation.objects.select_for_update().get(pk=invitation_id)
        if team.leader_id != user.pk:
            raise BusinessException("仅队长可以撤销邀请", code=ErrorCode.PERMISSION_DENIED)
        self._version(row.version, expected_version, "邀请")
        if row.status != TeamInvitation.Status.PENDING:
            self._conflict("该邀请已处理")
        row.status = TeamInvitation.Status.REVOKED
        row.open_slot = None
        row.responded_at = timezone.now()
        row.version += 1
        row.save(update_fields=("status", "open_slot", "responded_at", "version", "updated_at"))
        team.version += 1
        team.save(update_fields=("version", "updated_at"))
        self._log(team, user, "INVITATION_REVOKED", target=row.invitee_id)
        return row


def models_f(name):
    from django.db.models import F
    return F(name)
