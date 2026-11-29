"""Provider-neutral private artifact object storage boundary.

Only private, exact-version operations are exposed. The in-memory adapter is
for tests and local contract verification only; it is not a production
persistence fallback. Production uploads remain disabled until a reviewed
provider adapter and private bucket are configured.
"""
from __future__ import annotations

import hashlib
import re
import threading
import uuid
from dataclasses import dataclass
from typing import Protocol


_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class ObjectStorageError(RuntimeError):
    """Base error for private artifact storage operations."""


class ObjectNotFound(ObjectStorageError):
    """The exact tenant-scoped object version does not exist."""


class StorageIntegrityError(ObjectStorageError):
    """The supplied bytes or receipt metadata failed integrity validation."""


@dataclass(frozen=True)
class PrivateObjectReceipt:
    object_key: str
    object_version: str
    sha256: str
    byte_size: int


def validate_private_object_receipt(
    receipt: PrivateObjectReceipt,
    *,
    expected_object_key: str,
    expected_sha256: str,
    expected_byte_size: int,
) -> PrivateObjectReceipt:
    """Fail closed unless provider evidence matches the exact expected object bytes."""
    if (
        not isinstance(expected_object_key, str)
        or not expected_object_key
        or len(expected_object_key) > 512
    ):
        raise ValueError("expected_object_key must contain 1-512 characters")
    if (
        not isinstance(expected_sha256, str)
        or not _SHA256.fullmatch(expected_sha256)
    ):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
    if (
        isinstance(expected_byte_size, bool)
        or not isinstance(expected_byte_size, int)
        or expected_byte_size <= 0
    ):
        raise ValueError("expected_byte_size must be a positive integer")

    if not isinstance(receipt, PrivateObjectReceipt):
        raise StorageIntegrityError("provider returned an invalid object receipt")
    if (
        receipt.object_key != expected_object_key
        or not isinstance(receipt.object_version, str)
        or not receipt.object_version.strip()
        or len(receipt.object_version) > 256
        or any(ord(char) < 32 or ord(char) == 127 for char in receipt.object_version)
        or receipt.sha256 != expected_sha256
        or isinstance(receipt.byte_size, bool)
        or not isinstance(receipt.byte_size, int)
        or receipt.byte_size != expected_byte_size
    ):
        raise StorageIntegrityError(
            "provider receipt does not match the exact object key, version, digest, and size"
        )
    return receipt


class PrivateObjectStorage(Protocol):
    """Minimum exact-version contract required from a private storage provider."""

    def put_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        content: bytes, sha256: str, byte_size: int,
    ) -> PrivateObjectReceipt: ...

    def read_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> bytes: ...

    def head_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> PrivateObjectReceipt: ...

    def delete_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> bool: ...


class InMemoryPrivateObjectStorage:
    """Thread-safe, versioned fake for tests; never use for production artifacts."""

    def __init__(self) -> None:
        self._objects: dict[str, dict[str, tuple[bytes, PrivateObjectReceipt]]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _object_key(*, org_id: str, workspace_id: str, artifact_id: str) -> str:
        # Reuse the same strict opaque identifier contract as artifact metadata.
        from app.artifact_gateway import build_object_key

        return build_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id
        )

    def put_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        content: bytes, sha256: str, byte_size: int,
    ) -> PrivateObjectReceipt:
        object_key = self._object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id
        )
        if not isinstance(content, bytes) or not content:
            raise StorageIntegrityError("private object content must be non-empty bytes")
        if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size != len(content):
            raise StorageIntegrityError("private object byte size does not match content")
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
            raise StorageIntegrityError("private object SHA-256 must be lowercase hexadecimal")
        actual_digest = hashlib.sha256(content).hexdigest()
        if actual_digest != sha256:
            raise StorageIntegrityError("private object SHA-256 does not match content")

        version = uuid.uuid4().hex
        receipt = PrivateObjectReceipt(
            object_key=object_key, object_version=version,
            sha256=actual_digest, byte_size=len(content),
        )
        with self._lock:
            self._objects.setdefault(object_key, {})[version] = (bytes(content), receipt)
        return receipt

    def _get(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> tuple[bytes, PrivateObjectReceipt]:
        object_key = self._object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id
        )
        if not isinstance(object_version, str) or not object_version or len(object_version) > 256:
            raise ObjectNotFound("exact private object version was not found")
        with self._lock:
            versioned = self._objects.get(object_key, {})
            stored = versioned.get(object_version)
            if stored is None:
                raise ObjectNotFound("exact private object version was not found")
            return stored

    def read_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> bytes:
        content, _ = self._get(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            object_version=object_version,
        )
        return bytes(content)

    def head_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> PrivateObjectReceipt:
        _, receipt = self._get(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            object_version=object_version,
        )
        return receipt

    def delete_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        object_version: str,
    ) -> bool:
        object_key = self._object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id
        )
        if not isinstance(object_version, str) or not object_version or len(object_version) > 256:
            raise ObjectNotFound("exact private object version was not found")
        with self._lock:
            versioned = self._objects.get(object_key)
            if not versioned or object_version not in versioned:
                raise ObjectNotFound("exact private object version was not found")
            del versioned[object_version]
            if not versioned:
                del self._objects[object_key]
        return True
