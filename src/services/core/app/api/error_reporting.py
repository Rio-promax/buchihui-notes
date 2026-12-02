"""Safe error references for unexpected local API failures."""

from __future__ import annotations

import logging
import os
import re
from time import monotonic
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.logging_config import new_error_ref, redact_log_text, request_ref_context
from app.meta import APP_VERSION


logger = logging.getLogger("app.api.errors")


class ClientDiagnosticEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["action", "request", "error", "rejection"]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    page: str = Field(default="unknown", pattern=r"^[a-z-]{1,40}$")
    action: str = Field(default="unknown", pattern=r"^[a-z0-9-]{1,100}$")
    request_id: str = Field(default="-", pattern=r"^(?:-|E-\d{4}-[A-F0-9]{8})$")
    status: int = Field(default=0, ge=0, le=599)
    elapsed_ms: int = Field(default=0, ge=0, le=86400000)
    error_type: str = Field(default="unknown", pattern=r"^[A-Za-z0-9_.]{1,100}$")
    line: int = Field(default=0, ge=0, le=1000000)
    source: Literal["app.js", "index.html", "unknown"] = "unknown"
    frames: list[Annotated[str, Field(pattern=r"^app\.js:\d{1,7}:\d{1,7}$")]] = Field(default_factory=list, max_length=20)


def _capture_sentry_exception(error: Exception, *, error_ref: str, route: str) -> None:
    try:
        import sentry_sdk
    except ImportError:
        return
    if not sentry_sdk.is_initialized():
        return
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("error_ref", error_ref)
        scope.set_tag("route", route)
        sentry_sdk.capture_exception(error)


def _capture_sentry_client_event(event: ClientDiagnosticEvent) -> None:
    if event.kind not in ("error", "rejection"):
        return
    try:
        import sentry_sdk
    except ImportError:
        return
    if not sentry_sdk.is_initialized():
        return
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("page", event.page)
        scope.set_tag("action", event.action)
        scope.set_tag("request_id", event.request_id)
        scope.set_tag("source", event.source)
        scope.set_extra("line", event.line)
        scope.set_extra("frames", event.frames)
        sentry_sdk.capture_message(
            f"client_{event.kind}: {event.page}/{event.action} ({event.error_type})",
            level="error",
        )


def install_client_diagnostics(app: FastAPI) -> None:
    @app.post("/api/v1/diagnostics/events", status_code=204)
    def record_client_event(event: ClientDiagnosticEvent):
        logger.info("client_event %s", event.model_dump_json())
        _capture_sentry_client_event(event)


def install_error_reporting(app: FastAPI) -> None:
    @app.middleware("http")
    async def attach_request_ref(request: Request, call_next):
        request_ref = new_error_ref()
        request.state.request_ref = request_ref
        operation_id = request.headers.get("X-Operation-Id", "")
        operation_id = operation_id if re.fullmatch(r"[a-f0-9]{32}", operation_id) else "-"
        started = monotonic()
        status = 500
        token = request_ref_context.set(request_ref)
        try:
            response = await call_next(request)
            response.headers["X-Request-Id"] = request_ref
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unknown")
            if route != "/api/v1/diagnostics/events":
                logger.info("request ref=%s op=%s method=%s route=%s status=%s elapsed_ms=%s", request_ref, operation_id, request.method, route, status, int((monotonic() - started) * 1000))
            request_ref_context.reset(token)

    @app.exception_handler(Exception)
    async def report_unexpected_error(request: Request, error: Exception) -> JSONResponse:
        error_ref = getattr(request.state, "request_ref", None) or new_error_ref()
        token = request_ref_context.set(error_ref)
        route = request.scope.get("route")
        route_template = getattr(route, "path", "unknown")
        try:
            logger.error(
                "request failed ref=%s method=%s route=%s",
                error_ref,
                request.method,
                route_template,
                exc_info=(type(error), error, error.__traceback__),
            )
            _capture_sentry_exception(error, error_ref=error_ref, route=route_template)
        finally:
            request_ref_context.reset(token)
        return JSONResponse(
            status_code=500,
            content={"detail": "internal_error", "error_ref": error_ref},
            headers={"X-Error-Ref": error_ref, "X-Request-Id": error_ref},
        )


def _sanitize_sentry_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strip PII, headers, cookies, and sensitive text from Sentry events."""

    event.pop("user", None)
    request_data = event.get("request")
    if isinstance(request_data, dict):
        request_data.pop("headers", None)
        request_data.pop("cookies", None)
        request_data.pop("data", None)
        if "url" in request_data:
            request_data["url"] = redact_log_text(request_data["url"])

    if isinstance(event.get("message"), str):
        event["message"] = redact_log_text(event["message"])

    logentry = event.get("logentry")
    if isinstance(logentry, dict) and isinstance(logentry.get("message"), str):
        logentry["message"] = redact_log_text(logentry["message"])

    exception = event.get("exception")
    if isinstance(exception, dict):
        for exc_value in exception.get("values") or []:
            if isinstance(exc_value, dict) and isinstance(exc_value.get("value"), str):
                exc_value["value"] = redact_log_text(exc_value["value"])

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict):
        for crumb in breadcrumbs.get("values") or []:
            if isinstance(crumb, dict) and isinstance(crumb.get("message"), str):
                crumb["message"] = redact_log_text(crumb["message"])

    return event


def install_sentry_reporting() -> bool:
    """Initialize Sentry crash reporting only when a DSN is explicitly configured."""

    dsn = (os.getenv("PRODUCT_SENTRY_DSN") or os.getenv("SENTRY_DSN") or "").strip()
    if not dsn:
        return False

    try:
        import sentry_sdk
    except ImportError:
        logger.warning("sentry DSN is configured but sentry-sdk is not installed")
        return False

    environment = (os.getenv("PRODUCT_SENTRY_ENV") or "local").strip() or "local"
    sentry_sdk.init(
        dsn=dsn,
        release=f"multisource-knowledge@{APP_VERSION}",
        environment=environment,
        send_default_pii=False,
        traces_sample_rate=0.0,
        before_send=_sanitize_sentry_event,
    )
    logger.info("sentry reporting enabled env=%s", environment)
    return True
