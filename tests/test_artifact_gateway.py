import hashlib

import pytest

from app.artifact_gateway import (
    ArtifactValidationError,
    build_object_key,
    inspect_upload,
    require_clean_scan,
    require_exact_clean_scan,
)


def test_inspect_upload_accepts_pdf_and_computes_digest_and_size():
    payload = b"%PDF-1.7\nsmall synthetic document"
    result = inspect_upload(
        chunks=[payload[:8], payload[8:]],
        filename="Quarterly report.pdf",
        declared_media_type="application/pdf",
    )
    assert result.filename == "Quarterly report.pdf"
    assert result.media_type == "application/pdf"
    assert result.byte_size == len(payload)
    assert result.sha256 == hashlib.sha256(payload).hexdigest()
    assert result.content == payload


def test_inspect_upload_rejects_declared_type_that_disagrees_with_file_signature():
    with pytest.raises(ArtifactValidationError, match="does not match"):
        inspect_upload(
            chunks=[b"<html><script>alert(1)</script>"] ,
            filename="report.pdf",
            declared_media_type="application/pdf",
        )


def test_inspect_upload_rejects_path_traversal_and_control_characters():
    for filename in ("../secret.pdf", "folder/report.pdf", "bad\nname.pdf"):
        with pytest.raises(ArtifactValidationError):
            inspect_upload(
                chunks=[b"%PDF-1.4\nbody"],
                filename=filename,
                declared_media_type="application/pdf",
            )


def test_inspect_upload_enforces_streamed_byte_limit():
    with pytest.raises(ArtifactValidationError, match="maximum size"):
        inspect_upload(
            chunks=[b"%PDF-1.4\n", b"x" * 16],
            filename="large.pdf",
            declared_media_type="application/pdf",
            max_bytes=20,
        )


def test_inspect_upload_rejects_empty_and_unsupported_files():
    with pytest.raises(ArtifactValidationError, match="empty"):
        inspect_upload(chunks=[], filename="empty.pdf", declared_media_type="application/pdf")
    with pytest.raises(ArtifactValidationError, match="not allowed"):
        inspect_upload(chunks=[b"PK\x03\x04archive"], filename="bundle.zip", declared_media_type="application/zip")


def test_text_upload_requires_valid_utf8_without_binary_controls():
    with pytest.raises(ArtifactValidationError):
        inspect_upload(chunks=[b"hello\x00world"], filename="notes.txt", declared_media_type="text/plain")
    with pytest.raises(ArtifactValidationError):
        inspect_upload(chunks=[b"\xff\xfe"], filename="notes.txt", declared_media_type="text/plain")


def test_object_key_is_opaque_and_tenant_scoped_not_filename_derived():
    key = build_object_key(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1"
    )
    assert key == "org-1/workspace-1/artifact-1"
    assert "report.pdf" not in key
    with pytest.raises(ValueError):
        build_object_key(org_id="../org", workspace_id="workspace-1", artifact_id="artifact-1")


def test_scan_gate_fails_closed_when_scanner_missing_or_not_clean():
    with pytest.raises(ArtifactValidationError, match="scanner is unavailable"):
        require_clean_scan(None)
    with pytest.raises(ArtifactValidationError, match="clean scan"):
        require_clean_scan({"status": "error", "scanner": "clam", "version": "1"})
    with pytest.raises(ArtifactValidationError, match="clean scan"):
        require_clean_scan({"status": "clean", "scanner": "", "version": "1"})
    assert require_clean_scan({"status": "clean", "scanner": "scanner", "version": "1"}) == ("scanner", "1")


def test_inspect_upload_rejects_invalid_configuration_types():
    with pytest.raises(ValueError, match="max_bytes"):
        inspect_upload(
            chunks=[b"%PDF-1.4\nbody"],
            filename="report.pdf",
            declared_media_type="application/pdf",
            max_bytes=True,
        )
    with pytest.raises(ArtifactValidationError, match="declared media type"):
        inspect_upload(
            chunks=[b"%PDF-1.4\nbody"],
            filename="report.pdf",
            declared_media_type=None,
        )


def test_scanner_result_schema_is_strict_and_malformed_results_fail_closed():
    for result in (
        "clean",
        {"status": True, "scanner": "scanner", "version": "1"},
        {"status": "clean", "scanner": "scanner", "version": "1", "infected": "true"},
        {"status": "clean", "scanner": "scanner", "version": "1", "signature": "unverified"},
    ):
        with pytest.raises(ArtifactValidationError):
            require_clean_scan(result)


def test_exact_clean_scan_requires_matching_object_version_digest_and_size():
    digest = "a" * 64
    result = {
        "status": "clean",
        "scanner": "scanner",
        "version": "1.0",
        "object_version": "generation-42",
        "sha256": digest,
        "byte_size": 128,
    }
    assert require_exact_clean_scan(
        result,
        expected_object_version="generation-42",
        expected_sha256=digest,
        expected_byte_size=128,
    ) == ("scanner", "1.0", "generation-42", digest, 128)


def test_exact_clean_scan_rejects_mismatched_object_version_digest_and_size():
    digest = "a" * 64
    base = {
        "status": "clean",
        "scanner": "scanner",
        "version": "1.0",
        "object_version": "generation-42",
        "sha256": digest,
        "byte_size": 128,
    }
    for key, value in (
        ("object_version", "generation-43"),
        ("sha256", "b" * 64),
        ("byte_size", 127),
    ):
        result = {**base, key: value}
        with pytest.raises(ArtifactValidationError, match="does not match"):
            require_exact_clean_scan(
                result,
                expected_object_version="generation-42",
                expected_sha256=digest,
                expected_byte_size=128,
            )


def test_exact_clean_scan_rejects_missing_or_malformed_evidence():
    digest = "a" * 64
    base = {
        "status": "clean",
        "scanner": "scanner",
        "version": "1.0",
        "object_version": "generation-42",
        "sha256": digest,
        "byte_size": 128,
    }
    with pytest.raises(ArtifactValidationError, match="schema"):
        require_exact_clean_scan(
            {key: value for key, value in base.items() if key != "object_version"},
            expected_object_version="generation-42",
            expected_sha256=digest,
            expected_byte_size=128,
        )
    with pytest.raises(ValueError, match="expected_sha256"):
        require_exact_clean_scan(
            base,
            expected_object_version="generation-42",
            expected_sha256="not-a-digest",
            expected_byte_size=128,
        )



def test_private_storage_adapter_contract_is_version_bound_and_tenant_scoped():
    from app.artifact_storage import InMemoryPrivateObjectStorage

    storage = InMemoryPrivateObjectStorage()
    payload = b"%PDF-1.7\nsynthetic artifact"
    digest = hashlib.sha256(payload).hexdigest()
    first = storage.put_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        content=payload, sha256=digest, byte_size=len(payload),
    )
    assert first.object_key == "org-1/workspace-1/artifact-1"
    assert first.sha256 == digest
    assert first.byte_size == len(payload)
    assert first.object_version
    assert storage.read_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=first.object_version,
    ) == payload
    assert storage.head_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=first.object_version,
    ) == first


def test_private_storage_adapter_rejects_cross_workspace_and_wrong_object_version():
    from app.artifact_storage import InMemoryPrivateObjectStorage, ObjectNotFound

    storage = InMemoryPrivateObjectStorage()
    payload = b"%PDF-1.7\nsynthetic artifact"
    receipt = storage.put_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        content=payload, sha256=hashlib.sha256(payload).hexdigest(),
        byte_size=len(payload),
    )
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id="org-1", workspace_id="workspace-2", artifact_id="artifact-1",
            object_version=receipt.object_version,
        )
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
            object_version="another-generation",
        )


def test_private_storage_adapter_is_immutable_versioned_and_exact_delete():
    from app.artifact_storage import InMemoryPrivateObjectStorage, ObjectNotFound

    storage = InMemoryPrivateObjectStorage()
    first_bytes = b"%PDF-1.7\nversion one"
    second_bytes = b"%PDF-1.7\nversion two"
    first = storage.put_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        content=first_bytes, sha256=hashlib.sha256(first_bytes).hexdigest(),
        byte_size=len(first_bytes),
    )
    second = storage.put_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        content=second_bytes, sha256=hashlib.sha256(second_bytes).hexdigest(),
        byte_size=len(second_bytes),
    )
    assert first.object_version != second.object_version
    assert storage.read_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=first.object_version,
    ) == first_bytes
    assert storage.read_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=second.object_version,
    ) == second_bytes
    assert storage.delete_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=first.object_version,
    ) is True
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
            object_version=first.object_version,
        )
    assert storage.read_private(
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
        object_version=second.object_version,
    ) == second_bytes


def test_private_storage_adapter_validates_content_receipt_and_identifiers():
    from app.artifact_storage import InMemoryPrivateObjectStorage, StorageIntegrityError

    storage = InMemoryPrivateObjectStorage()
    payload = b"%PDF-1.7\nsynthetic artifact"
    with pytest.raises(StorageIntegrityError):
        storage.put_private(
            org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
            content=payload, sha256="0" * 64, byte_size=len(payload),
        )
    with pytest.raises(ValueError):
        storage.put_private(
            org_id="../org", workspace_id="workspace-1", artifact_id="artifact-1",
            content=payload, sha256=hashlib.sha256(payload).hexdigest(),
            byte_size=len(payload),
        )
