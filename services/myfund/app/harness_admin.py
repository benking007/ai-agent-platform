"""Administrator aggregate view for main/child harness configuration."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from .automation_admin import automation_config_response
from .automation_config import get_automation_config_document
from .automation_policy import automation_tool_group_metadata
from .chat_gate_config import get_chat_gate_config_document
from .micro_research_config import get_micro_research_config_document
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/harness-config", tags=["harness-config"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


@router.get("")
def get_admin_harness_config(_admin: AdminUser) -> dict[str, Any]:
    """Return chat, automation and micro research configuration documents."""
    automation_document = get_automation_config_document()
    return {
        "chat_gate": get_chat_gate_config_document().to_dict(),
        "automation_engine": automation_config_response(automation_document),
        "micro_research": get_micro_research_config_document(),
        "tool_groups": automation_tool_group_metadata(
            automation_document.config.tool_groups
        ),
    }
