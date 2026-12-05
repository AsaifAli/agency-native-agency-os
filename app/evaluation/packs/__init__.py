from .base import EvalPack
from .rag import PACK as RAG_PACK
from .agent_workflow import PACK as AGENT_WORKFLOW_PACK
from .safety_security import PACK as SAFETY_SECURITY_PACK
from .regression import PACK as REGRESSION_PACK
from .red_team import PACK as AI_RED_TEAM_PACK
from .completion_verification import PACK as COMPLETION_VERIFICATION_PACK

PACKS = {
    pack.name: pack
    for pack in (
        RAG_PACK,
        AGENT_WORKFLOW_PACK,
        SAFETY_SECURITY_PACK,
        REGRESSION_PACK,
        AI_RED_TEAM_PACK,
        COMPLETION_VERIFICATION_PACK,
    )
}
