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


@dataclass(frozen=True)
class PrivateObjectInventoryPage:
    """One bounded provider inventory page with explicit completeness evidence."""

    versions: tuple[PrivateObjectVersion, ...]
    is_complete: bool
    next_key_marker: str | None = None
    next_version_marker: str | None = None
    next_offset: int | None = None


@dataclass(frozen=True)
class PrivateObjectVersion:
    """Minimal provider inventory record; never includes object bytes or metadata."""

    artifact_id: str
    object_version: str
    is_delete_marker: bool
    last_modified: str | None = None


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

    def list_private_versions_page(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
        key_marker: str | None = None, version_marker: str | None = None,
        offset: int = 0,
    ) -> PrivateObjectInventoryPage: ...

    def list_private_versions(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
    ) -> tuple[PrivateObjectVersion, ...]: ...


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

    def list_private_versions_page(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
        key_marker: str | None = None, version_marker: str | None = None,
        offset: int = 0,
    ) -> PrivateObjectInventoryPage:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if key_marker is not None or version_marker is not None:
            raise ValueError("in-memory inventory uses offset continuation only")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        prefix = f"{self._object_key(org_id=org_id, workspace_id=workspace_id, artifact_id='inventory-placeholder').rsplit('/', 1)[0]}/"
        with self._lock:
            matches = [
                PrivateObjectVersion(
                    artifact_id=key[len(prefix):],
                    object_version=version,
                    is_delete_marker=False,
                )
                for key, versions in sorted(self._objects.items())
                if key.startswith(prefix)
                for version in sorted(versions)
                if key[len(prefix):] and "/" not in key[len(prefix):]
            ]
        page = tuple(matches[offset:offset + limit])
        next_offset = offset + len(page)
        complete = next_offset >= len(matches)
        return PrivateObjectInventoryPage(
            versions=page, is_complete=complete,
            next_offset=None if complete else next_offset,
        )

    def list_private_versions(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
    ) -> tuple[PrivateObjectVersion, ...]:
        page = self.list_private_versions_page(
            org_id=org_id, workspace_id=workspace_id, limit=limit,
        )
        if not page.is_complete:
            raise StorageIntegrityError(
                "private object inventory is incomplete; use list_private_versions_page"
            )
        return page.versions



class S3PrivateObjectStorage:
    """S3-compatible exact-version storage requiring encryption and public-access blocking.

    The adapter refuses buckets without versioning or an explicit all-true
    Public Access Block configuration. It never falls back to unversioned
    objects, local files, or the in-memory test adapter.
    """

    def __init__(self, *, client, bucket: str, prefix: str = "red-team-evidence") -> None:
        if not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError("S3 bucket name is invalid")
        if (
            not isinstance(prefix, str) or not prefix
            or len(prefix) > 160 or prefix.startswith("/")
            or any(part in {"", ".", ".."} for part in prefix.split("/"))
            or any(ord(char) < 33 or ord(char) > 126 for char in prefix)
        ):
            raise ValueError("S3 object prefix is invalid")
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.rstrip("/")
        try:
            versioning = client.get_bucket_versioning(Bucket=bucket)
            public_access = client.get_public_access_block(Bucket=bucket)
        except Exception:
            raise ObjectStorageError("S3 bucket security configuration could not be verified") from None
        if not isinstance(versioning, dict) or versioning.get("Status") != "Enabled":
            raise ObjectStorageError("S3 bucket versioning must be enabled")
        configuration = public_access.get("PublicAccessBlockConfiguration") if isinstance(public_access, dict) else None
        required = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
        if not isinstance(configuration, dict) or any(configuration.get(key) is not True for key in required):
            raise ObjectStorageError("S3 bucket public access block must enable all four protections")

    @staticmethod
    def _logical_object_key(*, org_id: str, workspace_id: str, artifact_id: str) -> str:
        from app.artifact_gateway import build_object_key
        return build_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )

    def _object_key(self, *, org_id: str, workspace_id: str, artifact_id: str) -> str:
        logical = self._logical_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )
        return f"{self._prefix}/{logical}"

    @staticmethod
    def _is_missing(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if not isinstance(response, dict):
            return False
        error = response.get("Error") or {}
        metadata = response.get("ResponseMetadata") or {}
        return error.get("Code") in {"NoSuchKey", "NoSuchVersion", "NotFound", "404"}

    @staticmethod
    def _require_version(value: object) -> str:
        if (
            not isinstance(value, str) or not value or value == "null"
            or len(value) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise StorageIntegrityError("S3 did not return a usable immutable object version")
        return value

    def put_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str,
        content: bytes, sha256: str, byte_size: int,
    ) -> PrivateObjectReceipt:
        if not isinstance(content, bytes) or not content:
            raise StorageIntegrityError("private object content must be non-empty bytes")
        if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size != len(content):
            raise StorageIntegrityError("private object byte size does not match content")
        actual_digest = hashlib.sha256(content).hexdigest()
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256) or actual_digest != sha256:
            raise StorageIntegrityError("private object SHA-256 does not match content")
        key = self._object_key(org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id)
        logical_key = self._logical_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )
        try:
            response = self._client.put_object(
                Bucket=self._bucket, Key=key, Body=content, ContentLength=len(content),
                Metadata={"sha256": actual_digest}, ServerSideEncryption="AES256",
            )
            version = self._require_version(response.get("VersionId") if isinstance(response, dict) else None)
        except StorageIntegrityError:
            raise
        except Exception:
            raise ObjectStorageError("S3 private object write failed") from None
        return PrivateObjectReceipt(
            object_key=logical_key, object_version=version,
            sha256=actual_digest, byte_size=len(content),
        )

    def head_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str, object_version: str,
    ) -> PrivateObjectReceipt:
        key = self._object_key(org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id)
        logical_key = self._logical_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )
        version = self._require_version(object_version)
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key, VersionId=version)
        except Exception as exc:
            if self._is_missing(exc):
                raise ObjectNotFound("exact private object version was not found") from None
            raise ObjectStorageError("S3 private object metadata could not be read") from None
        returned_version = self._require_version(response.get("VersionId"))
        metadata = response.get("Metadata") or {}
        digest = metadata.get("sha256")
        size = response.get("ContentLength")
        if (
            returned_version != version
            or response.get("ServerSideEncryption") not in {"AES256", "aws:kms"}
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or isinstance(size, bool) or not isinstance(size, int) or size <= 0
        ):
            raise StorageIntegrityError("S3 object version, encryption, digest, or size metadata is invalid")
        return PrivateObjectReceipt(
            object_key=logical_key, object_version=returned_version,
            sha256=digest, byte_size=size,
        )

    def read_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str, object_version: str,
    ) -> bytes:
        key = self._object_key(org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id)
        version = self._require_version(object_version)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key, VersionId=version)
            if self._require_version(response.get("VersionId")) != version:
                raise StorageIntegrityError("S3 returned a different object version")
            stream = response["Body"]
            try:
                body = stream.read()
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
        except ObjectNotFound:
            raise
        except Exception as exc:
            if self._is_missing(exc):
                raise ObjectNotFound("exact private object version was not found") from None
            if isinstance(exc, StorageIntegrityError):
                raise
            raise ObjectStorageError("S3 private object read failed") from None
        if not isinstance(body, bytes):
            raise StorageIntegrityError("S3 object body is not bytes")
        return body

    def delete_private(
        self, *, org_id: str, workspace_id: str, artifact_id: str, object_version: str,
    ) -> bool:
        key = self._object_key(org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id)
        version = self._require_version(object_version)
        try:
            response = self._client.delete_object(Bucket=self._bucket, Key=key, VersionId=version)
        except Exception as exc:
            if self._is_missing(exc):
                raise ObjectNotFound("exact private object version was not found") from None
            raise ObjectStorageError("S3 exact-version delete failed") from None
        return isinstance(response, dict) and response.get("VersionId") == version

    def list_private_versions_page(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
        key_marker: str | None = None, version_marker: str | None = None,
        offset: int = 0,
    ) -> PrivateObjectInventoryPage:
        """Return one bounded page; completeness is explicit and never inferred.

        S3 continuation markers are returned verbatim and must be passed back
        with the same org/workspace scope. A truncated page without valid,
        advancing markers is an integrity failure.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if offset != 0:
            raise ValueError("S3 inventory uses provider continuation markers, not offsets")
        logical_prefix = self._logical_object_key(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id="inventory-placeholder",
        ).rsplit("/", 1)[0] + "/"
        prefix = f"{self._prefix}/{logical_prefix}"
        if key_marker is not None and (
            not isinstance(key_marker, str) or not key_marker.startswith(prefix)
            or not key_marker
        ):
            raise StorageIntegrityError("S3 version inventory pagination is invalid")
        if version_marker is not None and (
            key_marker is None or not isinstance(version_marker, str)
            or not version_marker or len(version_marker) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in version_marker)
        ):
            raise StorageIntegrityError("S3 version inventory pagination is invalid")
        request = {
            "Bucket": self._bucket,
            "Prefix": prefix,
            "MaxKeys": limit,
        }
        if key_marker is not None:
            request["KeyMarker"] = key_marker
        if version_marker is not None:
            request["VersionIdMarker"] = version_marker

        inventory: list[PrivateObjectVersion] = []
        try:
            page = self._client.list_object_versions(**request)
            if not isinstance(page, dict):
                raise StorageIntegrityError("S3 version inventory response is invalid")
            for collection, is_delete_marker in (
                ("Versions", False), ("DeleteMarkers", True),
            ):
                entries = page.get(collection, [])
                if not isinstance(entries, list):
                    raise StorageIntegrityError("S3 version inventory entries are invalid")
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise StorageIntegrityError("S3 version inventory entry is invalid")
                    key = entry.get("Key")
                    if not isinstance(key, str) or not key.startswith(prefix):
                        raise StorageIntegrityError("S3 returned an object outside the requested workspace prefix")
                    artifact_id = key[len(prefix):]
                    try:
                        if "/" in artifact_id or str(uuid.UUID(artifact_id)) != artifact_id:
                            raise ValueError("invalid artifact id")
                    except (TypeError, ValueError):
                        raise StorageIntegrityError("S3 returned a malformed evidence object key") from None
                    version = self._require_version(entry.get("VersionId"))
                    last_modified = entry.get("LastModified")
                    if last_modified is not None:
                        isoformat = getattr(last_modified, "isoformat", None)
                        if not callable(isoformat):
                            raise StorageIntegrityError("S3 returned an invalid object timestamp")
                        last_modified = isoformat()
                    inventory.append(PrivateObjectVersion(
                        artifact_id=artifact_id,
                        object_version=version,
                        is_delete_marker=is_delete_marker,
                        last_modified=last_modified,
                    ))
            if len(inventory) > limit:
                raise StorageIntegrityError("S3 version inventory exceeded the requested page bound")
            truncated = page.get("IsTruncated")
            if not isinstance(truncated, bool):
                raise StorageIntegrityError("S3 version inventory completeness flag is invalid")
            if not truncated:
                return PrivateObjectInventoryPage(
                    versions=tuple(inventory), is_complete=True,
                )

            next_key = page.get("NextKeyMarker")
            next_version = page.get("NextVersionIdMarker")
            if (
                not isinstance(next_key, str) or not next_key.startswith(prefix)
                or not next_key
                or (
                    next_version is not None
                    and (
                        not isinstance(next_version, str) or not next_version
                        or len(next_version) > 256
                        or any(ord(char) < 32 or ord(char) == 127 for char in next_version)
                    )
                )
                or (next_key == key_marker and next_version == version_marker)
            ):
                raise StorageIntegrityError("S3 version inventory pagination is invalid")
            return PrivateObjectInventoryPage(
                versions=tuple(inventory),
                is_complete=False,
                next_key_marker=next_key,
                next_version_marker=next_version,
            )
        except (StorageIntegrityError, ValueError):
            raise
        except Exception:
            raise ObjectStorageError("S3 private version inventory failed") from None

    def list_private_versions(
        self, *, org_id: str, workspace_id: str, limit: int = 100,
    ) -> tuple[PrivateObjectVersion, ...]:
        page = self.list_private_versions_page(
            org_id=org_id, workspace_id=workspace_id, limit=limit,
        )
        if not page.is_complete:
            raise StorageIntegrityError(
                "private object inventory is incomplete; use list_private_versions_page"
            )
        return page.versions




class WorkspaceScopedS3PrivateObjectStorage:
    """Resolve short-lived S3 credentials for exactly one org/workspace per operation.

    The bootstrap identity should only assume the configured evidence role. That
    role must require OrgId, WorkspaceId and Purpose session tags and constrain
    object access using those principal tags. Credentials are never cached.
    """

    def __init__(self, *, sts_client, role_arn: str, bucket: str, prefix: str,
                 client_factory, external_id: str | None = None,
                 purpose: str = "red-team-evidence") -> None:
        if not isinstance(role_arn, str) or not re.fullmatch(
            r"arn:(?:aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}",
            role_arn,
        ):
            raise ValueError("workspace storage role ARN is invalid")
        if purpose not in {"red-team-evidence", "client-artifacts"}:
            raise ValueError("workspace storage purpose is not supported")
        if external_id is not None and (
            not isinstance(external_id, str) or not 2 <= len(external_id) <= 1224
            or any(ord(char) < 33 or ord(char) > 126 for char in external_id)
        ):
            raise ValueError("workspace evidence role external ID is invalid")
        if not callable(client_factory):
            raise ValueError("workspace S3 client factory is required")
        self._sts = sts_client
        self._role_arn = role_arn
        self._bucket = bucket
        self._prefix = prefix
        self._client_factory = client_factory
        self._external_id = external_id
        self._purpose = purpose

    def _storage_for_scope(self, *, org_id: str, workspace_id: str) -> S3PrivateObjectStorage:
        S3PrivateObjectStorage._logical_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id="scope-validation",
        )
        scope_digest = hashlib.sha256(
            f"{org_id}:{workspace_id}".encode("utf-8")
        ).hexdigest()[:24]
        request = {
            "RoleArn": self._role_arn,
            "RoleSessionName": f"agency-os-{self._purpose[:24]}-{scope_digest}",
            "DurationSeconds": 900,
            "Tags": [
                {"Key": "OrgId", "Value": org_id},
                {"Key": "WorkspaceId", "Value": workspace_id},
                {"Key": "Purpose", "Value": self._purpose},
            ],
        }
        if self._external_id:
            request["ExternalId"] = self._external_id
        try:
            assumed = self._sts.assume_role(**request)
            credentials = assumed.get("Credentials") if isinstance(assumed, dict) else None
            required = ("AccessKeyId", "SecretAccessKey", "SessionToken")
            if not isinstance(credentials, dict) or any(
                not isinstance(credentials.get(key), str) or not credentials[key]
                for key in required
            ):
                raise ValueError("invalid assumed credentials")
            client = self._client_factory(credentials)
            return S3PrivateObjectStorage(client=client, bucket=self._bucket, prefix=self._prefix)
        except (ObjectStorageError, StorageIntegrityError):
            raise
        except Exception:
            raise ObjectStorageError(
                "workspace-scoped S3 credentials or client could not be initialized"
            ) from None

    def put_private(self, *, org_id: str, workspace_id: str, artifact_id: str,
                    content: bytes, sha256: str, byte_size: int) -> PrivateObjectReceipt:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).put_private(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            content=content, sha256=sha256, byte_size=byte_size,
        )

    def read_private(self, *, org_id: str, workspace_id: str, artifact_id: str,
                     object_version: str) -> bytes:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).read_private(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            object_version=object_version,
        )

    def head_private(self, *, org_id: str, workspace_id: str, artifact_id: str,
                     object_version: str) -> PrivateObjectReceipt:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).head_private(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            object_version=object_version,
        )

    def delete_private(self, *, org_id: str, workspace_id: str, artifact_id: str,
                       object_version: str) -> bool:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).delete_private(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
            object_version=object_version,
        )

    def list_private_versions_page(self, *, org_id: str, workspace_id: str,
                                   limit: int = 100, key_marker: str | None = None,
                                   version_marker: str | None = None,
                                   offset: int = 0) -> PrivateObjectInventoryPage:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).list_private_versions_page(
            org_id=org_id, workspace_id=workspace_id, limit=limit,
            key_marker=key_marker, version_marker=version_marker, offset=offset,
        )

    def list_private_versions(self, *, org_id: str, workspace_id: str,
                              limit: int = 100) -> tuple[PrivateObjectVersion, ...]:
        return self._storage_for_scope(org_id=org_id, workspace_id=workspace_id).list_private_versions(
            org_id=org_id, workspace_id=workspace_id, limit=limit,
        )

def build_red_team_evidence_storage(settings):
    """Build the configured private S3 adapter for the worker, or leave it disabled."""
    if not settings.red_team_evidence_s3_enabled:
        return None
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError("boto3 is required when Red Team S3 evidence storage is enabled") from exc

    if not settings.red_team_evidence_s3_workspace_role_arn:
        raise RuntimeError("RED_TEAM_EVIDENCE_S3_WORKSPACE_ROLE_ARN is required")
    if settings.red_team_evidence_s3_access_key_id or settings.red_team_evidence_s3_secret_access_key:
        raise RuntimeError("static S3 credentials are prohibited; use workspace-scoped STS credentials")
    if settings.red_team_evidence_s3_endpoint_url:
        raise RuntimeError("workspace-scoped STS credentials require the AWS S3 endpoint")
    common_config = Config(
        signature_version="s3v4",
        connect_timeout=5,
        read_timeout=15,
        retries={"max_attempts": 3, "mode": "standard"},
        s3={"addressing_style": "path" if settings.red_team_evidence_s3_force_path_style else "auto"},
    )
    sts_client = boto3.client(
        "sts", region_name=settings.red_team_evidence_s3_region, config=common_config,
    )

    def create_scoped_s3_client(credentials):
        return boto3.client(
            "s3",
            region_name=settings.red_team_evidence_s3_region,
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
            config=common_config,
        )

    return WorkspaceScopedS3PrivateObjectStorage(
        sts_client=sts_client,
        role_arn=settings.red_team_evidence_s3_workspace_role_arn,
        external_id=settings.red_team_evidence_s3_workspace_external_id,
        bucket=settings.red_team_evidence_s3_bucket,
        prefix=settings.red_team_evidence_s3_prefix,
        client_factory=create_scoped_s3_client,
    )


def build_artifact_storage(settings):
    """Build client-artifact storage with its own purpose-scoped IAM role.

    This adapter is deliberately separate from Red Team evidence storage:
    the assumed role must enforce Purpose=client-artifacts and the tenant tags.
    """
    if not getattr(settings, "artifact_s3_enabled", False):
        return None
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError("boto3 is required when client artifact S3 storage is enabled") from exc
    if not settings.artifact_s3_workspace_role_arn:
        raise RuntimeError("ARTIFACT_S3_WORKSPACE_ROLE_ARN is required")
    if settings.artifact_s3_access_key_id or settings.artifact_s3_secret_access_key:
        raise RuntimeError("static artifact S3 credentials are prohibited; use workspace-scoped STS credentials")
    if settings.artifact_s3_endpoint_url:
        raise RuntimeError("workspace-scoped artifact STS credentials require the AWS S3 endpoint")
    common_config = Config(
        signature_version="s3v4",
        connect_timeout=5,
        read_timeout=15,
        retries={"max_attempts": 3, "mode": "standard"},
        s3={"addressing_style": "path" if settings.artifact_s3_force_path_style else "auto"},
    )
    sts_client = boto3.client(
        "sts", region_name=settings.artifact_s3_region, config=common_config,
    )

    def create_scoped_s3_client(credentials):
        return boto3.client(
            "s3",
            region_name=settings.artifact_s3_region,
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
            config=common_config,
        )

    return WorkspaceScopedS3PrivateObjectStorage(
        sts_client=sts_client,
        role_arn=settings.artifact_s3_workspace_role_arn,
        external_id=settings.artifact_s3_workspace_external_id,
        bucket=settings.artifact_s3_bucket,
        prefix=settings.artifact_s3_prefix,
        client_factory=create_scoped_s3_client,
        purpose="client-artifacts",
    )
