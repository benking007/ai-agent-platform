"""The in-repo harness must stay mappable onto the open-source contracts.

``opensource/packages/invstbot-contracts`` is standard-library only, so it is
imported straight from the source tree. When a surface or run status is added
here, extend the mapping below (and the contracts, if the concept is public).
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

CONTRACTS_SRC = (
    Path(__file__).resolve().parents[3] / "opensource" / "packages" / "invstbot-contracts" / "src"
)
sys.path.insert(0, str(CONTRACTS_SRC))

from invstbot_contracts import RunStatus, Surface, Usage  # noqa: E402

from app.agent_harness import AgentRunStatus, AgentSurface  # noqa: E402
from app.agent_types import AgentResult  # noqa: E402

SURFACE_MAP = {
    AgentSurface.CHAT: Surface.BOT_CHAT,
    AgentSurface.MYBOT: Surface.BOT_CHAT,
    AgentSurface.AUTOMATION: Surface.ROUTINE,
    AgentSurface.MICROAPP_BUILD: Surface.MICROAPP_BUILD,
}


class OpenSourceContractParityTest(unittest.TestCase):
    def test_every_surface_maps_to_a_public_surface(self) -> None:
        self.assertEqual(set(SURFACE_MAP), set(AgentSurface))

    def test_run_statuses_are_public_statuses(self) -> None:
        public = {status.value for status in RunStatus}
        self.assertLessEqual({status.value for status in AgentRunStatus}, public)

    def test_usage_fields_exist_in_runtime_usage(self) -> None:
        runtime_usage = AgentResult(answer="").usage
        for field in Usage.__dataclass_fields__:
            self.assertIn(field, runtime_usage)


if __name__ == "__main__":
    unittest.main()
