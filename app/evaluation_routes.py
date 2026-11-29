"""Evaluation Harness API routes.

Kept as a router so the same governed endpoints can be mounted in the API
and exercised by focused Revenue/Delivery integration tests.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.audit import record_event
from app.auth import Principal, get_principal, require_membership, require_role, require_workspace_access_from_context
from app.db import get_db
from app.evaluation_service import evaluate as evaluate_pack, catalog as evaluation_catalog
from app.models import EvaluationRun, Role, Task
from app.schemas import EvaluationCreate, EvaluationOut

router = APIRouter()


def _workspace_in_org(db: Session, org_id: str, workspace_id: str):
    return require_workspace_access_from_context(org_id, workspace_id, db)


@router.get("/v1/evaluations/packs")
def list_evaluation_packs(
    org_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)
    return {"packs": evaluation_catalog()}


@router.post(
    "/v1/orgs/{org_id}/evaluations",
    response_model=EvaluationOut,
    status_code=201,
)
def create_evaluation(
    org_id: str,
    body: EvaluationCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator, Role.reviewer})
    _workspace_in_org(db, org_id, body.workspace_id)

    if body.task_id:
        task = db.query(Task).filter_by(
            id=body.task_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
        ).first()
        if not task:
            raise HTTPException(404, "Task not found")

    try:
        result = evaluate_pack(body.pack_name, body.expected, body.actual)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc

    run = EvaluationRun(
        org_id=org_id,
        workspace_id=body.workspace_id,
        task_id=body.task_id,
        pack_name=result["pack_name"],
        score=result["score"],
        passed=result["passed"],
        metrics=result["metrics"],
        gate_results=result["gate_results"],
        evidence_trust="self_reported",
        created_by=p.user.id,
    )
    db.add(run)
    db.flush()
    record_event(
        db, org_id, p.user.id, "evaluation.completed", "evaluation",
        run.id, body.workspace_id,
        {"pack": run.pack_name, "score": run.score, "passed": run.passed},
    )
    db.commit()
    db.refresh(run)
    return run


@router.get(
    "/v1/orgs/{org_id}/evaluations",
    response_model=list[EvaluationOut],
)
def list_evaluations(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator, Role.reviewer})
    _workspace_in_org(db, org_id, workspace_id)
    return (
        db.query(EvaluationRun)
        .filter_by(org_id=org_id, workspace_id=workspace_id)
        .order_by(EvaluationRun.created_at.desc())
        .limit(500)
        .all()
    )
