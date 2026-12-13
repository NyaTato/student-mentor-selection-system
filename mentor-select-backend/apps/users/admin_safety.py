"""Transactional guards for preserving at least one effective administrator."""

from django.db import transaction

from apps.common.enums import UserRole, UserStatus
from apps.common.exceptions import ConflictError
from apps.users.models import User


def guard_active_admin_removal(
    user_id: int,
    *,
    next_role: int | None = None,
    next_status: int | None = None,
    delete: bool = False,
) -> None:
    """Lock active administrators in stable order and reject removing the last one.

    Callers must hold an atomic transaction through the ensuing write. The row
    locks serialize competing admin disables, demotions, and deletes on MySQL.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("admin safety guard requires an atomic transaction")

    active_admins = list(
        User.objects.select_for_update()
        .filter(
            role=UserRole.ADMIN.value,
            status=UserStatus.ACTIVE.value,
            is_active=True,
            deleted_at__isnull=True,
        )
        .order_by("pk")
    )
    target = next((admin for admin in active_admins if admin.pk == user_id), None)
    if target is None:
        return

    removes_admin = delete or (
        next_role is not None and next_role != UserRole.ADMIN.value
    ) or (next_status is not None and next_status != UserStatus.ACTIVE.value)
    if removes_admin and len(active_admins) <= 1:
        raise ConflictError("不能禁用、降级或删除最后一个启用的管理员")
