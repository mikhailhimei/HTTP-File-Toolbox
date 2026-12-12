"""Load and refresh certificates managed by Let's Encrypt."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import ssl

CONF_LETS_ENCRYPT = "lets_encrypt"
CONF_CERTIFICATE_DIR = "certificate_dir"
DEFAULT_CERTIFICATE_DIR = "/ssl"
CERTIFICATE_CHECK_INTERVAL = 60

_LOGGER = logging.getLogger(__name__)


class LetsEncryptTLS:
    def __init__(self, directory: str) -> None:
        path = Path(directory)
        self._certificate = path / "fullchain.pem"
        self._key = path / "privkey.pem"
        self._fingerprint = None

    def _file_fingerprint(self):
        return tuple(
            (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            for stat in (self._certificate.stat(), self._key.stat())
        )

    def _load_if_changed(self) -> ssl.SSLContext | None:
        fingerprint = self._file_fingerprint()
        if fingerprint == self._fingerprint:
            return None

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self._certificate, self._key)
        if fingerprint != self._file_fingerprint():
            raise OSError("Certificate files changed while loading")
        self._fingerprint = fingerprint
        return context

    async def async_start(self) -> ssl.SSLContext:
        context = await asyncio.to_thread(self._load_if_changed)
        assert context is not None
        self._current_context = context

        def select_certificate(connection, server_name, initial_context):
            connection.context = self._current_context

        context.sni_callback = select_certificate
        return context

    async def async_watch(self) -> None:
        last_error = None
        while True:
            await asyncio.sleep(CERTIFICATE_CHECK_INTERVAL)
            try:
                context = await asyncio.to_thread(self._load_if_changed)
            except OSError as err:
                if str(err) != last_error:
                    _LOGGER.warning("Unable to reload TLS certificate: %s", err)
                    last_error = str(err)
                continue

            last_error = None
            if context is not None:
                self._current_context = context
                _LOGGER.info("Reloaded the HTTP File Toolbox TLS certificate")
