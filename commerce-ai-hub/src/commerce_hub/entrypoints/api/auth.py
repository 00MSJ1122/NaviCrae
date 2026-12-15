import hmac
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from commerce_hub.foundation.errors import HubError

COOKIE = "hub_session"


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=512, repr=False)


def require_origin(request, settings):
    if request.headers.get("origin") != settings.allowed_origin:
        raise HubError("ORIGIN_DENIED", 403)


def require_session(request, auth, settings, write=False):
    token = request.cookies.get(COOKIE, "")
    scope, csrf = auth.resolve_session(token)
    if write:
        require_origin(request, settings)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), csrf):
            raise HubError("CSRF_DENIED", 403)
    return scope


def error_response(e):
    return JSONResponse({"error": {"code": e.code, **e.details}}, status_code=e.status)


def build_auth_router(auth, settings):
    router = APIRouter()

    @router.post("/auth/login")
    def login(body: LoginInput, request: Request):
        try:
            require_origin(request, settings)
            result = auth.login(body.username, body.password)
            response = JSONResponse({"identity": result.scope.to_wire(), "csrfToken": result.csrf_token})
            response.set_cookie(
                COOKIE,
                result.token,
                max_age=7200,
                httponly=True,
                samesite="lax",
                secure=settings.cookie_secure,
            )
            response.headers["Cache-Control"] = "no-store"
            return response
        except HubError as e:
            return error_response(e)

    @router.get("/auth/session")
    def session(request: Request):
        try:
            scope, csrf = auth.resolve_session(request.cookies.get(COOKIE, ""))
            return JSONResponse(
                {"identity": scope.to_wire(), "csrfToken": csrf}, headers={"Cache-Control": "no-store"}
            )
        except HubError as e:
            return error_response(e)

    @router.post("/auth/logout")
    def logout(request: Request):
        try:
            require_session(request, auth, settings, write=True)
            auth.logout(request.cookies.get(COOKIE, ""))
            response = JSONResponse({"loggedOut": True})
            response.delete_cookie(COOKIE)
            return response
        except HubError as e:
            return error_response(e)

    return router
