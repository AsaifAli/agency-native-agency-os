"""Immutable Agent version API contracts."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agent_registry_service import validate_runtime_config


class AgentVersionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    department: str = Field(min_length=1, max_length=100)
    instructions: str = Field(default="", max_length=50000)
    runtime: Literal["claude_managed_agents", "mock"]
    data_class: Literal["synthetic", "public", "commercial", "confidential", "regulated"]
    runtime_config: dict = Field(default_factory=dict)
    change_reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_runtime_options(self):
        validate_runtime_config(self.runtime, self.runtime_config)
        if self.runtime_config.get("native_research") is True and self.data_class not in {"public", "synthetic"}:
            raise ValueError("native_research is restricted to public or synthetic Agent data classes")
        if any(item["type"] == "custom" for item in self.runtime_config.get("skills", [])) and self.data_class not in {"public", "synthetic"}:
            raise ValueError("custom Claude Skills are restricted to public or synthetic Agent data classes")
        if self.runtime_config.get("multiagent") is not None and self.data_class not in {"public", "synthetic"}:
            raise ValueError("Claude multiagent execution is restricted to public or synthetic Agent data classes")
        return self


class AgentVersionAction(BaseModel):
    approval_id: str = Field(min_length=1, max_length=36)


class AgentVersionRollback(BaseModel):
    approval_id: str = Field(min_length=1, max_length=36)
    change_reason: str = Field(min_length=1, max_length=500)


class AgentVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    agent_id: str
    version_number: int
    name: str
    department: str
    instructions: str
    runtime: str
    data_class: str
    runtime_config: dict
    config_sha256: str
    change_reason: str
    created_by: str | None
    created_at: datetime
    is_active: bool
