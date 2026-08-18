"""OnePage pytest 收集规则：UI 验收默认不收集。"""

from __future__ import annotations

import os

collect_ignore: list[str] = []
if os.environ.get("ONEPAGE_UI_TESTS") != "1":
    collect_ignore.extend(
        [
            "test_acceptance2_ui.py",
            "test_acceptance3_ui.py",
        ]
    )
