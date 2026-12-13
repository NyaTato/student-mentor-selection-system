"""Tests for versioned JWT authentication fail-closed behavior."""

import pytest
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext
from rest_framework_simplejwt.tokens import RefreshToken

from apps.common.enums import UserRole
from apps.users.authentication import VersionedJWTAuthentication
from apps.users.models import User


@pytest.mark.django_db
def test_user_database_lookup_failure_does_not_fall_back_to_token_only_auth(
    monkeypatch,
):
    user = User.objects.create_user(
        username="auth_db_failure_student",
        password="ValidPass123",
        role=UserRole.STUDENT.value,
    )
    refresh = RefreshToken.for_user(user)
    refresh["auth_version"] = user.auth_token_version
    authentication = VersionedJWTAuthentication()

    def database_unavailable(**kwargs):
        raise OperationalError("isolated database unavailable")

    monkeypatch.setattr(authentication.user_model.objects, "get", database_unavailable)
    with pytest.raises(OperationalError):
        authentication.get_user(refresh.access_token)


@pytest.mark.django_db
def test_token_version_check_reuses_the_authenticated_user_query(db):
    user = User.objects.create_user(
        username="auth_query_count_student",
        password="ValidPass123",
        role=UserRole.STUDENT.value,
    )
    refresh = RefreshToken.for_user(user)
    refresh["auth_version"] = user.auth_token_version

    with CaptureQueriesContext(connection) as queries:
        authenticated = VersionedJWTAuthentication().get_user(refresh.access_token)

    assert authenticated.pk == user.pk
    assert len(queries) == 1
