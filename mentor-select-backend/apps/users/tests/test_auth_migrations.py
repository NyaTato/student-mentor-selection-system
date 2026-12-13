"""Compatibility checks for introducing per-user JWT revocation versions."""

import pytest
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import RefreshToken

from apps.users.authentication import VersionedJWTAuthentication
from apps.users.models import User
from apps.users.services import AuthService


@pytest.mark.django_db(transaction=True)
def test_auth_version_migration_keeps_existing_users_and_rejects_legacy_tokens():
    target = ("users", "0003_alter_user_managers")
    latest = ("users", "0004_user_auth_token_version")
    executor = MigrationExecutor(connection)
    executor.migrate([target])

    try:
        # The migration has a no-drop reverse by design. Remove the field in
        # this disposable test schema to model a genuine pre-upgrade DB.
        with connection.cursor() as cursor:
            columns_after_reverse = {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, User._meta.db_table
                )
            }
        assert "auth_token_version" in columns_after_reverse
        if "auth_token_version" in columns_after_reverse:
            with connection.schema_editor() as schema_editor:
                schema_editor.remove_field(
                    User,
                    User._meta.get_field("auth_token_version"),
                )

        old_apps = MigrationExecutor(connection).loader.project_state([target]).apps
        OldUser = old_apps.get_model("users", "User")
        old_user = OldUser.objects.create(
            username="pre_migration_auth_user",
            password=make_password("ValidPass123"),
            role=1,
            status=1,
            is_active=True,
        )
        # Model historical migrations before the claim was introduced; avoid
        # creating an OutstandingToken against a historical model class.
        legacy_refresh = RefreshToken()
        legacy_refresh["user_id"] = old_user.pk
        legacy_refresh["role"] = old_user.role
        legacy_access = str(legacy_refresh.access_token)

        MigrationExecutor(connection).migrate([latest])

        upgraded_user = User.objects.get(pk=old_user.pk)
        assert upgraded_user.auth_token_version == 1
        authentication = VersionedJWTAuthentication()
        validated_legacy_access = authentication.get_validated_token(legacy_access)
        # The baseline SimpleJWT authenticator accepts it, proving code-only
        # rollback would bypass the revocation-version check.
        assert JWTAuthentication().get_user(validated_legacy_access).pk == old_user.pk
        with pytest.raises(AuthenticationFailed):
            authentication.get_user(validated_legacy_access)

        login = AuthService.login(
            username="pre_migration_auth_user",
            password="ValidPass123",
        )
        assert login["access"] and login["refresh"]
        refreshed = AuthService.refresh_token(login["refresh"])
        assert refreshed["access"] and refreshed["refresh"]

        # Unapply the migration record while preserving its DDL (the intended
        # rollback behavior), then reapply to model a crash after MySQL ALTER
        # TABLE completed but before Django recorded the migration.
        MigrationExecutor(connection).migrate([target])
        with connection.cursor() as cursor:
            columns_after_unapply = {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, User._meta.db_table
                )
            }
        assert "auth_token_version" in columns_after_unapply

        MigrationExecutor(connection).migrate([latest])
        upgraded_user.refresh_from_db()
        assert upgraded_user.auth_token_version == 1
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
