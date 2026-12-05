"""OS worker adapter for the isolated gVisor broker."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.integrations.runtime import (
    AgentRuntime,
    ExecutionRequest,
    ExecutionResult,
    RuntimeExecutionError,
    RuntimeLeaseLost,
    RuntimeNotConfiguredError,
    RuntimeCancelled,
    RuntimePaused,
)


class SandboxRuntime(AgentRuntime):
    def start(self, request: ExecutionRequest) -> ExecutionResult:
        classification = getattr(request.data_class, "value", request.data_class)
        if classification not in {"synthetic", "public"}:
            raise RuntimeNotConfiguredError(
                "Sandbox execution is limited to synthetic/public data."
            )
        if not request.execution_id or not request.lease_check or request.lease_check() is not True:
            raise RuntimeLeaseLost("Execution lease is not active.")

        metadata = request.request_metadata if isinstance(request.request_metadata, dict) else {}
        code = metadata.get("sandbox_code")
        if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > 20_000:
            raise RuntimeExecutionError("A bounded sandbox_code value is required in execution metadata.")

        parsed = urlparse(settings.sandbox_controller_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"host.docker.internal", "localhost", "127.0.0.1"}
            or parsed.port != 8090
            or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or parsed.username or parsed.password
        ):
            raise RuntimeNotConfiguredError(
                "Sandbox controller URL must be a private host-gateway HTTP origin."
            )
        secret = settings.sandbox_hmac_secret or ""
        if len(secret) < 32:
            raise RuntimeNotConfiguredError("Sandbox broker authentication is not configured.")

        timeout_seconds = settings.sandbox_timeout_seconds
        if request.deadline_at is not None:
            deadline = request.deadline_at
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining < 1:
                raise RuntimeExecutionError("OS execution deadline elapsed before sandbox dispatch.")
            timeout_seconds = max(1, min(timeout_seconds, int(remaining)))

        payload = {
            "workspace_id": request.workspace_id,
            "execution_id": request.execution_id,
            "classification": classification,
            "code": code,
            "timeout_seconds": timeout_seconds,
        }
        body = json.dumps(
            payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        timestamp = str(int(time.time()))
        nonce = secrets.token_urlsafe(24)
        digest = hashlib.sha256(body).hexdigest()
        signature = hmac.new(
            secret.encode("utf-8"),
            f"{timestamp}.{nonce}.{digest}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if request.control_check:
            control = request.control_check()
            if control == "cancel":
                raise RuntimeCancelled("OS cancellation requested before sandbox dispatch.")
            if control == "pause":
                raise RuntimePaused("OS pause requested before sandbox dispatch.")

        try:
            response = httpx.post(
                settings.sandbox_controller_url.rstrip("/") + "/v1/execute",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Sandbox-Timestamp": timestamp,
                    "X-Sandbox-Nonce": nonce,
                    "X-Sandbox-Signature": signature,
                },
                timeout=httpx.Timeout(timeout_seconds + 8, connect=3),
                follow_redirects=False,
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError):
            raise RuntimeExecutionError("Isolated sandbox broker request failed.") from None

        if request.lease_check() is not True:
            raise RuntimeLeaseLost("Execution lease was lost during sandbox execution.")
        if request.control_check:
            control = request.control_check()
            if control == "cancel":
                raise RuntimeCancelled("OS cancellation arrived during sandbox execution.")
            if control == "pause":
                raise RuntimePaused("OS pause arrived during sandbox execution.")
        if (
            not isinstance(result, dict)
            or result.get("execution_id") != request.execution_id
            or result.get("workspace_id") != request.workspace_id
            or result.get("classification") != classification
            or result.get("runtime") != "runsc"
            or isinstance(result.get("exit_code"), bool)
            or not isinstance(result.get("exit_code"), int)
            or not isinstance(result.get("stdout"), str)
            or not isinstance(result.get("stderr"), str)
        ):
            raise RuntimeExecutionError("Sandbox receipt did not match the active execution.")

        detail = json.dumps(
            {
                "exit_code": result["exit_code"],
                "stdout": result["stdout"][:6000],
                "stderr": result["stderr"][:6000],
                "output_truncated": bool(result.get("output_truncated")),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if result["exit_code"] != 0 or result.get("output_truncated"):
            raise RuntimeExecutionError("Sandbox program exited unsuccessfully or exceeded output limits.")
        return ExecutionResult(
            "agency_os_gvisor", request.execution_id, "succeeded", detail,
        )
