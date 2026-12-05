# gVisor execution broker

This is a dedicated, opt-in broker for synthetic/public Python snippets. It hardcodes
the runtime (`runsc`), image, command, no-network policy, non-root UID, read-only
root, dropped capabilities, no-new-privileges, PID/memory/CPU/file-descriptor limits,
and bounded source/output. Callers cannot supply mounts, images, commands or Docker
options. Only this controller receives the Docker socket; API and worker do not.

Host prerequisite: install/register gVisor `runsc` with Docker, then build:
`docker build -f sandbox/Dockerfile.runtime -t agency-os-python-sandbox:local .`
Set `SANDBOX_HMAC_SECRET` to a random value of at least 32 characters. Keep this
service private and never publish 8090. Docker socket access is effectively host-root;
this controller must remain isolated, minimal and reviewed.

The broker is deliberately not exposed as an agent tool. A production OS adapter
must additionally bind calls to a live execution lease, workspace capability,
policy decision, idempotency record and audit transaction before enabling agent
access. Readiness fails closed without runsc or the local image. Actual isolation
is unverified until runsc tests run on the target host. Nonce replay protection is
process-local; deploy exactly one broker instance and add durable nonce storage
before horizontal scaling or relying on replay protection across restarts.
