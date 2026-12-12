from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HEADERS,
    CONF_METHOD,
    CONF_TIMEOUT,
    CONF_URL,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .inbound import (
    CONF_BODY,
    CONF_LISTEN_HOST,
    CONF_PORT,
    CONF_REQUEST_ID,
    DEFAULT_LISTEN_HOST,
    async_get_inbound,
)
from .tls import CONF_CERTIFICATE_DIR, CONF_LETS_ENCRYPT, DEFAULT_CERTIFICATE_DIR

CONF_QUERY_PARAMETERS = "query_parameters"

DOMAIN = "http_file_toolbox"
SERVICE_REQUEST = "request"
SERVICE_WRITE_FILE = "write_file"
SERVICE_READ_FILE = "read_file"
SERVICE_RESPOND = "respond"

FILE_FORMAT_TXT = "txt"
FILE_FORMAT_JSON = "json"

_LOGGER = logging.getLogger(__name__)

SERVICE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): cv.string,
        vol.Optional(CONF_METHOD, default="GET"): vol.In(
            ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
        ),
        vol.Optional(CONF_HEADERS, default={}): object,
        vol.Optional(CONF_BODY): object,
        vol.Optional(CONF_QUERY_PARAMETERS, default=""): cv.string,
        vol.Optional(CONF_TIMEOUT, default=10): vol.Coerce(int),
    }
)

WRITE_FILE_SCHEMA = vol.Schema(
    {
        vol.Required("file_path"): cv.string,
        vol.Required("data"): object,
    }
)

READ_FILE_SCHEMA = vol.Schema(
    {
        vol.Required("file_path"): cv.string,
        vol.Optional("format", default=FILE_FORMAT_TXT): vol.In(
            [FILE_FORMAT_TXT, FILE_FORMAT_JSON]
        ),
    }
)


def _coerce_headers(value: Any) -> dict[str, str]:
    if value is None:
        return {}

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as err:
            raise HomeAssistantError("Headers must be a valid JSON object") from err
        if not isinstance(parsed, dict):
            raise HomeAssistantError("Headers must be a JSON object")
        return {str(k): str(v) for k, v in parsed.items()}

    if isinstance(value, Mapping):
        return {str(k): str(v) for k, v in value.items()}

    raise HomeAssistantError("Headers must be a JSON object")


def _coerce_body(value: Any) -> Any:
    if value is None:
        return None

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value

    return value


def _append_query_parameters(url: str, query_parameters: str | None) -> str:
    if query_parameters is None:
        return url

    text = query_parameters.strip()
    if not text:
        return url

    parameters: list[tuple[str, str]] = []
    for line in text.splitlines():
        stripped_line = line.strip()
        if not stripped_line:
            continue
        if stripped_line.startswith("?"):
            stripped_line = stripped_line[1:]
        for key, value in parse_qsl(stripped_line, keep_blank_values=True):
            parameters.append((key, value))

    if not parameters:
        return url

    parts = urlsplit(url)
    existing_parameters = parse_qsl(parts.query, keep_blank_values=True)
    query = urlencode(existing_parameters + parameters, doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _resolve_file_path(hass: HomeAssistant, file_path: str) -> Path:
    path = Path(file_path)
    if path.is_absolute():
        return path
    return Path(hass.config.path(file_path))


def _serialize_data(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return json.dumps(data, ensure_ascii=False, indent=2)


async def _request_http(
    method: str,
    url: str,
    headers: dict[str, str],
    body: Any,
    timeout: int,
) -> dict[str, Any]:
    timeout_config = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(timeout=timeout_config) as session:
        request_kwargs: dict[str, Any] = {"headers": headers}

        if body is not None:
            if method in {"GET", "HEAD"}:
                request_kwargs["data"] = (
                    json.dumps(body) if isinstance(body, (dict, list)) else str(body)
                )
            else:
                request_kwargs["json"] = body

        async with session.request(method, url, **request_kwargs) as response:
            raw_text = await response.text()
            content_type = response.headers.get("Content-Type", "")
            parsed_body: Any

            if "json" in content_type.lower():
                try:
                    parsed_body = json.loads(raw_text)
                except json.JSONDecodeError:
                    parsed_body = raw_text
            else:
                parsed_body = raw_text

            return {
                "status": response.status,
                "headers": dict(response.headers),
                "content_type": content_type,
                "body": parsed_body,
            }


async def async_handle_request(call: ServiceCall) -> dict[str, Any]:
    method = call.data[CONF_METHOD].upper()
    url = _append_query_parameters(
        call.data[CONF_URL], call.data.get(CONF_QUERY_PARAMETERS)
    )
    headers = _coerce_headers(call.data.get(CONF_HEADERS, {}))
    body = _coerce_body(call.data.get(CONF_BODY))
    timeout = call.data.get(CONF_TIMEOUT, 10)

    try:
        return await _request_http(method, url, headers, body, timeout)
    except asyncio.TimeoutError:
        return {
            "status": 500,
            "headers": {},
            "content_type": "text/plain",
            "body": f"Request timeout after {timeout} seconds",
        }
    except aiohttp.ClientError as err:
        return {
            "status": 500,
            "headers": {},
            "content_type": "text/plain",
            "body": f"HTTP request failed: {err}",
        }


async def async_handle_write_file(call: ServiceCall) -> dict[str, Any]:
    file_path = call.data["file_path"]
    data = call.data["data"]
    path = _resolve_file_path(call.hass, file_path)
    existed = path.exists()

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_serialize_data(data), encoding="utf-8")
    except OSError as err:
        raise HomeAssistantError(f"Unable to write file {path}: {err}") from err

    return {"path": str(path), "created": not existed, "updated": existed}


async def async_handle_read_file(call: ServiceCall) -> dict[str, Any]:
    file_path = call.data["file_path"]
    output_format = call.data["format"]
    path = _resolve_file_path(call.hass, file_path)

    try:
        raw_data = path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise HomeAssistantError(f"File not found: {path}") from err
    except OSError as err:
        raise HomeAssistantError(f"Unable to read file {path}: {err}") from err

    if output_format == FILE_FORMAT_JSON:
        try:
            data: Any = json.loads(raw_data)
        except json.JSONDecodeError as err:
            raise HomeAssistantError(f"File {path} does not contain valid JSON") from err
    else:
        data = raw_data

    return {"path": str(path), "format": output_format, "data": data}


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    if not hass.services.has_service(DOMAIN, SERVICE_REQUEST):
        hass.services.async_register(
            DOMAIN,
            SERVICE_REQUEST,
            async_handle_request,
            schema=SERVICE_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_WRITE_FILE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_WRITE_FILE,
            async_handle_write_file,
            schema=WRITE_FILE_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_READ_FILE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_READ_FILE,
            async_handle_read_file,
            schema=READ_FILE_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_RESPOND):
        @callback
        def async_handle_respond(call: ServiceCall) -> None:
            async_get_inbound(hass).async_respond(
                call.data[CONF_REQUEST_ID], call.data[CONF_BODY]
            )

        hass.services.async_register(
            DOMAIN,
            SERVICE_RESPOND,
            async_handle_respond,
            schema=vol.Schema(
                {vol.Required(CONF_REQUEST_ID): cv.string, vol.Required(CONF_BODY): object}
            ),
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    settings = entry.options or entry.data
    port = settings.get(CONF_PORT)
    if port is not None:
        inbound = async_get_inbound(hass)
        host = settings.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST)
        certificate_dir = None
        if settings.get(CONF_LETS_ENCRYPT):
            certificate_dir = settings.get(CONF_CERTIFICATE_DIR) or DEFAULT_CERTIFICATE_DIR
        try:
            await inbound.async_start(host, port, certificate_dir)
            entry.runtime_data = inbound
        except OSError as err:
            if certificate_dir is not None:
                raise ConfigEntryNotReady(
                    f"Unable to start HTTPS on {host}:{port}: {err}"
                ) from err
            raise ConfigEntryError(f"Unable to listen on {host}:{port}: {err}") from err

        async def async_stop_server(event: Event) -> None:
            await inbound.async_stop()

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_stop_server)
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if (inbound := getattr(entry, "runtime_data", None)) is not None:
        await inbound.async_stop()
        entry.runtime_data = None
    return True
