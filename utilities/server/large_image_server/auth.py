"""JWT Authentication middleware for Large Image Server.

Provides optional JWT authentication that can be enabled via configuration.
When enabled, all tile-serving endpoints require a valid JWT token.

Per SRS SYS-IMS-036: JWT authentication middleware for access control.
"""

from collections.abc import Callable, Coroutine, Iterable
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# Optional jwt import - only required if JWT is enabled
try:
    import jwt

    JWT_AVAILABLE = True
except ImportError:
    JWT_AVAILABLE = False
    jwt = None  # type: ignore[assignment]


class OptionalJWTBearer(HTTPBearer):
    """JWT Bearer authentication that can be optionally enforced.

    When JWT is disabled in settings, this returns None and allows access.
    When enabled, it validates the Bearer token and returns the decoded payload.
    """

    def __init__(self, auto_error: bool = False):
        """Initialize with auto_error=False to allow optional auth."""
        super().__init__(auto_error=auto_error)

    async def __call__(self, request: Request) -> dict | None:
        """Extract and validate JWT token from request.

        Returns:
            Decoded JWT payload if valid, None if JWT is disabled.

        Raises:
            HTTPException: If JWT is enabled but token is invalid/missing.
        """
        from .config import get_settings

        settings = get_settings()

        # If JWT is not enabled, allow all requests
        if not settings.jwt_enabled:
            return None

        # JWT is enabled but library not available
        if not JWT_AVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='JWT authentication is enabled but PyJWT is not installed. '
                'Install with: pip install PyJWT',
            )

        # Get credentials from Authorization header
        credentials: HTTPAuthorizationCredentials | None = await super().__call__(request)

        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail='Authorization header missing',
                headers={'WWW-Authenticate': 'Bearer'},
            )

        # Validate the token
        return verify_jwt_token(
            credentials.credentials,
            settings.jwt_secret,
            settings.jwt_algorithm,
            settings.jwt_audience,
            settings.jwt_issuer,
        )


def verify_jwt_token(
    token: str,
    secret: str | None,
    algorithm: str = 'HS256',
    audience: str | None = None,
    issuer: str | None = None,
) -> dict:
    """Verify a JWT token and return the decoded payload.

    Args:
        token: The JWT token string to verify.
        secret: The secret key for HS* algorithms or public key for RS* algorithms.
        algorithm: The algorithm used to sign the token.
        audience: Expected audience claim (optional).
        issuer: Expected issuer claim (optional).

    Returns:
        Decoded JWT payload as a dictionary.

    Raises:
        HTTPException: If token is invalid, expired, or verification fails.
    """
    if not JWT_AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='PyJWT library is not installed',
        )

    if not secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='JWT secret is not configured',
        )

    try:
        # Build decode options
        options = {}
        decode_kwargs: dict = {
            'algorithms': [algorithm],
        }

        if audience:
            decode_kwargs['audience'] = audience
        else:
            options['verify_aud'] = False

        if issuer:
            decode_kwargs['issuer'] = issuer

        if options:
            decode_kwargs['options'] = options

        # Decode and verify the token
        payload = jwt.decode(token, secret, **decode_kwargs)
        return payload

    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail='Token has expired',
            headers={'WWW-Authenticate': 'Bearer'},
        )
    except jwt.InvalidAudienceError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail='Invalid token audience',
            headers={'WWW-Authenticate': 'Bearer'},
        )
    except jwt.InvalidIssuerError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail='Invalid token issuer',
            headers={'WWW-Authenticate': 'Bearer'},
        )
    except jwt.InvalidTokenError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f'Invalid token: {e!s}',
            headers={'WWW-Authenticate': 'Bearer'},
        )


# Dependency for routes that require authentication
jwt_bearer = OptionalJWTBearer()

# Type alias for use in route dependencies
JWTPayload = Annotated[dict | None, Depends(jwt_bearer)]


def get_current_user(payload: JWTPayload) -> dict | None:
    """Extract current user information from JWT payload.

    This is a convenience dependency that can be used in routes
    to get the authenticated user's information.

    Args:
        payload: The decoded JWT payload from the bearer token.

    Returns:
        The user information from the JWT payload, or None if JWT is disabled.
    """
    return payload


# Dependency for getting current user
CurrentUser = Annotated[dict | None, Depends(get_current_user)]


# How the administrative routes answer a caller they refuse (for the API docs).
ADMIN_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {'description': 'JWT is enabled and the token is missing, expired or invalid'},
    403: {'description': 'The token is valid but names no administrator role'},
}


def token_grants_admin(payload: dict | None, claim: str, admin_roles: Iterable[str]) -> bool:
    """Whether a decoded token names one of the administrator roles.

    The claim holds a list of role names (as tokens from Starling do) or one
    string of names separated by spaces or commas.
    """
    granted = (payload or {}).get(claim)
    if isinstance(granted, str):
        granted = granted.replace(',', ' ').split()
    if not isinstance(granted, (list, tuple, set, frozenset)):
        return False
    return bool({str(role) for role in granted} & set(admin_roles))


async def require_admin(request: Request) -> dict | None:
    """Check a request to an administrative route (/cache, /admin/ingest).

    These routes change the server or its data: they clear the cache of open
    slides, list file paths, write slide files and insert database records.

    - JWT disabled: no check, as for every other route.
    - JWT enabled: the request needs a valid token (401 otherwise) whose roles
      claim names an administrator role (403 otherwise). A token that lets a
      reader view slides is not enough.

    The result is the decoded token, or None when JWT is disabled.
    """
    from .config import get_settings

    # None when JWT is disabled; raises 401 for a missing or invalid token.
    payload = await jwt_bearer(request)
    settings = get_settings()
    if not settings.jwt_enabled:
        return None
    if not token_grants_admin(payload, settings.jwt_admin_claim, settings.jwt_admin_roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='This route needs a token with an administrator role',
        )
    return payload


class AdminRoute(APIRoute):
    """A route that runs require_admin before anything else.

    A FastAPI dependency runs after the request body has been read and parsed.
    On the upload routes that would mean receiving a whole slide file from a
    caller who is then refused. This check runs before the body is read.

    Use it as the route_class of a router: APIRouter(route_class=AdminRoute).
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the route's handler with the administrator check."""
        handler = super().get_route_handler()

        async def checked(request: Request) -> Response:
            await require_admin(request)
            return await handler(request)

        return checked
