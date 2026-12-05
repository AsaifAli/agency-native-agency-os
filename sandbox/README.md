# gVisor execution broker

The OS worker uses a dedicated, host-run broker. It does not mount the Docker
socket into API or worker containers, and Docker socket access is not added to
Compose. The broker itself requires access to the host Docker Engine (which is
effectively host-root); run it as a dedicated host service account with Docker
socket permission, restrict inbound port 8090 to the Compose bridge/host-only
interface with the host firewall, and do not expose it publicly.

## Host setup

1. Install and register gVisor `runsc` with the host Docker daemon.
2. Build the fixed local runtime image:

```sh
docker build -f sandbox/Dockerfile.runtime -t agency-os-python-sandbox:local .
python3 -m venv .venv-sandbox
. .venv-sandbox/bin/activate
pip install -r sandbox/requirements.txt
export SANDBOX_HMAC_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export AGENCY_OS_SANDBOX_IMAGE=agency-os-python-sandbox:local
export AGENCY_OS_SANDBOX_IMAGE_ID="$(docker image inspect --format='{{.Id}}' agency-os-python-sandbox:local)"
uvicorn sandbox.controller:app --host 0.0.0.0 --port 8090
```

Set `SANDBOX_HMAC_SECRET` in the root Compose `.env` and set
`SANDBOX_BROKER_AUTH_CONFIGURED=true` there as a non-secret readiness signal.
Set `SANDBOX_RUNTIME_ENABLED=true` only after the host broker is running and
`/health/ready` reports runsc and the exact image ID available. The API receives
only the readiness boolean; the HMAC secret is injected into the worker only.
The worker connects through `host.docker.internal:8090`; Compose adds the host-gateway mapping for both API and worker. Bind the host broker to the Docker host-gateway interface where possible, and enforce a host firewall allowlist for the Compose bridge only. Do not expose port 8090 to the public network.

## Isolation controls

The broker accepts only authenticated, bounded Python source for synthetic/public
classification. Callers cannot choose an image, runtime, command, mount, network,
user, capability, resource limit or environment. Each invocation creates and
destroys a fresh container with fixed `runsc`, no network, non-root UID, read-only
root, dropped capabilities, no-new-privileges, bounded CPU/memory/PIDs/file
descriptors, bounded execution time and output. The controller alone can call the
Docker Engine; API and worker cannot.

The worker adapter binds execution to the OS lease before and after dispatch,
enforces the OS deadline and data classification, signs broker requests, and
persists results through the normal execution lifecycle. Source is removed from
execution metadata on success, terminal failure, cancellation and lease recovery;
it remains only while a retry is still authorized.

The broker verifies the exact local image ID on every readiness/execution check; rebuilds require updating `AGENCY_OS_SANDBOX_IMAGE_ID`. It also caps concurrent executions at two and streams/caps output before buffering it. The broker's nonce replay cache is process-local. Deploy one broker instance only;
durable nonce/idempotency storage is required before horizontal scaling. This is
not a claim of hostile-code isolation until runsc is installed and runtime tests
are executed on the actual host.
