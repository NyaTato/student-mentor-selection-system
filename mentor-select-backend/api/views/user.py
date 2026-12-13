"""user_view - 用户接口

权限策略（本模块收紧项已标注）：
- login: AllowAny（公开接口）
- get_user: IsAuthenticated
- list_users: IsAdmin（收紧：用户列表含全部账号信息，不允许普通用户枚举）
- change_password: IsAuthenticated + 本人（收紧：只能修改自己的密码，改他人返回 403）
- 写操作（create/update/delete/reset_password/disable/enable）: IsAdmin
"""
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from django.db import transaction
import json

from api.schema import (
    ChangePasswordSerializer,
    BatchUserStatusSerializer,
    IdSerializer,
    LoginSerializer,
    ResetPasswordSerializer,
    UserCreateSerializer,
    UserListQuerySerializer,
    UserUpdateSerializer,
)
from apps.common.permissions import IsAdmin, IsAuthenticated
from apps.common.response import ApiResponse
from apps.common.exceptions import AuthenticationFailedError
from apps.common.enums import UserRole
from apps.common.enums import OperationAction, UserStatus
from apps.logs.models import OperationLog
from apps.users.models import User
from constant.error_code import ErrorCode
from apps.users.services import AuthService
from lib.service.user_service import UserService


def _user_to_dict(user) -> dict:
    """User 对象转 dict（不含密码）"""
    if user is None:
        return None
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "status": user.status,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
    }


@api_view(["POST"])
@permission_classes([AllowAny])
def login(request: Request) -> Response:
    """用户登录

    POST /api/v2/users/login
    """
    serializer = LoginSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    try:
        auth_data = AuthService.login(
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
    except AuthenticationFailedError:
        return ApiResponse.error(code=ErrorCode.LOGIN_FAILED, message="用户名或密码错误", http_status_code=401)
    return ApiResponse.success(data=auth_data, message="登录成功")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user(request: Request, user_id: int) -> Response:
    """获取用户信息

    GET /api/v2/users/{user_id}
    """
    actor_role = getattr(request.user, "role", None)
    if actor_role not in {role.value for role in UserRole}:
        return ApiResponse.error(
            code=ErrorCode.PERMISSION_DENIED,
            message="无权查看用户信息",
            http_status_code=403,
        )
    if actor_role != UserRole.ADMIN.value and request.user.id != user_id:
        return ApiResponse.error(
            code=ErrorCode.PERMISSION_DENIED,
            message="只能查看本人信息",
            http_status_code=403,
        )

    user = UserService.get_user(user_id)
    if user is None:
        return ApiResponse.error(code=ErrorCode.NOT_FOUND, message="用户不存在", http_status_code=404)
    return ApiResponse.success(data=_user_to_dict(user), message="查询成功")


@api_view(["GET"])
@permission_classes([IsAdmin])
def list_users(request: Request) -> Response:
    """查询用户列表（分页）

    GET /api/v2/users/list?page=1&page_size=20

    权限：仅管理员（收紧，用户列表不得对普通用户开放）
    """
    serializer = UserListQuerySerializer(data=request.query_params)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    result = UserService.list_users(
        page=serializer.validated_data["page"],
        page_size=serializer.validated_data["page_size"],
    )
    result["list"] = [_user_to_dict(u) for u in result["list"]]
    return ApiResponse.success(data=result, message="查询成功")


@api_view(["POST"])
@permission_classes([IsAdmin])
def create_user(request: Request) -> Response:
    """创建用户

    POST /api/v2/users/create
    """
    serializer = UserCreateSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    try:
        user_id = UserService.create_user(
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
            role=serializer.validated_data["role"],
        )
    except ValueError as e:
        return ApiResponse.error(code=ErrorCode.BUSINESS_ERROR, message=str(e))
    return ApiResponse.success(data={"user_id": user_id}, message="创建成功")


@api_view(["PUT"])
@permission_classes([IsAdmin])
def update_user(request: Request, user_id: int) -> Response:
    """更新用户信息

    PUT /api/v2/users/{user_id}/update
    """
    serializer = UserUpdateSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    try:
        affected = UserService.update_user(user_id, **serializer.validated_data)
    except ValueError as e:
        return ApiResponse.error(code=ErrorCode.BUSINESS_ERROR, message=str(e))
    return ApiResponse.success(data={"affected": affected}, message="更新成功")


@api_view(["PUT"])
@permission_classes([IsAuthenticated])
def change_password(request: Request, user_id: int) -> Response:
    """修改密码

    PUT /api/v2/users/{user_id}/change_password

    权限：仅本人。修改他人密码一律 403（管理员改密码走 reset_password）。
    这是有意的契约收紧：旧实现允许任何已认证用户修改任意用户密码。
    """
    if getattr(request.user, "role", None) == UserRole.STUDENT.value:
        return ApiResponse.error(
            code=ErrorCode.PERMISSION_DENIED,
            message="学生账号密码由管理员统一管理，请联系管理员",
            http_status_code=403,
        )
    allowed_roles = (UserRole.TEACHER.value, UserRole.ADMIN.value)
    if getattr(request.user, "role", None) not in allowed_roles:
        return ApiResponse.error(
            code=ErrorCode.PERMISSION_DENIED,
            message="当前角色无权修改密码",
            http_status_code=403,
        )
    if not getattr(request.user, "id", None) or request.user.id != user_id:
        return ApiResponse.error(
            code=ErrorCode.NOT_FOUND,
            message="只能修改自己的密码",
            http_status_code=403,
        )
    serializer = ChangePasswordSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    try:
        ok = UserService.change_password(
            user_id=user_id,
            old_password=serializer.validated_data["old_password"],
            new_password=serializer.validated_data["new_password"],
        )
    except ValueError as e:
        return ApiResponse.error(code=ErrorCode.BUSINESS_ERROR, message=str(e))
    if not ok:
        return ApiResponse.error(code=ErrorCode.PASSWORD_INCORRECT, message="旧密码错误")
    return ApiResponse.success(message="密码修改成功")


@api_view(["PUT"])
@permission_classes([IsAdmin])
def reset_password(request: Request, user_id: int) -> Response:
    """重置密码（管理员用）

    PUT /api/v2/users/{user_id}/reset_password
    """
    serializer = ResetPasswordSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    try:
        affected = UserService.reset_password(
            user_id=user_id,
            new_password=serializer.validated_data["new_password"],
        )
    except ValueError as e:
        return ApiResponse.error(code=ErrorCode.BUSINESS_ERROR, message=str(e))
    return ApiResponse.success(data={"affected": affected}, message="密码重置成功")


@api_view(["PUT"])
@permission_classes([IsAdmin])
def disable_user(request: Request, user_id: int) -> Response:
    """禁用用户

    PUT /api/v2/users/{user_id}/disable
    """
    serializer = IdSerializer(data={"id": user_id})
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    affected = UserService.disable_user(user_id)
    return ApiResponse.success(data={"affected": affected}, message="禁用成功")


@api_view(["PUT"])
@permission_classes([IsAdmin])
def enable_user(request: Request, user_id: int) -> Response:
    """启用用户

    PUT /api/v2/users/{user_id}/enable
    """
    serializer = IdSerializer(data={"id": user_id})
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    affected = UserService.enable_user(user_id)
    return ApiResponse.success(data={"affected": affected}, message="启用成功")


@api_view(["POST"])
@permission_classes([IsAdmin])
def batch_set_user_status(request: Request) -> Response:
    """批量启用或禁用学生/导师账号；管理员账号始终拒绝。"""
    serializer = BatchUserStatusSerializer(data=request.data)
    if not serializer.is_valid():
        return ApiResponse.error(
            code=ErrorCode.VALIDATION_ERROR,
            message="参数校验失败",
            data=serializer.errors,
        )

    target_status = int(serializer.validated_data["status"])
    target_ids = sorted(serializer.validated_data["user_ids"])
    results = []
    for user_id in target_ids:
        try:
            with transaction.atomic():
                result, user = UserService.set_managed_account_status(user_id, target_status)
                if result == "not_found":
                    results.append({"user_id": user_id, "status": "failed", "reason": "账号不存在"})
                    continue
                if result == "role_not_allowed":
                    results.append({"user_id": user_id, "status": "failed", "reason": "仅允许批量操作学生和导师账号"})
                    continue
                if result == "unchanged":
                    results.append({"user_id": user_id, "status": "unchanged"})
                    continue
                if result != "updated" or user is None:
                    results.append({"user_id": user_id, "status": "failed", "reason": "账号状态未更新"})
                    continue

                action = (
                    OperationAction.UPDATE_USER.value
                    if target_status == UserStatus.ACTIVE.value
                    else OperationAction.DISABLE_USER.value
                )
                OperationLog.objects.create(
                    user=request.user,
                    action=action,
                    target_type="user",
                    target_id=user_id,
                    detail=json.dumps(
                        {"operation": "enable" if target_status == UserStatus.ACTIVE.value else "disable", "role": user.role},
                        ensure_ascii=False,
                    ),
                    ip_address=request.META.get("REMOTE_ADDR") or "127.0.0.1",
                )
                results.append({"user_id": user_id, "status": "updated"})
        except Exception:
            # Keep partial-success semantics without returning internal exception details.
            results.append({"user_id": user_id, "status": "failed", "reason": "状态更新失败"})

    summary = {
        "requested": len(target_ids),
        "updated": sum(row["status"] == "updated" for row in results),
        "unchanged": sum(row["status"] == "unchanged" for row in results),
        "failed": sum(row["status"] == "failed" for row in results),
        "results": results,
    }
    return ApiResponse.success(data=summary, message="批量状态操作完成")


@api_view(["DELETE"])
@permission_classes([IsAdmin])
def delete_user(request: Request, user_id: int) -> Response:
    """删除用户

    DELETE /api/v2/users/{user_id}/delete
    """
    serializer = IdSerializer(data={"id": user_id})
    if not serializer.is_valid():
        return ApiResponse.error(code=ErrorCode.VALIDATION_ERROR, message="参数校验失败", data=serializer.errors)
    affected = UserService.delete_user(user_id)
    return ApiResponse.success(data={"affected": affected}, message="删除成功")
