import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_boundary", ROOT / "scripts" / "check_boundary.py")
check_boundary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_boundary)


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_open_source_tree_is_clean():
    assert check_boundary.find_problems(ROOT) == []


def test_checker_catches_violations(tmp_path):
    private_backend = "my" + "fund"
    write(tmp_path, "packages/invstbot-contracts/src/invstbot_contracts/bad.py",
          "import httpx\nfrom invstbot_toolbus import ToolBus\n")
    write(tmp_path, "packages/invstbot-toolbus/src/invstbot_toolbus/x.py", f"from app.{private_backend} import x\n")
    write(tmp_path, "selfhost/src/invstbot_selfhost/conf.py", 'KEY = "sk-' + "a" * 30 + '"\n')
    write(tmp_path, "docs/notes.md", "-----BEGIN RSA " + "PRIVATE KEY-----\n")
    problems = "\n".join(check_boundary.find_problems(tmp_path))
    assert "imports 'httpx'" in problems
    assert "imports 'invstbot_toolbus'" in problems
    assert "imports 'app'" in problems
    assert f"private name '{private_backend}'" in problems
    assert "API-key-shaped string outside tests/" in problems
    assert "credential-shaped string" in problems
