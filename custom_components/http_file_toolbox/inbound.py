"""Incoming HTTP requests and their automation responses."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import re
from secrets import compare_digest
from typing import Any
from uuid import uuid4

from aiohttp import hdrs, web
import voluptuous as vol

from homeassistant.const import CONF_METHOD
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .tls import LetsEncryptTLS

CONF_PORT = "port"
CONF_LISTEN_HOST = "listen_host"
DEFAULT_LISTEN_HOST = "127.0.0.1"
DATA_INBOUND = "http_file_toolbox_inbound"

CONF_PATH = "path"
CONF_WAIT_FOR_RESPONSE = "wait_for_response"
CONF_TIMEOUT = "timeout"
CONF_REQUEST_ID = "request_id"
CONF_BODY = "body"
CONF_TOKEN = "token"

HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

PATH_PARAMETER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
Route = tuple[str | None, ...]


def _parse_route(path: str) -> tuple[Route, dict[int, str]]:
    parts = path.split("/")
    segments: list[str | None] = list(parts)
    parameters: dict[int, str] = {}
    for index, segment in enumerate(parts):
        if match := PATH_PARAMETER.fullmatch(segment):
            name = match[1]
            if name in parameters.values():
                raise vol.Invalid("Path parameter names must be unique")
            segments[index] = None
            parameters[index] = name
        elif "{{" in segment or "}}" in segment:
            raise vol.Invalid("Use {{name}} as a complete path segment")
    return tuple(segments), parameters


def _validate_path(path: str) -> str:
    _parse_route(path)
    return path


ENDPOINT_FIELDS = {
    vol.Required(CONF_PATH): vol.All(vol.Match(r"/[^\s?#]*\Z"), _validate_path),
    vol.Optional(CONF_METHOD): vol.In(HTTP_METHODS),
    vol.Optional(CONF_TOKEN): vol.Match(r"(?:[A-Za-z0-9._~+/-]+=*)?\Z"),
    vol.Optional(CONF_WAIT_FOR_RESPONSE, default=True): bool,
    vol.Optional(CONF_TIMEOUT, default=10): vol.All(vol.Coerce(int), vol.Range(min=1)),
}


@dataclass
class Endpoint:
    dispatch: Callable[[dict[str, Any]], None]
    wait_for_response: bool
    timeout: int
    method: str | None
    token: str | None
    parameters: dict[int, str]


class InboundHTTP:
    def __init__(self) -> None:
        self._routes: dict[Route, Endpoint] = {}
        self._pending: dict[str, asyncio.Future[web.Response]] = {}
        self._runner: web.AppRunner | None = None
        self._certificate_task: asyncio.Task[None] | None = None
        self._lifecycle_lock = asyncio.Lock()

    async def async_start(
        self, host: str, port: int, certificate_dir: str | None = None
    ) -> None:
        async with self._lifecycle_lock:
            if self._runner is not None:
                raise OSError("An HTTP listener is already running")

            tls = LetsEncryptTLS(certificate_dir) if certificate_dir else None
            ssl_context = await tls.async_start() if tls else None

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", self._handle)
            runner = web.AppRunner(app, handle_signals=False, handler_cancellation=True)
            await runner.setup()
            try:
                await web.TCPSite(runner, host, port, ssl_context=ssl_context).start()
            except (Exception, asyncio.CancelledError):
                await runner.cleanup()
                raise
            self._runner = runner
            if tls is not None:
                self._certificate_task = asyncio.create_task(tls.async_watch())

    async def async_stop(self) -> None:
        async with self._lifecycle_lock:
            if (task := self._certificate_task) is not None:
                self._certificate_task = None
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

            runner = self._runner
            self._runner = None
            for future in self._pending.values():
                if not future.done():
                    future.set_result(
                        web.Response(status=503, text="HTTP server stopping")
                    )
            if runner is not None:
                await runner.cleanup()

    @callback
    def async_register(
        self, config: dict[str, Any], dispatch: Callable[[dict[str, Any]], None]
    ) -> Callable[[], None]:
        path = config[CONF_PATH]
        route, parameters = _parse_route(path)
        if route in self._routes:
            raise HomeAssistantError(f"HTTP endpoint already registered: {path}")

        endpoint = Endpoint(
            dispatch,
            config[CONF_WAIT_FOR_RESPONSE],
            config[CONF_TIMEOUT],
            config.get(CONF_METHOD),
            config.get(CONF_TOKEN),
            parameters,
        )
        self._routes[route] = endpoint

        @callback
        def unregister() -> None:
            if self._routes.get(route) is endpoint:
                del self._routes[route]

        return unregister

    @callback
    def async_respond(self, request_id: str, body: Any) -> None:
        future = self._pending.get(request_id)
        if future is None or future.done():
            raise HomeAssistantError(f"No HTTP request waiting for response: {request_id}")

        try:
            response = (
                web.Response(text=body)
                if isinstance(body, str)
                else web.json_response(body)
            )
        except (TypeError, ValueError) as err:
            raise HomeAssistantError("Response body must be text or JSON") from err

        future.set_result(response)

    def _match_route(self, segments: tuple[str, ...]) -> Route:
        if segments in self._routes:
            return segments

        matches = (
            route
            for route, endpoint in self._routes.items()
            if endpoint.parameters
            and len(route) == len(segments)
            and all(
                bool(actual) if expected is None else expected == actual
                for expected, actual in zip(route, segments, strict=True)
            )
        )
        return max(
            matches,
            key=lambda route: tuple(segment is not None for segment in route),
            default=segments,
        )

    async def _handle(self, request: web.Request) -> web.Response:
        path = request.path
        segments = tuple(path.split("/"))
        route = self._match_route(segments)
        endpoint = self._routes.get(route)
        if endpoint is None:
            raise web.HTTPNotFound()
        if self._runner is None:
            raise web.HTTPServiceUnavailable()

        if endpoint.token:
            authorization = request.headers.getall(hdrs.AUTHORIZATION, [])
            header = authorization[0] if authorization else ""
            scheme, _, token = header.partition(" ")
            if (
                len(authorization) != 1
                or scheme.lower() != "bearer"
                or not token.isascii()
                or not compare_digest(token.lstrip(" ").encode(), endpoint.token.encode())
            ):
                raise web.HTTPUnauthorized(headers={hdrs.WWW_AUTHENTICATE: "Bearer"})

        if endpoint.method is not None and request.method != endpoint.method:
            raise web.HTTPMethodNotAllowed(request.method, [endpoint.method])

        body = None
        if request.can_read_body:
            try:
                raw_body = await request.text()
                body = raw_body
                if raw_body and (
                    request.content_type == "application/json"
                    or request.content_type.endswith("+json")
                ):
                    body = await request.json()
            except (ValueError, LookupError) as err:
                raise web.HTTPBadRequest(text="Invalid request body") from err

        if self._runner is None:
            raise web.HTTPServiceUnavailable()
        if self._routes.get(self._match_route(segments)) is not endpoint:
            raise web.HTTPNotFound()

        request_id = str(uuid4())
        payload = {
            CONF_REQUEST_ID: request_id,
            CONF_PATH: path,
            "path_params": {
                name: segments[index] for index, name in endpoint.parameters.items()
            },
            CONF_METHOD: request.method,
            "query": {key: request.query.getall(key) for key in request.query.keys()},
            "headers": {
                key: value
                for key, value in request.headers.items()
                if not endpoint.token or key.lower() != hdrs.AUTHORIZATION.lower()
            },
            CONF_BODY: body,
        }
        if not endpoint.wait_for_response:
            endpoint.dispatch(payload)
            return web.Response(status=202)

        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            endpoint.dispatch(payload)
            return await asyncio.wait_for(future, timeout=endpoint.timeout)
        except TimeoutError:
            raise web.HTTPGatewayTimeout(text="Automation response timed out") from None
        finally:
            del self._pending[request_id]


@callback
def async_get_inbound(hass: HomeAssistant) -> InboundHTTP:
    if DATA_INBOUND not in hass.data:
        hass.data[DATA_INBOUND] = InboundHTTP()
    return hass.data[DATA_INBOUND]
