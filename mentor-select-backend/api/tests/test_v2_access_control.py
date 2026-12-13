"""Regression tests for V2 object scope and fail-closed role handling."""

from datetime import timedelta

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.applications.models import Application
from apps.common.enums import ApplicationRound, UserRole
from apps.students.models import StudentProfile
from apps.users.models import User


def _auth_client(user):
    from rest_framework_simplejwt.tokens import RefreshToken

    client = APIClient()
    token = RefreshToken.for_user(user)
    token["role"] = user.role
    token["auth_version"] = user.auth_token_version
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.mark.django_db
def test_v2_user_detail_requires_auth_and_enforces_role_scope(
    anonymous_client, api_student_user, api_teacher_user, api_admin_user
):
    student_client = _auth_client(api_student_user)
    teacher_client = _auth_client(api_teacher_user)
    admin_client = _auth_client(api_admin_user)

    assert anonymous_client.get(f"/api/v2/users/{api_student_user.id}").status_code == 401
    assert student_client.get(f"/api/v2/users/{api_student_user.id}").status_code == 200
    assert student_client.get(f"/api/v2/users/{api_teacher_user.id}").status_code == 403
    assert teacher_client.get(f"/api/v2/users/{api_student_user.id}").status_code == 403
    assert admin_client.get(f"/api/v2/users/{api_student_user.id}").status_code == 200


@pytest.mark.django_db
def test_v2_user_detail_denies_unknown_role(api_student_user):
    unknown = User.objects.create_user(
        username="unknown_detail_role", password="ValidPass123", role=99, status=1
    )
    response = _auth_client(unknown).get(f"/api/v2/users/{api_student_user.id}")
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("prefix", ["/api/v1", "/api/v2"])
def test_application_and_student_profile_lists_fail_closed_for_unknown_role(
    prefix, api_student_user, api_student_profile, api_teacher_user, api_teacher_profile
):
    from apps.academic_year.models import AcademicYear

    year = AcademicYear.objects.create(
        name="2040-2041", start_year=2040, end_year=2041, status=1
    )
    Application.objects.create(
        academic_year=year,
        student=api_student_profile,
        teacher=api_teacher_profile,
        round=ApplicationRound.FIRST_ROUND.value,
    )
    unknown = User.objects.create_user(
        username="unknown_list_role", password="ValidPass123", role=99, status=1
    )
    client = _auth_client(unknown)

    applications = client.get(f"{prefix}/applications/")
    assert applications.status_code == 200
    assert applications.json()["data"]["total"] == 0
    assert applications.json()["data"]["list"] == []

    profile_path = (
        f"{prefix}/students/list"
        if prefix == "/api/v2"
        else f"{prefix}/students/profiles/"
    )
    profiles = client.get(profile_path)
    assert profiles.status_code == 200
    assert profiles.json()["data"]["total"] == 0
    assert profiles.json()["data"]["list"] == []


@pytest.mark.django_db
def test_students_cannot_change_own_password_via_v2_auth(api_student_user):
    client = _auth_client(api_student_user)
    response = client.post(
        "/api/v2/auth/change-password/",
        {"old_password": "Student12345", "new_password": "NewPass456!"},
        format="json",
    )
    assert response.status_code == 403
    api_student_user.refresh_from_db()
    assert api_student_user.check_password("Student12345")

    account_api_response = client.put(
        f"/api/v2/users/{api_student_user.id}/change_password",
        {"old_password": "Student12345", "new_password": "NewPass456!"},
        format="json",
    )
    assert account_api_response.status_code == 403

    reset_api_response = client.put(
        f"/api/v2/users/{api_student_user.id}/reset_password",
        {"new_password": "NewPass456!"},
        format="json",
    )
    assert reset_api_response.status_code == 403


@pytest.mark.django_db
def test_students_cannot_change_own_password_via_v1_auth(api_student_user):
    client = _auth_client(api_student_user)
    response = client.post(
        "/api/v1/auth/change-password/",
        {"old_password": "Student12345", "new_password": "NewPass456!"},
        format="json",
    )
    assert response.status_code == 403
    api_student_user.refresh_from_db()
    assert api_student_user.check_password("Student12345")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "method,path,payload",
    [
        (
            "post",
            "/api/v1/auth/change-password/",
            {"old_password": "ValidPass123", "new_password": "OtherValidPass123"},
        ),
        (
            "put",
            "/api/v2/users/{user_id}/change_password",
            {"old_password": "ValidPass123", "new_password": "OtherValidPass123"},
        ),
    ],
)
def test_unknown_role_cannot_change_own_password(method, path, payload):
    unknown = User.objects.create_user(
        username="unknown_password_role", password="ValidPass123", role=99, status=1
    )
    client = _auth_client(unknown)
    response = getattr(client, method)(
        path.format(user_id=unknown.id), payload, format="json"
    )
    assert response.status_code == 403
    unknown.refresh_from_db()
    assert unknown.check_password("ValidPass123")


@pytest.mark.django_db
def test_unknown_role_cannot_list_teacher_profiles(api_teacher_profile):
    unknown = User.objects.create_user(
        username="unknown_teacher_profile_role",
        password="ValidPass123",
        role=99,
        status=1,
    )
    response = _auth_client(unknown).get("/api/v2/teachers/profiles/")
    assert response.status_code == 403


@pytest.mark.django_db
def test_unknown_role_cannot_read_teacher_directory(academic_year):
    unknown = User.objects.create_user(
        username="unknown_teacher_directory_role",
        password="ValidPass123",
        role=99,
        status=1,
    )
    response = _auth_client(unknown).get(
        "/api/v2/teachers/profiles/directory/",
        {"academic_year": academic_year.id},
    )
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/v2/teachers/quotas/", "/api/v2/teachers/quotas/1/"])
def test_unknown_role_cannot_read_teacher_quota_aggregates(path):
    unknown = User.objects.create_user(
        username="unknown_quota_role", password="ValidPass123", role=99, status=1
    )
    response = _auth_client(unknown).get(path)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/api/v2/teachers/list",
        "/api/v2/teachers/1",
        "/api/v2/teachers/by_user/1",
        "/api/v2/teachers/by_number/T0001",
        "/api/v2/academic-years/",
        "/api/v2/announcements/",
        "/api/v2/system/states/",
        "/api/v2/system/schedules/",
        "/api/v2/system/histories/",
    ],
)
def test_unknown_role_cannot_read_authenticated_directories(path):
    unknown = User.objects.create_user(
        username="unknown_directory_role", password="ValidPass123", role=99, status=1
    )
    response = _auth_client(unknown).get(path)
    assert response.status_code == 403


@pytest.mark.django_db
def test_unknown_role_cannot_change_phone_even_with_student_profile():
    unknown = User.objects.create_user(
        username="unknown_phone_role", password="ValidPass123", role=99, status=1
    )
    profile = StudentProfile.objects.create(
        user=unknown,
        student_number="UNKNOWN-001",
        name="Unknown Role",
        major="Test",
        class_name="Test Class",
    )
    response = _auth_client(unknown).put(
        f"/api/v2/students/{profile.pk}/phone",
        {"phone": "13800138000"},
        format="json",
    )
    assert response.status_code == 403
    profile.refresh_from_db()
    assert profile.phone in (None, "")


@pytest.mark.django_db
def test_v2_auth_login_me_refresh_and_logout_contract(api_student_user):
    anonymous = APIClient()
    login = anonymous.post(
        "/api/v2/auth/login/",
        {"username": api_student_user.username, "password": "Student12345"},
        format="json",
    )
    assert login.status_code == 200
    tokens = login.json()["data"]
    assert tokens["access"] and tokens["refresh"]

    authenticated = APIClient()
    authenticated.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    me = authenticated.get("/api/v2/auth/me/")
    assert me.status_code == 200
    assert me.json()["data"]["id"] == api_student_user.id

    other_user = User.objects.create_user(
        username="other_logout_user", password="ValidPass123", role=UserRole.TEACHER.value
    )
    other_token_response = anonymous.post(
        "/api/v2/auth/login/",
        {"username": other_user.username, "password": "ValidPass123"},
        format="json",
    )
    other_refresh = other_token_response.json()["data"]["refresh"]
    other_access = other_token_response.json()["data"]["access"]
    cross_account_logout = authenticated.post(
        "/api/v2/auth/logout/", {"refresh": other_refresh}, format="json"
    )
    assert cross_account_logout.status_code == 403
    assert anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": other_refresh}, format="json"
    ).status_code == 200

    refresh = anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": tokens["refresh"]}, format="json"
    )
    assert refresh.status_code == 200
    rotated = refresh.json()["data"]["refresh"]
    stale_refresh = anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": tokens["refresh"]}, format="json"
    )
    assert stale_refresh.status_code == 401

    logout_client = APIClient()
    logout_client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    logout = logout_client.post("/api/v2/auth/logout/", {"refresh": rotated}, format="json")
    assert logout.status_code == 200
    # The access token used for the logout request must be revoked immediately,
    # not remain usable until its exp claim.
    assert anonymous.get(
        "/api/v2/auth/me/",
        HTTP_AUTHORIZATION=f"Bearer {tokens['access']}",
    ).status_code == 401
    assert logout_client.post(
        "/api/v2/auth/logout/", {"refresh": rotated}, format="json"
    ).status_code == 401
    assert anonymous.get(
        "/api/v2/auth/me/",
        HTTP_AUTHORIZATION=f"Bearer {other_access}",
    ).status_code == 200
    after_logout = anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": rotated}, format="json"
    )
    assert after_logout.status_code == 401

    invalid = anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": "invalid"}, format="json"
    )
    assert invalid.status_code == 401


@pytest.mark.django_db
def test_v2_password_change_invalidates_access_and_refresh_tokens(api_teacher_user):
    anonymous = APIClient()
    login = anonymous.post(
        "/api/v2/auth/login/",
        {"username": api_teacher_user.username, "password": "Teacher12345"},
        format="json",
    )
    assert login.status_code == 200
    tokens = login.json()["data"]
    actor = APIClient()
    actor.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    changed = actor.post(
        "/api/v2/auth/change-password/",
        {"old_password": "Teacher12345", "new_password": "Changed12345"},
        format="json",
    )
    assert changed.status_code == 200
    assert anonymous.get(
        "/api/v2/auth/me/", HTTP_AUTHORIZATION=f"Bearer {tokens['access']}"
    ).status_code == 401
    assert anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": tokens["refresh"]}, format="json"
    ).status_code == 401


@pytest.mark.django_db
def test_v2_disable_then_enable_does_not_revive_old_tokens(
    api_student_user, api_admin_user
):
    anonymous = APIClient()
    login = anonymous.post(
        "/api/v2/auth/login/",
        {"username": api_student_user.username, "password": "Student12345"},
        format="json",
    )
    assert login.status_code == 200
    old_tokens = login.json()["data"]

    admin = APIClient()
    admin.force_authenticate(user=api_admin_user)
    assert admin.put(f"/api/v2/users/{api_student_user.id}/disable").status_code == 200
    assert admin.put(f"/api/v2/users/{api_student_user.id}/enable").status_code == 200

    assert anonymous.get(
        "/api/v2/auth/me/", HTTP_AUTHORIZATION=f"Bearer {old_tokens['access']}"
    ).status_code == 401
    assert anonymous.post(
        "/api/v2/auth/refresh/", {"refresh": old_tokens["refresh"]}, format="json"
    ).status_code == 401


@pytest.mark.django_db
def test_v2_auth_rejects_missing_forged_and_expired_access_tokens(api_student_user):
    anonymous = APIClient()
    assert anonymous.get("/api/v2/auth/me/").status_code == 401
    assert anonymous.get(
        "/api/v2/auth/me/", HTTP_AUTHORIZATION="Bearer not-a-jwt"
    ).status_code == 401

    legacy = RefreshToken.for_user(api_student_user).access_token
    assert anonymous.get(
        "/api/v2/auth/me/", HTTP_AUTHORIZATION=f"Bearer {legacy}"
    ).status_code == 401
    assert anonymous.post(
        "/api/v2/auth/refresh/",
        {"refresh": str(RefreshToken.for_user(api_student_user))},
        format="json",
    ).status_code == 401

    expired_refresh = RefreshToken.for_user(api_student_user)
    expired_refresh["auth_version"] = api_student_user.auth_token_version
    expired = expired_refresh.access_token
    expired.set_exp(lifetime=timedelta(seconds=-1))
    assert anonymous.get(
        "/api/v2/auth/me/", HTTP_AUTHORIZATION=f"Bearer {expired}"
    ).status_code == 401
