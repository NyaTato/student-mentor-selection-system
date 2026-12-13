"""Safe physical deletion helpers for user accounts."""

from django.db import transaction
from django.db.models.deletion import CASCADE

from apps.common.enums import UserRole
from apps.common.exceptions import ConflictError
from apps.users.models import AdminProfile, User


def _assert_no_cascading_user_records(user: User) -> None:
    """Do not silently erase records that merely happen to cascade from a user."""
    for relation in user._meta.related_objects:
        if relation.on_delete is not CASCADE:
            continue
        related_model = relation.related_model
        relation_field = relation.field
        if related_model._base_manager.filter(**{relation_field.name: user}).exists():
            raise ConflictError("该账号存在关联记录，不能直接物理删除")


@transaction.atomic
def hard_delete_user_and_profile(user: User) -> None:
    """Physically delete a user's profile and account without erasing history.

    Foreign-key PROTECT relations remain authoritative for applications,
    admissions, quotas, and audit history. CASCADE relations are checked first
    so deleting an account cannot silently remove dependent records.
    """
    from apps.common.repositories import BaseRepository
    from apps.students.models import StudentProfile
    from apps.teachers.models import TeacherProfile

    _assert_no_cascading_user_records(user)

    profile_model_by_role = {
        UserRole.STUDENT.value: StudentProfile,
        UserRole.TEACHER.value: TeacherProfile,
        UserRole.ADMIN.value: AdminProfile,
    }
    profile_model = profile_model_by_role.get(user.role)
    if profile_model is not None:
        if user.role == UserRole.TEACHER.value:
            # Quota rows are configuration owned by the teacher, not audit
            # history. Remove them in the same transaction; any application
            # or admission reference to the teacher still blocks the profile.
            from apps.teachers.models import TeacherQuota

            TeacherQuota.all_objects.filter(teacher_id=user.pk).delete()
        profile = profile_model.all_objects.filter(user_id=user.pk).first()
        if profile is not None:
            BaseRepository(profile_model).hard_delete(profile)

    BaseRepository(User).hard_delete(user)
