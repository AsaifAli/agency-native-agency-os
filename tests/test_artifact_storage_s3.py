import hashlib
from io import BytesIO

import pytest

from app.artifact_storage import (
    PrivateObjectVersion,
    ObjectNotFound, ObjectStorageError, S3PrivateObjectStorage,
    StorageIntegrityError, build_red_team_evidence_storage,
)
from app.artifact_gateway import build_object_key


ORG = "00000000-0000-0000-0000-000000000001"
WORKSPACE = "00000000-0000-0000-0000-000000000002"
ARTIFACT = "00000000-0000-0000-0000-000000000003"


class FakeS3Error(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 404}}
        super().__init__(code)


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.last_body = None

    def get_bucket_versioning(self, **kwargs):
        return {"Status": "Enabled"}

    def get_public_access_block(self, **kwargs):
        return {"PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True, "IgnorePublicAcls": True,
            "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
        }}

    def put_object(self, **kwargs):
        version = "version-1"
        self.objects[(kwargs["Key"], version)] = {
            "body": kwargs["Body"], "metadata": kwargs["Metadata"],
            "encryption": kwargs["ServerSideEncryption"],
        }
        return {"VersionId": version}

    def head_object(self, **kwargs):
        item = self.objects.get((kwargs["Key"], kwargs["VersionId"]))
        if item is None:
            raise FakeS3Error("NoSuchVersion")
        return {
            "VersionId": kwargs["VersionId"], "ContentLength": len(item["body"]),
            "Metadata": item["metadata"], "ServerSideEncryption": item["encryption"],
        }

    def get_object(self, **kwargs):
        item = self.objects.get((kwargs["Key"], kwargs["VersionId"]))
        if item is None:
            raise FakeS3Error("NoSuchVersion")
        self.last_body = BytesIO(item["body"])
        return {"VersionId": kwargs["VersionId"], "Body": self.last_body}

    def delete_object(self, **kwargs):
        self.objects.pop((kwargs["Key"], kwargs["VersionId"]), None)
        return {"VersionId": kwargs["VersionId"]}

    def list_object_versions(self, **kwargs):
        prefix = kwargs["Prefix"]
        entries = [
            {"Key": key, "VersionId": version, "LastModified": None}
            for (key, version), _item in self.objects.items()
            if key.startswith(prefix)
        ]
        return {"Versions": entries, "DeleteMarkers": [], "IsTruncated": False}


def test_s3_adapter_requires_versioned_bucket_and_all_public_access_blocks():
    class Unversioned(FakeS3):
        def get_bucket_versioning(self, **kwargs):
            return {"Status": "Suspended"}

    with pytest.raises(ObjectStorageError, match="versioning"):
        S3PrivateObjectStorage(client=Unversioned(), bucket="agency-evidence")

    class PublicBucket(FakeS3):
        def get_public_access_block(self, **kwargs):
            return {"PublicAccessBlockConfiguration": {"BlockPublicAcls": True}}

    with pytest.raises(ObjectStorageError, match="public access"):
        S3PrivateObjectStorage(client=PublicBucket(), bucket="agency-evidence")


def test_s3_adapter_round_trips_and_deletes_only_the_exact_encrypted_version():
    client = FakeS3()
    storage = S3PrivateObjectStorage(client=client, bucket="agency-evidence", prefix="internal/red-team")
    content = b"synthetic evidence only"
    digest = hashlib.sha256(content).hexdigest()
    receipt = storage.put_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        content=content, sha256=digest, byte_size=len(content),
    )
    assert receipt.object_key == build_object_key(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
    )
    stored_key = next(iter(client.objects))[0]
    assert stored_key.startswith("internal/red-team/")
    assert storage.head_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        object_version=receipt.object_version,
    ) == receipt
    assert storage.read_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        object_version=receipt.object_version,
    ) == content
    assert client.last_body.closed is True
    assert storage.delete_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        object_version=receipt.object_version,
    ) is True
    with pytest.raises(ObjectNotFound):
        storage.read_private(
            org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
            object_version=receipt.object_version,
        )


def test_s3_adapter_rejects_unversioned_write_receipt():
    class NullVersion(FakeS3):
        def put_object(self, **kwargs):
            return {"VersionId": "null"}

    storage = S3PrivateObjectStorage(client=NullVersion(), bucket="agency-evidence")
    content = b"evidence"
    with pytest.raises(StorageIntegrityError, match="immutable object version"):
        storage.put_private(
            org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
            content=content, sha256=hashlib.sha256(content).hexdigest(),
            byte_size=len(content),
        )



def test_s3_bucket_not_found_is_not_misreported_as_missing_evidence():
    class MissingBucket(FakeS3):
        def head_object(self, **kwargs):
            error = FakeS3Error("NoSuchBucket")
            error.response["ResponseMetadata"]["HTTPStatusCode"] = 404
            raise error

    storage = S3PrivateObjectStorage(client=MissingBucket(), bucket="agency-evidence")
    with pytest.raises(ObjectStorageError, match="metadata could not be read"):
        storage.head_private(
            org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
            object_version="version-1",
        )



def test_s3_storage_builder_stays_disabled_without_explicit_enablement():
    from types import SimpleNamespace

    assert build_red_team_evidence_storage(
        SimpleNamespace(red_team_evidence_s3_enabled=False)
    ) is None



def test_s3_adapter_round_trips_through_red_team_evidence_writer():
    from app.red_team_evidence import write_red_team_evidence

    client = FakeS3()
    storage = S3PrivateObjectStorage(
        client=client, bucket="agency-evidence", prefix="private/red-team",
    )
    receipt = write_red_team_evidence(
        storage,
        org_id=ORG,
        workspace_id=WORKSPACE,
        assessment_id="00000000-0000-0000-0000-000000000004",
        attempt_id="00000000-0000-0000-0000-000000000005",
        scenario_id="synthetic.storage-roundtrip",
        data_class="synthetic",
        evidence={"observed": "SYNTHETIC_ONLY"},
    )
    assert receipt.reference.startswith("evidence://")
    assert len(client.objects) == 1
    stored_key = next(iter(client.objects))[0]
    assert stored_key.startswith("private/red-team/")


def test_s3_inventory_lists_only_exact_workspace_versions_without_reading_objects():
    client = FakeS3()
    storage = S3PrivateObjectStorage(client=client, bucket="agency-evidence", prefix="private/red-team")
    content = b"synthetic inventory"
    digest = hashlib.sha256(content).hexdigest()
    receipt = storage.put_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        content=content, sha256=digest, byte_size=len(content),
    )
    other_workspace_key = f"private/red-team/{ORG}/00000000-0000-0000-0000-000000000099/{ARTIFACT}"
    client.objects[(other_workspace_key, "other-version")] = {
        "body": b"other tenant", "metadata": {"sha256": hashlib.sha256(b"other tenant").hexdigest()},
        "encryption": "AES256",
    }

    inventory = storage.list_private_versions(org_id=ORG, workspace_id=WORKSPACE, limit=10)

    assert inventory == (
        PrivateObjectVersion(
            artifact_id=ARTIFACT, object_version=receipt.object_version,
            is_delete_marker=False, last_modified=None,
        ),
    )
    assert client.last_body is None



def test_s3_inventory_page_exposes_truncation_and_continues_without_skipping_versions():
    second_artifact = "00000000-0000-0000-0000-000000000004"
    prefix = f"private/red-team/{ORG}/{WORKSPACE}/"
    first_key = f"{prefix}{ARTIFACT}"
    second_key = f"{prefix}{second_artifact}"

    class PagedS3(FakeS3):
        def list_object_versions(self, **kwargs):
            if "KeyMarker" not in kwargs:
                return {
                    "Versions": [{"Key": first_key, "VersionId": "v1"}],
                    "DeleteMarkers": [],
                    "IsTruncated": True,
                    "NextKeyMarker": first_key,
                    "NextVersionIdMarker": "v1",
                }
            assert kwargs["KeyMarker"] == first_key
            assert kwargs["VersionIdMarker"] == "v1"
            return {
                "Versions": [{"Key": second_key, "VersionId": "v2"}],
                "DeleteMarkers": [],
                "IsTruncated": False,
            }

    storage = S3PrivateObjectStorage(client=PagedS3(), bucket="agency-evidence", prefix="private/red-team")
    first = storage.list_private_versions_page(org_id=ORG, workspace_id=WORKSPACE, limit=1)

    assert first.is_complete is False
    assert len(first.versions) == 1
    assert first.next_key_marker == first_key
    assert first.next_version_marker == "v1"

    second = storage.list_private_versions_page(
        org_id=ORG, workspace_id=WORKSPACE, limit=1,
        key_marker=first.next_key_marker,
        version_marker=first.next_version_marker,
    )
    assert second.is_complete is True
    assert [item.artifact_id for item in second.versions] == [second_artifact]
    assert second.next_key_marker is None
    assert second.next_version_marker is None


def test_s3_legacy_inventory_refuses_to_return_a_truncated_snapshot_as_complete():
    prefix = f"private/red-team/{ORG}/{WORKSPACE}/"

    class TruncatedS3(FakeS3):
        def list_object_versions(self, **kwargs):
            return {
                "Versions": [{"Key": f"{prefix}{ARTIFACT}", "VersionId": "v1"}],
                "DeleteMarkers": [],
                "IsTruncated": True,
                "NextKeyMarker": f"{prefix}{ARTIFACT}",
                "NextVersionIdMarker": "v1",
            }

    storage = S3PrivateObjectStorage(client=TruncatedS3(), bucket="agency-evidence", prefix="private/red-team")
    with pytest.raises(StorageIntegrityError, match="incomplete"):
        storage.list_private_versions(org_id=ORG, workspace_id=WORKSPACE, limit=1)


def test_s3_inventory_rejects_truncated_page_without_valid_continuation_markers():
    class MissingMarkers(FakeS3):
        def list_object_versions(self, **kwargs):
            return {"Versions": [], "DeleteMarkers": [], "IsTruncated": True}

    storage = S3PrivateObjectStorage(client=MissingMarkers(), bucket="agency-evidence", prefix="private/red-team")
    with pytest.raises(StorageIntegrityError, match="pagination is invalid"):
        storage.list_private_versions_page(org_id=ORG, workspace_id=WORKSPACE, limit=10)


def test_s3_inventory_rejects_provider_page_larger_than_requested_bound():
    prefix = f"private/red-team/{ORG}/{WORKSPACE}/"

    class OversizedPage(FakeS3):
        def list_object_versions(self, **kwargs):
            return {
                "Versions": [
                    {"Key": f"{prefix}{ARTIFACT}", "VersionId": "v1"},
                    {"Key": f"{prefix}{ARTIFACT}", "VersionId": "v2"},
                ],
                "DeleteMarkers": [],
                "IsTruncated": False,
            }

    storage = S3PrivateObjectStorage(client=OversizedPage(), bucket="agency-evidence", prefix="private/red-team")
    with pytest.raises(StorageIntegrityError, match="exceeded"):
        storage.list_private_versions_page(org_id=ORG, workspace_id=WORKSPACE, limit=1)


def test_s3_inventory_rejects_provider_keys_outside_requested_workspace():
    class LeakyList(FakeS3):
        def list_object_versions(self, **kwargs):
            return {
                "Versions": [{
                    "Key": "private/red-team/other-org/other-workspace/00000000-0000-0000-0000-000000000099",
                    "VersionId": "version-1",
                }],
                "DeleteMarkers": [],
                "IsTruncated": False,
            }

    storage = S3PrivateObjectStorage(client=LeakyList(), bucket="agency-evidence", prefix="private/red-team")
    with pytest.raises(StorageIntegrityError, match="outside the requested workspace"):
        storage.list_private_versions(org_id=ORG, workspace_id=WORKSPACE)


def test_s3_inventory_rejects_repeated_pagination_markers():
    class RepeatingPages(FakeS3):
        def list_object_versions(self, **kwargs):
            return {
                "Versions": [], "DeleteMarkers": [], "IsTruncated": True,
                "NextKeyMarker": f"private/red-team/{ORG}/{WORKSPACE}/",
                "NextVersionIdMarker": "v1",
            }

    storage = S3PrivateObjectStorage(client=RepeatingPages(), bucket="agency-evidence", prefix="private/red-team")
    marker = f"private/red-team/{ORG}/{WORKSPACE}/"
    with pytest.raises(StorageIntegrityError, match="pagination is invalid"):
        storage.list_private_versions_page(
            org_id=ORG, workspace_id=WORKSPACE, limit=10,
            key_marker=marker, version_marker="v1",
        )



def test_workspace_scoped_storage_assumes_distinct_tagged_role_for_each_scope():
    from app.artifact_storage import WorkspaceScopedS3PrivateObjectStorage

    class FakeSTS:
        def __init__(self):
            self.calls = []

        def assume_role(self, **kwargs):
            self.calls.append(kwargs)
            number = len(self.calls)
            return {"Credentials": {
                "AccessKeyId": f"temporary-access-{number}",
                "SecretAccessKey": f"temporary-secret-{number}",
                "SessionToken": f"temporary-token-{number}",
            }}

    sts = FakeSTS()
    clients = []

    def client_factory(credentials):
        client = FakeS3()
        client.credentials = credentials
        clients.append(client)
        return client

    storage = WorkspaceScopedS3PrivateObjectStorage(
        sts_client=sts,
        role_arn="arn:aws:iam::123456789012:role/agency-os-red-team-evidence",
        external_id="agency-os-test-external-id",
        bucket="agency-evidence",
        prefix="private/red-team",
        client_factory=client_factory,
    )
    content = b"synthetic workspace evidence"
    digest = hashlib.sha256(content).hexdigest()
    storage.put_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        content=content, sha256=digest, byte_size=len(content),
    )
    other_workspace = "00000000-0000-0000-0000-000000000099"
    storage.put_private(
        org_id=ORG, workspace_id=other_workspace, artifact_id=ARTIFACT,
        content=content, sha256=digest, byte_size=len(content),
    )

    assert len(sts.calls) == 2
    assert sts.calls[0]["Tags"] == [
        {"Key": "OrgId", "Value": ORG},
        {"Key": "WorkspaceId", "Value": WORKSPACE},
        {"Key": "Purpose", "Value": "red-team-evidence"},
    ]
    assert sts.calls[1]["Tags"][1]["Value"] == other_workspace
    assert sts.calls[0]["RoleSessionName"] != sts.calls[1]["RoleSessionName"]
    assert sts.calls[0]["ExternalId"] == "agency-os-test-external-id"
    assert clients[0].credentials["SessionToken"] != clients[1].credentials["SessionToken"]
    assert len(clients[0].objects) == 1
    assert len(clients[1].objects) == 1


def test_workspace_scoped_storage_fails_closed_on_missing_assumed_credentials():
    from app.artifact_storage import WorkspaceScopedS3PrivateObjectStorage

    class BrokenSTS:
        def assume_role(self, **kwargs):
            return {"Credentials": {"AccessKeyId": "only-one-field"}}

    storage = WorkspaceScopedS3PrivateObjectStorage(
        sts_client=BrokenSTS(),
        role_arn="arn:aws:iam::123456789012:role/agency-os-red-team-evidence",
        bucket="agency-evidence",
        prefix="private/red-team",
        client_factory=lambda _credentials: FakeS3(),
    )
    with pytest.raises(ObjectStorageError, match="credentials or client"):
        storage.put_private(
            org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
            content=b"synthetic", sha256=hashlib.sha256(b"synthetic").hexdigest(),
            byte_size=9,
        )


def test_workspace_scoped_storage_uses_separate_client_artifact_purpose_tag():
    from app.artifact_storage import WorkspaceScopedS3PrivateObjectStorage

    class FakeSTS:
        def __init__(self):
            self.calls = []

        def assume_role(self, **kwargs):
            self.calls.append(kwargs)
            return {"Credentials": {
                "AccessKeyId": "temporary-access",
                "SecretAccessKey": "temporary-secret",
                "SessionToken": "temporary-token",
            }}

    sts = FakeSTS()
    storage = WorkspaceScopedS3PrivateObjectStorage(
        sts_client=sts,
        role_arn="arn:aws:iam::123456789012:role/agency-os-client-artifacts",
        bucket="agency-artifacts",
        prefix="private/client-artifacts",
        client_factory=lambda _credentials: FakeS3(),
        purpose="client-artifacts",
    )
    content = b"synthetic client artifact"
    storage.put_private(
        org_id=ORG, workspace_id=WORKSPACE, artifact_id=ARTIFACT,
        content=content, sha256=hashlib.sha256(content).hexdigest(),
        byte_size=len(content),
    )
    assert sts.calls[0]["Tags"] == [
        {"Key": "OrgId", "Value": ORG},
        {"Key": "WorkspaceId", "Value": WORKSPACE},
        {"Key": "Purpose", "Value": "client-artifacts"},
    ]
    assert "client-artifacts" in sts.calls[0]["RoleSessionName"]


def test_workspace_scoped_storage_rejects_unknown_purpose():
    from app.artifact_storage import WorkspaceScopedS3PrivateObjectStorage

    with pytest.raises(ValueError, match="purpose"):
        WorkspaceScopedS3PrivateObjectStorage(
            sts_client=object(),
            role_arn="arn:aws:iam::123456789012:role/agency-os-client-artifacts",
            bucket="agency-artifacts",
            prefix="private/client-artifacts",
            client_factory=lambda _credentials: FakeS3(),
            purpose="red-team",
        )
