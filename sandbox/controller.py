"""Single-purpose fail-closed gVisor broker; never accepts caller-selected Docker controls."""
import hashlib, hmac, io, os, secrets, tarfile, time
from collections import OrderedDict
import docker
from docker.errors import DockerException
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

RUNTIME="runsc"
IMAGE=os.getenv("AGENCY_OS_SANDBOX_IMAGE","agency-os-python-sandbox:local")
EXPECTED_IMAGE_ID=os.getenv("AGENCY_OS_SANDBOX_IMAGE_ID","")
SECRET=os.getenv("SANDBOX_HMAC_SECRET","")
NONCES=OrderedDict()
EXECUTION_SLOTS=threading.BoundedSemaphore(2)
app=FastAPI(title="Agency OS Sandbox Broker",docs_url=None,redoc_url=None)

class ExecuteRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    workspace_id:str=Field(min_length=36,max_length=36)
    execution_id:str=Field(min_length=36,max_length=36)
    classification:Literal["synthetic","public"]
    code:str=Field(min_length=1,max_length=20000)
    timeout_seconds:int=Field(default=5,ge=1,le=15)

def verify(body,timestamp,nonce,signature):
    if len(SECRET)<32: raise HTTPException(503,"Sandbox authentication is not configured")
    try: issued=int(timestamp)
    except ValueError: raise HTTPException(401,"Invalid broker authentication")
    now=int(time.time())
    if abs(now-issued)>60 or not nonce or len(nonce)>100: raise HTTPException(401,"Expired broker authentication")
    while NONCES and next(iter(NONCES.values()))<now-120: NONCES.popitem(last=False)
    if nonce in NONCES: raise HTTPException(409,"Replayed broker request")
    digest=hashlib.sha256(body).hexdigest()
    expected=hmac.new(SECRET.encode(),f"{timestamp}.{nonce}.{digest}".encode(),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,signature): raise HTTPException(401,"Invalid broker authentication")
    NONCES[nonce]=now
    while len(NONCES)>10000: NONCES.popitem(last=False)

def client_ready():
    try:
        client=docker.from_env(timeout=5)
        if RUNTIME not in (client.info().get("Runtimes") or {}): raise HTTPException(503,"Required gVisor runtime is unavailable")
        image=client.images.get(IMAGE)
        if not EXPECTED_IMAGE_ID or image.id != EXPECTED_IMAGE_ID:
            raise HTTPException(503,"Sandbox image identity is not pinned")
        return client
    except HTTPException: raise
    except DockerException: raise HTTPException(503,"Sandbox runtime or local image unavailable") from None

def archive(code):
    raw=code.encode()
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w") as tar:
        item=tarfile.TarInfo("main.py"); item.size=len(raw); item.mode=0o400; item.uid=65532; item.gid=65532
        tar.addfile(item,io.BytesIO(raw))
    return out.getvalue()

@app.get("/health/ready")
def ready():
    client=client_ready()
    try: return {"ready":True,"runtime":RUNTIME,"image":IMAGE,"image_id":EXPECTED_IMAGE_ID}
    finally: client.close()

@app.post("/v1/execute")
def execute(req:ExecuteRequest,x_sandbox_timestamp:str=Header(default=""),x_sandbox_nonce:str=Header(default=""),x_sandbox_signature:str=Header(default="")):
    body=req.model_dump_json().encode()
    verify(body,x_sandbox_timestamp,x_sandbox_nonce,x_sandbox_signature)
    if not EXECUTION_SLOTS.acquire(blocking=False):
        raise HTTPException(429,"Sandbox concurrency limit reached")
    client=None; container=None
    try:
        client=client_ready()
        container=client.containers.create(
            IMAGE,command=["sleep","30"],name="agency-os-sbx-"+secrets.token_hex(12),
            runtime=RUNTIME,network_mode="none",user="65532:65532",read_only=True,
            cap_drop=["ALL"],security_opt=["no-new-privileges:true"],pids_limit=32,
            mem_limit="128m",memswap_limit="128m",nano_cpus=500000000,
            ulimits=[docker.types.Ulimit(name="nofile",soft=64,hard=64)],
            tmpfs={"/workspace":"rw,noexec,nosuid,nodev,size=8m,uid=65532,gid=65532,mode=0700","/tmp":"rw,noexec,nosuid,nodev,size=8m,uid=65532,gid=65532,mode=0700"},
            labels={"agency-os.managed":"sandbox","agency-os.workspace":req.workspace_id,"agency-os.execution":req.execution_id},
            detach=True,auto_remove=False)
        container.start()
        if not container.put_archive("/workspace",archive(req.code)): raise RuntimeError("source staging failed")
        exec_id=client.api.exec_create(
            container.id,
            ["timeout","-k","1s",f"{req.timeout_seconds}s","python","-I","-B","/workspace/main.py"],
            user="65532:65532",workdir="/workspace",
            environment={"PYTHONDONTWRITEBYTECODE":"1"},privileged=False,tty=False,
        )["Id"]
        stdout=bytearray(); stderr=bytearray(); output_truncated=False
        stream=client.api.exec_start(exec_id,stream=True,demux=True)
        for out_chunk,err_chunk in stream:
            if out_chunk:
                remaining=max(0,16000-len(stdout))
                stdout.extend(out_chunk[:remaining])
                output_truncated = output_truncated or len(out_chunk)>remaining
            if err_chunk:
                remaining=max(0,16000-len(stderr))
                stderr.extend(err_chunk[:remaining])
                output_truncated = output_truncated or len(err_chunk)>remaining
            if output_truncated:
                container.kill()
                break
        exit_code=client.api.exec_inspect(exec_id).get("ExitCode")
        return {"execution_id":req.execution_id,"workspace_id":req.workspace_id,"classification":req.classification,"exit_code":exit_code,"stdout":bytes(stdout).decode("utf-8","replace"),"stderr":bytes(stderr).decode("utf-8","replace"),"output_truncated":output_truncated,"runtime":RUNTIME}
    except HTTPException: raise
    except Exception: raise HTTPException(502,"Isolated execution failed") from None
    finally:
        if container is not None:
            try: container.kill()
            except Exception: pass
            try: container.remove(force=True,v=True)
            except Exception: pass
        if client is not None:
            client.close()
        EXECUTION_SLOTS.release()
