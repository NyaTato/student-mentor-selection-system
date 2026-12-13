"""JWT authentication with per-user session revocation."""

from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.common.enums import UserStatus

AUTH_VERSION_CLAIM = "auth_version"


class VersionedJWTAuthentication(JWTAuthentication):
    """Reject tokens issued before the user's current authentication version."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        token_version = validated_token.get(AUTH_VERSION_CLAIM)
        if token_version is None or token_version != user.auth_token_version:
            raise AuthenticationFailed("Token has been revoked", code="token_revoked")
        if user.status != UserStatus.ACTIVE.value:
            raise AuthenticationFailed("User is inactive", code="user_inactive")
        return user
