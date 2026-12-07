import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERN = re.compile(r"""api_key\s*=\s*['"][A-Za-z0-9_-]{16,}""", re.IGNORECASE)
SELF = Path(__file__).resolve()


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8")
    return [p for p in out.split("\0") if p]


def test_env_file_not_tracked():
    assert ".env" not in _tracked_files()


def test_no_secrets_in_repo():
    offenders = []
    for rel in _tracked_files():
        path = ROOT / rel
        if not path.is_file() or path.resolve() == SELF:
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue  # binary
        text = data.decode("utf-8", errors="ignore")
        if PATTERN.search(text):
            offenders.append(rel)
    assert not offenders, f"possible hard-coded secrets in: {offenders}"
