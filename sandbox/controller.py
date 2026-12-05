"""Single-purpose fail-closed gVisor broker; never accepts caller-selected Docker controls."""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import secrets
import tarfile
import threading
import time
from collections import OrderedDict

import docker
from docker.errors import DockerException
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from typing import Literal

RUNTIME = "runsc"
IMAGE = os.getenv("AGENCY_OS_SANDBOX_IMAGE", "agency-os-python-sandbox:local")
EXPECTED_IMAGE_ID = os.getenv("AGENCY_OS_SANDBOX_IMAGE_ID", "")
SECRET = os.getenv("SANDBOX_HMAC_SECRET", "")
MAX_BODY_BYTES = 25_000
MAX_OUTPUT_BYTES = 16_000
NONCES: OrderedDict[str, int] = OrderedDict()
NONCE_LOCK = threading.Lock()
EXECUTION_SLOTS = threading.BoundedSemaphore(2)

app = FastAPI(title="Agency OS Sandbox Broker", docs_url=None, redoc_url=None)


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(min_length=36, max_length=36)
    execution_id: str = Field(min_length=36, max_length=36)
    classification: Literal["synthetic", "public"]
    code: str = Field(min_length=1, max_length=20_000)
    timeout_seconds: int = Field(default=5, ge=1, le=15)


def verify(body: bytes, timestamp: str, nonce: str, signature: str) -> None:
    if len(SECRET) < 32:
        raise HTTPException(503, "Sandbox authentication is not configured")
    try:
        issued = int(timestamp)
    except (TypeError, ValueError):
        raise HTTPException(401, "Invalid broker authentication") from None
    now = int(time.time())
    if abs(now - issued) > 60 or not nonce or len(nonce) > 100:
        raise HTTPException(401, "Expired broker authentication")
    digest = hashlib.sha256(body).hexdigest()
    expected = hmac.new(
        SECRET.encode(),
        f"{timestamp}.{nonce}.{digest}".encode(),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid broker authentication")
    # One process is deliberately supported. The lock makes nonce check+insert
    # atomic against concurrent requests; horizontal scaling needs shared storage.
    with NONCE_LOCK:
        while NONCES and next(iter(NONCES.values())) < now - 120:
            NONCES.popitem(last=False)
        if nonce in NONCES:
            raise HTTPException(409, "Replayed broker request")
        NONCES[nonce] = now
        while len(NONCES) > 10_000:
            NONCES.popitem(last=False)


def client_ready():
    try:
        client = docker.from_env(timeout=30)
        if RUNTIME not in (client.info().get("Runtimes") or {}):
            client.close()
            raise HTTPException(503, "Required gVisor runtime is unavailable")
        image = client.images.get(IMAGE)
        if not EXPECTED_IMAGE_ID or image.id != EXPECTED_IMAGE_ID:
            client.close()
            raise HTTPException(503, "Sandbox image identity is not pinned")
        return client
    except HTTPException:
        raise
    except DockerException:
        raise HTTPException(503, "Sandbox runtime or local image unavailable") from None


def archive(code: str) -> bytes:
    raw = code.encode("utf-8")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        item = tarfile.TarInfo("main.py")
        item.size = len(raw)
        item.mode = 0o400
        item.uid = 65532
        item.gid = 65532
        tar.addfile(item, io.BytesIO(raw))
    return out.getvalue()


@app.get("/health/ready")
def ready():
    client = client_ready()
    try:
        return {"ready": True, "runtime": RUNTIME, "image": IMAGE, "image_id": EXPECTED_IMAGE_ID}
    finally:
        client.close()


@app.post("/v1/execute")
async def execute(
    request: Request,
    x_sandbox_timestamp: str = Header(default=""),
    x_sandbox_nonce: str = Header(default=""),
    x_sandbox_signature: str = Header(default=""),
):
    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        try:
            if int(declared_length) < 1 or int(declared_length) > MAX_BODY_BYTES:
                raise HTTPException(413, "Sandbox request exceeds its size limit")
        except ValueError:
            raise HTTPException(400, "Invalid content length") from None
    body = await request.body()
    if not body or len(body) > MAX_BODY_BYTES:
        raise HTTPException(413, "Sandbox request exceeds its size limit")
    verify(body, x_sandbox_timestamp, x_sandbox_nonce, x_sandbox_signature)
    try:
        req = ExecuteRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Sandbox request schema is invalid") from None

    if not EXECUTION_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Sandbox concurrency limit reached")

    client = None
    container = None
    try:
        client = client_ready()
        container = client.containers.create(
            IMAGE,
            command=["sleep", "30"],
            name="agency-os-sbx-" + secrets.token_hex(12),
            runtime=RUNTIME,
            network_mode="none",
            user="65532:65532",
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            pids_limit=32,
            mem_limit="128m",
            memswap_limit="128m",
            nano_cpus=500_000_000,
            ulimits=[docker.types.Ulimit(name="nofile", soft=64, hard=64)],
            tmpfs={
                "/workspace": "rw,noexec,nosuid,nodev,size=8m,uid=65532,gid=65532,mode=0700",
                "/tmp": "rw,noexec,nosuid,nodev,size=8m,uid=65532,gid=65532,mode=0700",
            },
            labels={
                "agency-os.managed": "sandbox",
                "agency-os.workspace": req.workspace_id,
                "agency-os.execution": req.execution_id,
            },
            detach=True,
            auto_remove=False,
        )
        container.start()
        if not container.put_archive("/workspace", archive(req.code)):
            raise RuntimeError("source staging failed")

        exec_id = client.api.exec_create(
            container.id,
            [
                "/usr/bin/timeout", "--signal=TERM", "--kill-after=1s",
                f"{req.timeout_seconds}s", "python", "-I", "-B", "/workspace/main.py",
            ],
            user="65532:65532",
            workdir="/workspace",
            environment={"PYTHONDONTWRITEBYTECODE": "1"},
            privileged=False,
            tty=False,
        )["Id"]

        stdout = bytearray()
        stderr = bytearray()
        output_truncated = False
        stream = client.api.exec_start(exec_id, stream=True, demux=True)
        for out_chunk, err_chunk in stream:
            if out_chunk:
                remaining = max(0, MAX_OUTPUT_BYTES - len(stdout))
                stdout.extend(out_chunk[:remaining])
                output_truncated = output_truncated or len(out_chunk) > remaining
            if err_chunk:
                remaining = max(0, MAX_OUTPUT_BYTES - len(stderr))
                stderr.extend(err_chunk[:remaining])
                output_truncated = output_truncated or len(err_chunk) > remaining
            if output_truncated:
                container.kill()
                break

        exit_code = client.api.exec_inspect(exec_id).get("ExitCode")
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            raise RuntimeError("sandbox process returned no exit status")
        return {
            "execution_id": req.execution_id,
            "workspace_id": req.workspace_id,
            "classification": req.classification,
            "exit_code": exit_code,
            "stdout": bytes(stdout).decode("utf-8", "replace"),
            "stderr": bytes(stderr).decode("utf-8", "replace"),
            "output_truncated": output_truncated,
            "runtime": RUNTIME,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Isolated execution failed") from None
    finally:
        if container is not None:
            try:
                container.kill()
            except Exception:
                pass
            try:
                container.remove(force=True, v=True)
            except Exception:
                pass
        if client is not None:
            client.close()
        EXECUTION_SLOTS.release()
