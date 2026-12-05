"""Fail-closed ClamAV INSTREAM adapter for private artifact scanning.

The scanner accepts only bounded bytes and connects only to a resolved private
address. It never accepts a host from an artifact, request, or agent payload.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
import struct


class ClamAVScanError(RuntimeError):
    """The scanner could not provide a trustworthy verdict."""


class ClamAVScanner:
    def __init__(
        self, *, host: str, port: int = 3310, timeout_seconds: float = 30.0,
        max_bytes: int = 25 * 1024 * 1024, socket_module=socket,
    ) -> None:
        if (
            not isinstance(host, str) or not host or len(host) > 253
            or any(char in host for char in "/\\@?#")
            or re.fullmatch(r"[A-Za-z0-9.-]+", host) is None
            or host.lower() in {"localhost", "localhost.localdomain"}
            or host.lower().endswith((".localhost", ".local", ".internal", ".test"))
        ):
            raise ValueError("ClamAV host must be a fixed internal hostname or private IP")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("ClamAV port is invalid")
        if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 120:
            raise ValueError("ClamAV timeout must be between 1 and 120 seconds")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1024 <= max_bytes <= 100 * 1024 * 1024:
            raise ValueError("ClamAV maximum scan size is invalid")
        self.host = host
        self.port = port
        self.timeout_seconds = float(timeout_seconds)
        self.max_bytes = max_bytes
        self._socket = socket_module

    def _private_address(self) -> str:
        try:
            addresses = self._socket.getaddrinfo(
                self.host, self.port, type=self._socket.SOCK_STREAM,
            )
        except OSError:
            raise ClamAVScanError("ClamAV host resolution failed") from None
        resolved = []
        for entry in addresses:
            address = entry[4][0]
            try:
                parsed = ipaddress.ip_address(address)
            except ValueError:
                raise ClamAVScanError("ClamAV resolved to an invalid address") from None
            if (
                not parsed.is_private or parsed.is_loopback or parsed.is_link_local
                or parsed.is_multicast or parsed.is_reserved or parsed.is_unspecified
            ):
                raise ClamAVScanError("ClamAV resolved outside the permitted private network")
            resolved.append(address)
        if not resolved:
            raise ClamAVScanError("ClamAV host has no usable private address")
        return resolved[0]

    def _command(self, address: str, payload: bytes) -> bytes:
        try:
            with self._socket.create_connection(
                (address, self.port), timeout=self.timeout_seconds,
            ) as connection:
                connection.settimeout(self.timeout_seconds)
                connection.sendall(payload)
                response = bytearray()
                while len(response) <= 4096:
                    chunk = connection.recv(1024)
                    if not chunk:
                        break
                    response.extend(chunk)
                    if b"\\0" in response:
                        break
                if not response or len(response) > 4096 or b"\\0" not in response:
                    raise ClamAVScanError("ClamAV returned an incomplete or oversized response")
                return bytes(response).split(b"\\0", 1)[0]
        except ClamAVScanError:
            raise
        except OSError:
            raise ClamAVScanError("ClamAV connection or command failed") from None

    def scan(
        self, *, content: bytes, object_version: str, sha256: str, byte_size: int,
    ) -> dict[str, object]:
        if (
            not isinstance(content, bytes) or not content
            or isinstance(byte_size, bool) or not isinstance(byte_size, int)
            or byte_size != len(content) or byte_size > self.max_bytes
            or not isinstance(sha256, str) or hashlib.sha256(content).hexdigest() != sha256
            or not isinstance(object_version, str) or not object_version
            or len(object_version) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in object_version)
        ):
            raise ClamAVScanError("Artifact bytes or exact-version integrity metadata is invalid")
        address = self._private_address()
        version_response = self._command(address, b"zVERSION\\0")
        try:
            scanner_version = version_response.decode("ascii", errors="strict")
        except UnicodeDecodeError:
            raise ClamAVScanError("ClamAV version response is invalid") from None
        if not scanner_version.startswith("ClamAV ") or len(scanner_version) > 200:
            raise ClamAVScanError("ClamAV version response is invalid")

        chunks = [content[index:index + 65536] for index in range(0, len(content), 65536)]
        stream = bytearray(b"zINSTREAM\\0")
        for chunk in chunks:
            stream.extend(struct.pack("!I", len(chunk)))
            stream.extend(chunk)
        stream.extend(struct.pack("!I", 0))
        response = self._command(address, bytes(stream)).decode("utf-8", errors="replace")
        if response.endswith(": OK"):
            verdict = "clean"
        elif response.endswith(" FOUND"):
            verdict = "infected"
        else:
            raise ClamAVScanError("ClamAV returned an error or uncertain scan verdict")
        return {
            "status": verdict,
            "scanner": "ClamAV",
            "version": scanner_version,
            "object_version": object_version,
            "sha256": sha256,
            "byte_size": byte_size,
        }


def build_clamav_scanner(settings):
    if not getattr(settings, "artifact_clamav_enabled", False):
        return None
    return ClamAVScanner(
        host=settings.artifact_clamav_host,
        port=settings.artifact_clamav_port,
        timeout_seconds=settings.artifact_clamav_timeout_seconds,
        max_bytes=settings.artifact_clamav_max_bytes,
    )
