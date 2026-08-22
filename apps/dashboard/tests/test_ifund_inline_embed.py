"""Integration contract for embedding iFund in the system dashboard."""

from __future__ import annotations

import os
import unittest
from pathlib import Path


DASHBOARD_DIR = Path(__file__).resolve().parents[1]
WORKSPACE_DIR = DASHBOARD_DIR.parents[2]
IFUND_FRONTEND_DIR = Path(
    os.environ.get("IFUND_FRONTEND_DIR", WORKSPACE_DIR / "ifund" / "frontend")
)


class IfundInlineEmbedTest(unittest.TestCase):
    def test_dashboard_uses_inline_mount_without_iframe(self) -> None:
        index_html = (DASHBOARD_DIR / "static" / "index.html").read_text()
        ifund_section = index_html.split('id="page-ifund"', 1)[1].split("</section>", 1)[0]

        self.assertIn('id="ifund-root"', ifund_section)
        self.assertNotIn("<iframe", ifund_section)

        loader = (
            DASHBOARD_DIR / "static" / "findata" / "page_ifund.js"
        ).read_text()
        self.assertIn("import('/ifund/assets/ifund-embed.js')", loader)
        self.assertIn("mountIfundApp", loader)
        self.assertIn("/ifund/assets/ifund.css", loader)

    def test_ifund_exposes_memory_router_embed_entry(self) -> None:
        embed_source = (IFUND_FRONTEND_DIR / "src" / "embed.tsx").read_text()
        self.assertIn("createMemoryRouter", embed_source)
        self.assertIn("<EmbeddedApp router={router} detailChannel={detailChannel} />", embed_source)
        self.assertIn("detailChannel", embed_source)
        self.assertIn("export function mountIfundApp", embed_source)

        vite_config = (IFUND_FRONTEND_DIR / "vite.config.ts").read_text()
        self.assertIn("'ifund-embed'", vite_config)
        self.assertIn("assets/[name].js", vite_config)
        self.assertIn("assets/ifund.css", vite_config)

        built_embed = (
            IFUND_FRONTEND_DIR.parent / "backend" / "static" / "assets" / "ifund-embed.js"
        ).read_text()
        self.assertIn("mountIfundApp", built_embed)


if __name__ == "__main__":
    unittest.main()
