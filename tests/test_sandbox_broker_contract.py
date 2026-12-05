from pathlib import Path

def test_broker_hardcodes_isolation_controls():
    source=Path("sandbox/controller.py").read_text()
    for marker in ['RUNTIME="runsc"','runtime=RUNTIME','network_mode="none"','read_only=True','cap_drop=["ALL"]','pids_limit=32','mem_limit="128m"','user="65532:65532"']:
        assert marker in source
    assert "req.mounts" not in source and "req.image" not in source and "req.command" not in source

def test_broker_fails_closed_without_runtime_or_secret():
    source=Path("sandbox/controller.py").read_text()
    assert 'if len(SECRET)<32' in source
    assert 'if RUNTIME not in (client.info().get("Runtimes") or {})' in source
