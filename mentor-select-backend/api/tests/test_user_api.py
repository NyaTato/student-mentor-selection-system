"""User API 接口测试

fixtures（api_client / jwt_client 等）由 api/tests/conftest.py 自动发现，
不再使用 `from api.tests.conftest import *`：import-star 会把 conftest 中的同名人
（含根 conftest fixtures）注入测试模块作用域，造成静默覆盖。
"""
import pytest
from rest_framework.test import APIClient

from apps.users.models import User
from apps.logs.models import OperationLog
from apps.common.enums import UserRole, UserStatus


@pytest.mark.django_db
def test_user_login_param_validation(api_client):
    """登录参数校验：缺少 password 应返回 400"""
    response = api_client.post("/api/v2/users/login", {"username": "testuser"}, format="json")
    assert response.status_code == 400
    data = response.json()
    assert data["code"] != 0
    assert "message" in data


@pytest.mark.django_db
def test_user_login_wrong_credentials(api_client):
    """登录失败：不存在的用户返回 401"""
    response = api_client.post(
        "/api/v2/users/login",
        {"username": "nonexistent", "password": "WrongPass123"},
        format="json",
    )
    assert response.status_code == 401
    data = response.json()
    assert data["code"] == 1002


@pytest.mark.django_db
def test_create_user_param_validation_short_password(api_client):
    """创建用户参数校验：密码少于 8 位应返回 400"""
    response = api_client.post(
        "/api/v2/users/create",
        {"username": "newuser", "password": "short", "role": 1},
        format="json",
    )
    assert response.status_code == 400
    data = response.json()
    assert data["code"] == 1001


@pytest.mark.django_db
def test_create_user_param_validation_invalid_role(api_client):
    """创建用户参数校验：无效角色应返回 400"""
    response = api_client.post(
        "/api/v2/users/create",
        {"username": "newuser", "password": "ValidPass123", "role": 99},
        format="json",
    )
    assert response.status_code == 400
    data = response.json()
    assert data["code"] == 1001


@pytest.mark.django_db
def test_create_user_success(api_client):
    """创建用户成功"""
    response = api_client.post(
        "/api/v2/users/create",
        {"username": "newuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["code"] == 0
    assert data["message"] == "创建成功"
    assert "user_id" in data["data"]


@pytest.mark.django_db
def test_create_user_duplicate(api_client):
    """创建重复用户应失败"""
    payload = {"username": "dupuser", "password": "ValidPass123", "role": 1}
    # 第一次创建
    api_client.post("/api/v2/users/create", payload, format="json")
    # 第二次创建应失败
    response = api_client.post("/api/v2/users/create", payload, format="json")
    assert response.status_code == 400
    data = response.json()
    assert data["code"] == 1004


@pytest.mark.django_db
def test_user_login_after_create(api_client):
    """创建用户后可以登录"""
    api_client.post(
        "/api/v2/users/create",
        {"username": "loginuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    response = api_client.post(
        "/api/v2/users/login",
        {"username": "loginuser", "password": "ValidPass123"},
        format="json",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["code"] == 0
    assert data["message"] == "登录成功"
    assert data["data"]["user"]["username"] == "loginuser"
    assert data["data"]["access"]
    assert data["data"]["refresh"]
    # 密码不应返回
    assert "password" not in data["data"]["user"]


@pytest.mark.django_db
def test_get_user_not_found(api_client):
    """获取不存在的用户返回 404"""
    response = api_client.get("/api/v2/users/99999")
    assert response.status_code == 404
    data = response.json()
    assert data["code"] == 1003


@pytest.mark.django_db
def test_v2_role_change_revokes_existing_access_token(api_client, jwt_client):
    """Legacy v2 user updates must revoke tokens after role reassignment."""
    from apps.common.enums import UserRole

    user = User.objects.create_user(
        username="role_change_token_student",
        password="ValidPass123",
        role=UserRole.STUDENT.value,
    )
    old_role_client = jwt_client(user)

    response = api_client.put(
        f"/api/v2/users/{user.id}/update",
        {"role": UserRole.TEACHER.value},
        format="json",
    )
    assert response.status_code == 200

    assert old_role_client.get("/api/v2/auth/me/").status_code == 401


@pytest.mark.django_db
def test_list_users(api_client):
    """查询用户列表"""
    # 创建几个用户
    for i in range(3):
        api_client.post(
            "/api/v2/users/create",
            {"username": f"listuser{i}", "password": "ValidPass123", "role": 1},
            format="json",
        )
    response = api_client.get("/api/v2/users/list?page=1&page_size=10")
    assert response.status_code == 200
    data = response.json()
    assert data["code"] == 0
    assert "list" in data["data"]
    assert "total" in data["data"]
    assert data["data"]["total"] >= 3


@pytest.mark.django_db
def test_list_users_param_validation(api_client):
    """查询用户列表参数校验：page_size 超过 100 应返回 400"""
    response = api_client.get("/api/v2/users/list?page=1&page_size=200")
    assert response.status_code == 400


@pytest.mark.django_db
def test_disable_enable_user(api_client):
    """禁用/启用用户"""
    # 创建用户
    create_resp = api_client.post(
        "/api/v2/users/create",
        {"username": "disableuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    # 禁用
    response = api_client.put(f"/api/v2/users/{user_id}/disable")
    assert response.status_code == 200
    assert response.json()["code"] == 0
    # 验证已禁用（登录应失败）
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "disableuser", "password": "ValidPass123"},
        format="json",
    )
    assert login_resp.status_code == 401
    # 启用
    response = api_client.put(f"/api/v2/users/{user_id}/enable")
    assert response.status_code == 200
    # 验证可以登录
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "disableuser", "password": "ValidPass123"},
        format="json",
    )
    assert login_resp.status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize(
    "operation",
    ["disable", "status", "role", "delete_user", "delete_admin"],
)
def test_last_active_admin_cannot_be_removed_or_demoted(api_client, api_admin_user, operation):
    """管理员写操作不能锁死最后一个仍可登录的管理员。"""
    from apps.common.enums import UserRole, UserStatus
    from apps.users.models import AdminProfile

    api_admin_user.refresh_from_db()
    admin_profile = AdminProfile.objects.create(user=api_admin_user, name="最后管理员")

    if operation == "disable":
        response = api_client.put(
            f"/api/v2/users/{api_admin_user.id}/disable", {}, format="json"
        )
    elif operation == "status":
        response = api_client.put(
            f"/api/v2/users/{api_admin_user.id}/update",
            {"status": 2},
            format="json",
        )
    elif operation == "role":
        response = api_client.put(
            f"/api/v2/users/{api_admin_user.id}/update",
            {"role": UserRole.TEACHER.value},
            format="json",
        )
    elif operation == "delete_user":
        response = api_client.delete(f"/api/v2/users/{api_admin_user.id}/delete")
    else:
        response = api_client.delete(
            f"/api/v2/admins/{admin_profile.pk}/delete"
        )

    assert response.status_code == 409, response.json()
    api_admin_user.refresh_from_db()
    assert api_admin_user.role == UserRole.ADMIN.value
    assert api_admin_user.status == UserStatus.ACTIVE.value
    assert api_admin_user.is_active is True
    assert api_admin_user.deleted_at is None
    assert AdminProfile.objects.filter(pk=api_admin_user.pk).exists()


@pytest.mark.django_db
def test_admin_delete_allowed_when_another_active_admin_remains(api_client, api_admin_user):
    """最后一个管理员保护仍允许删除其中一个管理员。"""
    from apps.common.enums import UserRole, UserStatus
    from apps.users.models import AdminProfile

    other = User.objects.create_user(
        username="removable_admin",
        password="ValidPass123",
        role=UserRole.ADMIN.value,
        status=UserStatus.ACTIVE.value,
    )
    profile = AdminProfile.objects.create(user=other, name="可删除管理员")

    response = api_client.delete(f"/api/v2/admins/{profile.pk}/delete")

    assert response.status_code == 200
    assert not User.all_objects.filter(pk=other.pk).exists()
    assert not AdminProfile.all_objects.filter(pk=profile.pk).exists()
    assert User.objects.filter(
        role=UserRole.ADMIN.value,
        status=UserStatus.ACTIVE.value,
        is_active=True,
        deleted_at__isnull=True,
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_admin_deletes_preserve_one_active_admin(api_admin_user):
    """Concurrent cross-deletes serialize and cannot remove every active admin."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connection
    from django.db import close_old_connections
    from rest_framework.test import APIClient

    from apps.common.enums import UserRole, UserStatus
    from apps.users.models import AdminProfile

    if connection.vendor != "mysql":
        pytest.skip("requires MySQL row-level SELECT FOR UPDATE behavior")

    other = User.objects.create_user(
        username="concurrent_removable_admin",
        password="ValidPass123",
        role=UserRole.ADMIN.value,
        status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=api_admin_user, name="管理员 A")
    other_profile = AdminProfile.objects.create(user=other, name="管理员 B")
    barrier = Barrier(2)

    def delete_admin(caller, target_id):
        close_old_connections()
        try:
            client = APIClient()
            client.force_authenticate(user=caller)
            barrier.wait(timeout=5)
            response = client.delete(f"/api/v2/admins/{target_id}/delete")
            return response.status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda args: delete_admin(*args),
                [
                    (api_admin_user, other_profile.pk),
                    (other, api_admin_user.pk),
                ],
            )
        )

    assert sorted(results) == [200, 409]
    assert User.objects.filter(
        role=UserRole.ADMIN.value,
        status=UserStatus.ACTIVE.value,
        is_active=True,
        deleted_at__isnull=True,
    ).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["disable", "demote", "delete"])
def test_v1_user_management_cannot_remove_last_active_admin(
    api_client, api_admin_user, operation
):
    """The legacy V1 ViewSet must enforce the same last-admin invariant."""
    from apps.common.enums import UserRole, UserStatus

    path = f"/api/v1/users/{api_admin_user.pk}/"
    if operation == "disable":
        response = api_client.patch(path, {"status": UserStatus.DISABLED.value}, format="json")
    elif operation == "demote":
        response = api_client.patch(path, {"role": UserRole.TEACHER.value}, format="json")
    else:
        response = api_client.delete(path)

    assert response.status_code == 409
    api_admin_user.refresh_from_db()
    assert api_admin_user.role == UserRole.ADMIN.value
    assert api_admin_user.status == UserStatus.ACTIVE.value
    assert api_admin_user.is_active is True
    assert api_admin_user.deleted_at is None


@pytest.mark.django_db
def test_change_password(api_client, jwt_client):
    """修改密码：本人修改自己密码成功

    契约变更说明（2026-10-16 安全收紧）：
    change_password 从「任意已认证用户可改任意用户密码」收紧为「仅本人」。
    原测试用管理员客户端修改他人密码，因此改为以该用户本人的 v1 JWT 调用；
    断言内容（成功后新密码可登录、旧密码失败）保持不变。
    """
    # 创建用户
    create_resp = api_client.post(
        "/api/v2/users/create",
            {"username": "pwduser", "password": "ValidPass123", "role": 2},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    # 以本人 JWT 修改密码
    owner_client = jwt_client(User.objects.get(pk=user_id))
    response = owner_client.put(
        f"/api/v2/users/{user_id}/change_password",
        {"old_password": "ValidPass123", "new_password": "NewPass456"},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["code"] == 0
    # 用新密码登录
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "pwduser", "password": "NewPass456"},
        format="json",
    )
    assert login_resp.status_code == 200
    # 旧密码应失败
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "pwduser", "password": "ValidPass123"},
        format="json",
    )
    assert login_resp.status_code == 401


@pytest.mark.django_db
def test_change_password_wrong_old(api_client, jwt_client):
    """修改密码：旧密码错误应失败（本人 JWT，见上方契约变更说明）"""
    create_resp = api_client.post(
        "/api/v2/users/create",
            {"username": "pwduser2", "password": "ValidPass123", "role": 2},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    owner_client = jwt_client(User.objects.get(pk=user_id))
    response = owner_client.put(
        f"/api/v2/users/{user_id}/change_password",
        {"old_password": "WrongOld", "new_password": "NewPass456"},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["code"] == 1005


@pytest.mark.django_db
def test_change_password_other_user_forbidden(api_client):
    """修改密码：管理员也不能改他人密码（返回 403）

    管理员改密码走 reset_password 接口，避免绕过旧密码校验的越权路径。
    """
    create_resp = api_client.post(
        "/api/v2/users/create",
        {"username": "pwduser3", "password": "ValidPass123", "role": 1},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    response = api_client.put(
        f"/api/v2/users/{user_id}/change_password",
        {"old_password": "ValidPass123", "new_password": "NewPass456"},
        format="json",
    )
    assert response.status_code == 403
    # 原密码仍有效
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "pwduser3", "password": "ValidPass123"},
        format="json",
    )
    assert login_resp.status_code == 200


@pytest.mark.django_db
def test_list_users_forbidden_for_non_admin(api_client, jwt_client):
    """用户列表仅管理员可读（学生访问返回 403）"""
    create_resp = api_client.post(
        "/api/v2/users/create",
        {"username": "plerbuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    student_client = jwt_client(User.objects.get(pk=user_id))
    response = student_client.get("/api/v2/users/list?page=1&page_size=10")
    assert response.status_code == 403


@pytest.mark.django_db
def test_reset_password(api_client):
    """重置密码（管理员用）"""
    create_resp = api_client.post(
        "/api/v2/users/create",
        {"username": "resetuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    original_login = api_client.post(
        "/api/v2/users/login",
        {"username": "resetuser", "password": "ValidPass123"},
        format="json",
    )
    old_tokens = original_login.json()["data"]
    response = api_client.put(
        f"/api/v2/users/{user_id}/reset_password",
        {"new_password": "ResetNew123"},
        format="json",
    )
    assert response.status_code == 200
    anonymous = APIClient()
    assert anonymous.get(
        "/api/v2/auth/me/",
        HTTP_AUTHORIZATION=f"Bearer {old_tokens['access']}",
    ).status_code == 401
    assert anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": old_tokens["refresh"]}, format="json"
    ).status_code == 401
    # 用新密码登录
    login_resp = api_client.post(
        "/api/v2/users/login",
        {"username": "resetuser", "password": "ResetNew123"},
        format="json",
    )
    assert login_resp.status_code == 200


@pytest.mark.django_db
def test_delete_user(api_client):
    """删除用户"""
    create_resp = api_client.post(
        "/api/v2/users/create",
        {"username": "deleteuser", "password": "ValidPass123", "role": 1},
        format="json",
    )
    user_id = create_resp.json()["data"]["user_id"]
    response = api_client.delete(f"/api/v2/users/{user_id}/delete")
    assert response.status_code == 200
    assert response.json()["code"] == 0
    # 查询应返回 404
    get_resp = api_client.get(f"/api/v2/users/{user_id}")
    assert get_resp.status_code == 404


@pytest.mark.django_db
def test_batch_status_updates_students_and_teachers_and_revokes_tokens(
    api_client, api_student_user, api_teacher_user,
):
    before_version = api_student_user.auth_token_version
    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["requested"], data["updated"], data["unchanged"], data["failed"]) == (1, 1, 0, 0)
    api_student_user.refresh_from_db()
    assert api_student_user.status == int(UserStatus.DISABLED)
    assert api_student_user.is_active is False
    assert api_student_user.auth_token_version == before_version + 1
    assert OperationLog.objects.filter(target_type="user", action=43).count() == 1

    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["data"]["unchanged"] == 1
    assert OperationLog.objects.filter(target_type="user", action=43).count() == 1

    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id], "status": int(UserStatus.ACTIVE)},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["data"]["updated"] == 1
    api_student_user.refresh_from_db()
    assert api_student_user.status == int(UserStatus.ACTIVE)
    assert api_student_user.is_active is True
    assert api_student_user.auth_token_version == before_version + 2

    teacher_version = api_teacher_user.auth_token_version
    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_teacher_user.id], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["data"]["updated"] == 1
    api_teacher_user.refresh_from_db()
    assert api_teacher_user.status == int(UserStatus.DISABLED)
    assert api_teacher_user.is_active is False
    assert api_teacher_user.auth_token_version == teacher_version + 1
    assert OperationLog.objects.filter(target_type="user", target_id=api_teacher_user.id, action=43).exists()

    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_teacher_user.id], "status": int(UserStatus.ACTIVE)},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["data"]["updated"] == 1
    api_teacher_user.refresh_from_db()
    assert api_teacher_user.status == int(UserStatus.ACTIVE)
    assert api_teacher_user.is_active is True
    assert api_teacher_user.auth_token_version == teacher_version + 2


@pytest.mark.django_db
def test_batch_status_partially_rejects_admins_and_missing_accounts(api_client, api_admin_user, api_student_user, api_teacher_user):
    response = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id, api_teacher_user.id, api_admin_user.id, 99999999], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["updated"], data["failed"], data["requested"]) == (2, 2, 4)
    reasons = {row["user_id"]: row.get("reason") for row in data["results"]}
    assert reasons[api_admin_user.id] == "仅允许批量操作学生和导师账号"
    assert reasons[99999999] == "账号不存在"
    api_teacher_user.refresh_from_db()
    assert api_teacher_user.status == int(UserStatus.DISABLED)
    assert api_teacher_user.is_active is False
    api_admin_user.refresh_from_db()
    assert api_admin_user.status == int(UserStatus.ACTIVE)
    assert api_admin_user.is_active is True
    assert User.objects.filter(role=UserRole.ADMIN, status=UserStatus.ACTIVE, is_active=True).count() >= 1


@pytest.mark.django_db
def test_batch_status_requires_admin_and_rejects_duplicate_or_oversized_input(api_client, jwt_client, api_student_user):
    student_client = jwt_client(api_student_user)
    denied = student_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert denied.status_code == 403

    duplicate = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": [api_student_user.id, api_student_user.id], "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert duplicate.status_code == 400

    oversized = api_client.post(
        "/api/v2/users/batch-status",
        {"user_ids": list(range(1, 102)), "status": int(UserStatus.DISABLED)},
        format="json",
    )
    assert oversized.status_code == 400
