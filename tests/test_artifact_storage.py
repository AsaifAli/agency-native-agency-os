import pytest

from app.artifact_storage import (
    InMemoryPrivateObjectStorage,
    PrivateObjectReceipt,
    StorageIntegrityError,
    validate_private_object_receipt,
)


EXPECTED_KEY = "org-1/workspace-1/artifact-1"
EXPECTED_SHA256 = "a" * 64


def _receipt(**overrides):
    values = {
        "object_key": EXPECTED_KEY,
        "object_version": "generation-7",
        "sha256": EXPECTED_SHA256,
        "byte_size": 128,
    }
    values.update(overrides)
    return PrivateObjectReceipt(**values)


def test_validate_private_object_receipt_accepts_exact_provider_evidence():
    receipt = _receipt()

    validated = validate_private_object_receipt(
        receipt,
        expected_object_key=EXPECTED_KEY,
        expected_sha256=EXPECTED_SHA256,
        expected_byte_size=128,
    )

    assert validated is receipt


@pytest.mark.parametrize(
    "overrides",
    [
        {"object_key": "other-org/other-workspace/other-artifact"},
        {"object_version": ""},
        {"object_version": " "},
        {"object_version": "bad\nversion"},
        {"sha256": "b" * 64},
        {"sha256": "A" * 64},
        {"byte_size": 127},
        {"byte_size": True},
        {"byte_size": 0},
    ],
)
def test_validate_private_object_receipt_rejects_unbound_or_malformed_evidence(overrides):
    with pytest.raises(StorageIntegrityError):
        validate_private_object_receipt(
            _receipt(**overrides),
            expected_object_key=EXPECTED_KEY,
            expected_sha256=EXPECTED_SHA256,
            expected_byte_size=128,
        )


def test_validate_private_object_receipt_rejects_untyped_provider_result():
    with pytest.raises(StorageIntegrityError, match="receipt"):
        validate_private_object_receipt(
            {"object_key": EXPECTED_KEY},
            expected_object_key=EXPECTED_KEY,
            expected_sha256=EXPECTED_SHA256,
            expected_byte_size=128,
        )


def test_validate_private_object_receipt_rejects_invalid_expected_evidence():
    receipt = _receipt()
    with pytest.raises(ValueError, match="expected_sha256"):
        validate_private_object_receipt(
            receipt,
            expected_object_key=EXPECTED_KEY,
            expected_sha256="not-a-digest",
            expected_byte_size=128,
        )



def test_in_memory_inventory_pages_expose_and_resume_truncation():
    import hashlib

    storage = InMemoryPrivateObjectStorage()
    for content in (b"first version", b"second version"):
        storage.put_private(
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
            artifact_id="00000000-0000-0000-0000-000000000003",
            content=content,
            sha256=hashlib.sha256(content).hexdigest(),
            byte_size=len(content),
        )

    first = storage.list_private_versions_page(
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        limit=1,
    )
    assert first.is_complete is False
    assert len(first.versions) == 1
    assert first.next_offset == 1

    second = storage.list_private_versions_page(
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        limit=1,
        offset=first.next_offset,
    )
    assert second.is_complete is True
    assert len(second.versions) == 1
    assert second.next_offset is None


def test_in_memory_legacy_inventory_refuses_incomplete_results():
    import hashlib

    storage = InMemoryPrivateObjectStorage()
    for content in (b"first", b"second"):
        storage.put_private(
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
            artifact_id="00000000-0000-0000-0000-000000000003",
            content=content,
            sha256=hashlib.sha256(content).hexdigest(),
            byte_size=len(content),
        )
    with pytest.raises(StorageIntegrityError, match="incomplete"):
        storage.list_private_versions(
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
            limit=1,
        )
