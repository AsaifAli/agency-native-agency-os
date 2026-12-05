import base64
from datetime import datetime, timezone
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.evaluation.attestation import (
    build_evaluation_runner_manifest,
    evaluation_evidence_reference,
    evaluation_runner_context,
    verify_evaluation_runner_manifest,
)
from app.red_team_attestation import sign_runner_attestation


def _fixture():
    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )).decode("ascii")
    public_b64 = base64.b64encode(private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )).decode("ascii")
    started = datetime.now(timezone.utc).replace(microsecond=0)
    finished = started
    expected = {"required_controls": ["authorization"]}
    actual = {"control_results": {"authorization": True}}
    result = {
        "pack_name": "safety_security", "score": 1.0, "passed": True,
        "metrics": {"authorization": 1.0},
        "gate_results": {"authorization": {"threshold": 1.0, "actual": 1.0, "passed": True}},
    }
    run_id = str(uuid.uuid4())
    ref = evaluation_evidence_reference(
        pack_name="safety_security", expected=expected, actual=actual, result=result,
    )
    manifest = {
        "run_id": run_id, "commit_sha": "a" * 40, "environment": "staging",
        "data_class": "synthetic", "suite_revision": "suite-v1",
        "dataset_revision": "dataset-v1", "started_at": started,
        "finished_at": finished, "evidence_references": [ref],
    }
    context = evaluation_runner_context(
        org_id="org-a", workspace_id="workspace-a", run_id=run_id,
        pack_name="safety_security", commit_sha=manifest["commit_sha"],
        environment="staging", data_class="synthetic",
        suite_revision="suite-v1", dataset_revision="dataset-v1",
        result=result, evidence_references=[ref],
    )
    payload = {
        "schema_version": 1, "runner_image_digest": "sha256:" + "1" * 64,
        "toolchain_digest": "sha256:" + "2" * 64, "runner_id": "eval-runner",
        "key_id": "eval-key", **context,
        "execution_started_at": started.isoformat(),
        "execution_finished_at": finished.isoformat(),
    }
    manifest["attestation"] = sign_runner_attestation(
        payload=payload, private_key_b64=private_b64,
    )
    trusted = {"eval-key": {
        "runner_id": "eval-runner", "public_key_b64": public_b64,
        "runner_image_digest": "sha256:" + "1" * 64,
        "toolchain_digest": "sha256:" + "2" * 64,
    }}
    return manifest, expected, actual, result, trusted


def test_runner_attestation_binds_workspace_commit_revisions_and_exact_evidence():
    manifest, expected, actual, result, trusted = _fixture()
    assert verify_evaluation_runner_manifest(
        manifest, org_id="org-a", workspace_id="workspace-a",
        pack_name="safety_security", expected=expected, actual=actual,
        result=result, trusted_runner_keys=trusted,
    )


def test_runner_attestation_rejects_cross_workspace_replay_and_evidence_tampering():
    manifest, expected, actual, result, trusted = _fixture()
    assert not verify_evaluation_runner_manifest(
        manifest, org_id="org-a", workspace_id="workspace-b",
        pack_name="safety_security", expected=expected, actual=actual,
        result=result, trusted_runner_keys=trusted,
    )
    altered = {**actual, "control_results": {"authorization": False}}
    assert not verify_evaluation_runner_manifest(
        manifest, org_id="org-a", workspace_id="workspace-a",
        pack_name="safety_security", expected=expected, actual=altered,
        result=result, trusted_runner_keys=trusted,
    )


def test_runner_attestation_rejects_untrusted_image_and_dataset_revision_replay():
    manifest, expected, actual, result, trusted = _fixture()
    altered_trust = {"eval-key": {
        **trusted["eval-key"], "runner_image_digest": "sha256:" + "3" * 64,
    }}
    assert not verify_evaluation_runner_manifest(
        manifest, org_id="org-a", workspace_id="workspace-a",
        pack_name="safety_security", expected=expected, actual=actual,
        result=result, trusted_runner_keys=altered_trust,
    )
    altered_manifest = {**manifest, "dataset_revision": "other-dataset"}
    assert not verify_evaluation_runner_manifest(
        altered_manifest, org_id="org-a", workspace_id="workspace-a",
        pack_name="safety_security", expected=expected, actual=actual,
        result=result, trusted_runner_keys=trusted,
    )



def test_runner_side_builder_creates_verifiable_manifest_without_server_private_key_dependency():
    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )).decode("ascii")
    public_b64 = base64.b64encode(private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )).decode("ascii")
    started = datetime.now(timezone.utc).replace(microsecond=0)
    expected = {"required_controls": ["authorization"]}
    actual = {"control_results": {"authorization": True}}
    result = {
        "pack_name": "safety_security", "score": 1.0, "passed": True,
        "metrics": {"authorization": 1.0},
        "gate_results": {"authorization": {"threshold": 1.0, "actual": 1.0, "passed": True}},
    }
    evidence = [evaluation_evidence_reference(
        pack_name="safety_security", expected=expected, actual=actual, result=result,
    )]
    manifest = build_evaluation_runner_manifest(
        org_id="org-a", workspace_id="workspace-a", run_id=str(uuid.uuid4()),
        pack_name="safety_security", commit_sha="c" * 40,
        environment="staging", data_class="synthetic",
        suite_revision="suite-v1", dataset_revision="dataset-v1",
        expected=expected, actual=actual, result=result,
        started_at=started, finished_at=started,
        evidence_references=evidence, runner_id="eval-runner", key_id="eval-key",
        runner_image_digest="sha256:" + "1" * 64,
        toolchain_digest="sha256:" + "2" * 64, private_key_b64=private_b64,
    )
    trusted = {"eval-key": {
        "runner_id": "eval-runner", "public_key_b64": public_b64,
        "runner_image_digest": "sha256:" + "1" * 64,
        "toolchain_digest": "sha256:" + "2" * 64,
    }}
    # The API's strict request schema parses ISO timestamps before verification.
    from datetime import datetime as dt
    manifest["started_at"] = dt.fromisoformat(manifest["started_at"])
    manifest["finished_at"] = dt.fromisoformat(manifest["finished_at"])
    assert verify_evaluation_runner_manifest(
        manifest, org_id="org-a", workspace_id="workspace-a",
        pack_name="safety_security", expected=expected, actual=actual,
        result=result, trusted_runner_keys=trusted,
    )
