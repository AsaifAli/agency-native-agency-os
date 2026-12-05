from pathlib import Path


def test_broker_hardcodes_isolation_controls_and_no_caller_docker_options():
    source = Path("sandbox/controller.py").read_text()
    for marker in (
        'RUNTIME = "runsc"', "runtime=RUNTIME", 'network_mode="none"',
        "read_only=True", 'cap_drop=["ALL"]', "pids_limit=32",
        'mem_limit="128m"', 'user="65532:65532"',
    ):
        assert marker in source
    assert "req.mounts" not in source and "req.image" not in source and "req.command" not in source


def test_broker_fails_closed_without_runtime_or_pinned_image():
    source = Path("sandbox/controller.py").read_text()
    assert 'if len(SECRET) < 32' in source
    assert 'if RUNTIME not in (client.info().get("Runtimes") or {})' in source
    assert 'if not EXPECTED_IMAGE_ID or image.id != EXPECTED_IMAGE_ID' in source


def test_broker_authenticates_exact_raw_request_and_serializes_nonce_replay_check():
    source = Path("sandbox/controller.py").read_text()
    assert "body = await request.body()" in source
    assert "verify(body," in source
    assert "with NONCE_LOCK:" in source
    assert "MAX_BODY_BYTES = 25_000" in source


def test_sandbox_runtime_binds_receipt_to_execution_workspace_and_lease():
    source = Path("app/integrations/sandbox_runtime.py").read_text()
    assert "request.lease_check() is not True" in source
    assert 'result.get("execution_id") != request.execution_id' in source
    assert 'result.get("workspace_id") != request.workspace_id' in source
    assert 'result.get("runtime") != "runsc"' in source
    assert 'classification not in {"synthetic", "public"}' in source


def test_compose_routes_worker_to_host_broker_without_docker_socket():
    source = Path("docker-compose.yml").read_text()
    assert "SANDBOX_CONTROLLER_URL: http://host.docker.internal:8090" in source
    assert "host.docker.internal:host-gateway" in source
    assert "/var/run/docker.sock" not in source
