from dataclasses import dataclass
import hashlib

import pytest

from app.artifact_processing import (
    ArtifactProcessingError,
    process_artifact_operation,
)
from app.artifact_storage import InMemoryPrivateObjectStorage, ObjectNotFound


@dataclass(frozen=True)
class _Context:
    org_id: str = "org-1"
    workspace_id: str = "workspace-1"
    artifact_id: str = "artifact-1"
    operation: str = "scan"
    artifact_version: int = 2
    object_key: str = "org-1/workspace-1/artifact-1"
    object_version: str | None = None
    sha256: str | None = None
    byte_size: int = 0
    legal_hold: bool = False
    artifact_status: str = "scanning"
    media_type: str = "text/plain"


class _Scanner:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def scan(self, *, content, object_version, sha256, byte_size):
        self.calls.append((content, object_version, sha256, byte_size))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Repository:
    def __init__(self):
        self.scans = []
        self.deletions = []

    def mark_scan_result(self, context, evidence):
        self.scans.append((context, evidence))

    def mark_deleted(self, context, object_version):
        self.deletions.append((context, object_version))


def _stored():
    storage = InMemoryPrivateObjectStorage()
    content = b"synthetic private artifact bytes"
    digest = hashlib.sha256(content).hexdigest()
    receipt = storage.put_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        content=content, sha256=digest, byte_size=len(content),
    )
    context = _Context(
        object_version=receipt.object_version,
        sha256=digest,
        byte_size=len(content),
    )
    return storage, context, content, digest


def _scan_result(context, digest, size, **overrides):
    result = {
        "status": "clean",
        "scanner": "test-scanner",
        "version": "1.0",
        "object_version": context.object_version,
        "sha256": digest,
        "byte_size": size,
    }
    result.update(overrides)
    return result


def test_scan_verifies_exact_stored_bytes_before_persisting_clean_evidence():
    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(context, digest, len(content)))
    repository = _Repository()

    result = process_artifact_operation(
        context, storage=storage, scanner=scanner, repository=repository,
    )

    assert result.outcome == "available"
    assert scanner.calls == [(content, context.object_version, digest, len(content))]
    assert len(repository.scans) == 1
    assert repository.scans[0][1]["status"] == "clean"


@pytest.mark.parametrize("override", [
    {"object_version": "different-version"},
    {"sha256": "b" * 64},
    {"byte_size": 999},
    {"status": ["clean"]},
    {"scanner": "scanner\nspoofed"},
])
def test_scan_rejects_scanner_evidence_not_bound_to_exact_object(override):
    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(context, digest, len(content), **override))
    repository = _Repository()

    with pytest.raises(ArtifactProcessingError):
        process_artifact_operation(
            context, storage=storage, scanner=scanner, repository=repository,
        )

    assert repository.scans == []


def test_scan_outage_fails_closed_without_promoting_artifact():
    storage, context, _, _ = _stored()
    scanner = _Scanner(None)
    repository = _Repository()

    with pytest.raises(ArtifactProcessingError, match="scanner"):
        process_artifact_operation(
            context, storage=storage, scanner=scanner, repository=repository,
        )

    assert repository.scans == []


def test_scan_rejects_stored_bytes_that_do_not_match_database_digest():
    storage, context, _, _ = _stored()
    # Deliberately replace the adapter's bytes under the exact version to model
    # provider corruption or an unexpected version read.
    key = context.object_key
    storage._objects[key][context.object_version] = (
        b"tampered",
        storage._objects[key][context.object_version][1],
    )
    scanner = _Scanner(_scan_result(context, context.sha256, context.byte_size))
    repository = _Repository()

    with pytest.raises(ArtifactProcessingError, match="stored object"):
        process_artifact_operation(
            context, storage=storage, scanner=scanner, repository=repository,
        )

    assert scanner.calls == []
    assert repository.scans == []


def test_infected_scan_is_persisted_as_rejected_not_available():
    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(
        context, digest, len(content), status="infected",
    ))
    repository = _Repository()

    result = process_artifact_operation(
        context, storage=storage, scanner=scanner, repository=repository,
    )

    assert result.outcome == "rejected"
    assert repository.scans[0][1]["status"] == "infected"


def test_delete_requires_exact_version_and_is_idempotent_after_provider_delete():
    storage, context, _, _ = _stored()
    delete_context = _Context(
        operation="delete",
        artifact_version=3,
        object_version=context.object_version,
        sha256=context.sha256,
        byte_size=context.byte_size,
        artifact_status="deleting",
    )
    repository = _Repository()

    result = process_artifact_operation(
        delete_context, storage=storage, scanner=None, repository=repository,
    )
    assert result.outcome == "deleted"
    assert repository.deletions == [(delete_context, context.object_version)]
    with pytest.raises(ObjectNotFound):
        storage.head_private(
            org_id=context.org_id, workspace_id=context.workspace_id,
            artifact_id=context.artifact_id, object_version=context.object_version,
        )


def test_delete_refuses_legal_hold_without_touching_storage():
    storage, context, _, _ = _stored()
    delete_context = _Context(
        operation="delete", artifact_version=3,
        object_version=context.object_version, sha256=context.sha256,
        byte_size=context.byte_size, legal_hold=True, artifact_status="deleting",
    )
    repository = _Repository()

    with pytest.raises(ArtifactProcessingError, match="legal hold"):
        process_artifact_operation(
            delete_context, storage=storage, scanner=None, repository=repository,
        )

    assert repository.deletions == []
    assert storage.head_private(
        org_id=context.org_id, workspace_id=context.workspace_id,
        artifact_id=context.artifact_id, object_version=context.object_version,
    ).object_version == context.object_version


def test_store_operation_is_not_processed_without_streaming_upload_transport():
    storage, context, _, _ = _stored()
    store_context = _Context(
        operation="store", artifact_status="initiated",
    )
    with pytest.raises(ArtifactProcessingError, match="streaming upload"):
        process_artifact_operation(
            store_context, storage=storage, scanner=None, repository=_Repository(),
        )



def test_delete_recovers_when_exact_version_was_removed_before_database_receipt():
    storage, context, _, _ = _stored()
    storage.delete_private(
        org_id=context.org_id, workspace_id=context.workspace_id,
        artifact_id=context.artifact_id, object_version=context.object_version,
    )
    delete_context = _Context(
        operation="delete", artifact_version=3,
        object_version=context.object_version, sha256=context.sha256,
        byte_size=context.byte_size, artifact_status="deleting",
    )
    repository = _Repository()

    result = process_artifact_operation(
        delete_context, storage=storage, scanner=None, repository=repository,
    )

    assert result.outcome == "deleted"
    assert repository.deletions == [(delete_context, context.object_version)]


def test_legal_hold_does_not_block_read_only_security_scan():
    from dataclasses import replace

    storage, context, content, digest = _stored()
    held_context = replace(context, legal_hold=True)
    scanner = _Scanner(_scan_result(held_context, digest, len(content)))
    repository = _Repository()

    result = process_artifact_operation(
        held_context, storage=storage, scanner=scanner, repository=repository,
    )

    assert result.outcome == "available"
    assert len(repository.scans) == 1



def test_scan_rejects_oversized_artifact_before_loading_private_bytes():
    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(context, digest, len(content)))
    scanner.max_bytes = 4
    storage.read_private = lambda **_kwargs: pytest.fail("oversized bytes must not be loaded")
    repository = _Repository()

    with pytest.raises(ArtifactProcessingError, match="size limit"):
        process_artifact_operation(
            context, storage=storage, scanner=scanner, repository=repository,
        )
    assert scanner.calls == []
    assert repository.scans == []


def test_clean_scan_runs_data_protection_inspection_before_completion(monkeypatch):
    from app.artifact_content_inspection import ArtifactContentInspection

    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(context, digest, len(content)))
    repository = _Repository()
    inspection = ArtifactContentInspection(
        status="inspected", extracted_text="sanitized text",
        extracted_text_sha256=hashlib.sha256(b"sanitized text").hexdigest(),
        redaction_counts={"EMAIL": 1}, parser="utf8-text", parser_version="1",
    )
    monkeypatch.setattr("app.artifact_processing.inspect_artifact_content", lambda **_kwargs: inspection)
    result = process_artifact_operation(context, storage=storage, scanner=scanner, repository=repository)
    assert result.outcome == "available"
    evidence = repository.scans[0][1]
    assert evidence["content_inspection_status"] == "inspected"
    assert evidence["extracted_text"] == "sanitized text"
    assert evidence["extracted_text_sha256"] == inspection.extracted_text_sha256


def test_infected_artifact_never_extracts_or_persists_text(monkeypatch):
    storage, context, content, digest = _stored()
    scanner = _Scanner(_scan_result(context, digest, len(content), status="infected"))
    repository = _Repository()
    monkeypatch.setattr(
        "app.artifact_processing.inspect_artifact_content",
        lambda **_kwargs: pytest.fail("infected content must not be extracted"),
    )
    result = process_artifact_operation(context, storage=storage, scanner=scanner, repository=repository)
    assert result.outcome == "rejected"
    evidence = repository.scans[0][1]
    assert evidence["content_inspection_status"] == "blocked"
    assert evidence["extracted_text"] is None
