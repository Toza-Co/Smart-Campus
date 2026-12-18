"""No real tunnel URL, key or token in the repository (Tasks 1.8 / 1.10).

Scans the tracked files (``git ls-files``; a filtered walk when git is not
available) for live tunnel hosts and well-known token formats. Failures name
the file and the kind of match only, never the matched text, so the test
itself cannot leak a secret into CI logs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
HOSTING_DOC = REPO_ROOT / "docs" / "teams_bot_hosting.md"

# Placeholder hosts that may appear in docs and examples.
ALLOWED_TUNNEL_LABELS = {"your-tunnel"}

TUNNEL_HOST = re.compile(
    r"https?://([a-z0-9-]+)\."
    r"(?:ngrok-free\.(?:dev|app)|ngrok\.(?:io|app|dev)|ngrok-free\.pizza"
    r"|trycloudflare\.com|loca\.lt|serveo\.net|devtunnels\.ms)",
    re.IGNORECASE,
)
TOKEN_PATTERNS = {
    "openai-style key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{20,}"),
    "hugging face token": re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    "ngrok authtoken": re.compile(r"\b[0-9][A-Za-z0-9]{24,28}_[A-Za-z0-9]{18,24}\b"),
    "github token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    "azure bot client secret": re.compile(
        r"\b[A-Za-z0-9_~.-]{3}8Q~[A-Za-z0-9_~.-]{31,34}"
    ),
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "raw"}
SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".xlsx",
    ".docx",
    ".pptx",
    ".zip",
    ".gz",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp4",
    ".pt",
    ".bin",
    ".onnx",
}


def _tracked_files() -> list[Path]:
    git = shutil.which("git")
    if git and (REPO_ROOT / ".git").exists():
        try:
            out = subprocess.run(
                [git, "-C", str(REPO_ROOT), "ls-files", "-z"],
                check=True,
                capture_output=True,
            ).stdout.decode("utf-8")
            return [REPO_ROOT / p for p in out.split("\0") if p]
        except (subprocess.CalledProcessError, UnicodeDecodeError):
            pass
    files = []
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP_DIRS and (d == ".github" or not d.startswith("."))
        ]
        for name in filenames:
            if name == ".env" or (name.startswith(".env.") and "example" not in name):
                continue  # local, untracked secrets files
            files.append(Path(dirpath) / name)
    return files


def _text_files() -> list[tuple[str, str]]:
    result = []
    for path in _tracked_files():
        if path.suffix.lower() in SKIP_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        result.append((path.relative_to(REPO_ROOT).as_posix(), text))
    return result


def test_no_live_tunnel_urls_in_the_repository() -> None:
    findings = [
        f"{name}: tunnel host"
        for name, text in _text_files()
        for match in TUNNEL_HOST.finditer(text)
        if match.group(1).lower() not in ALLOWED_TUNNEL_LABELS
    ]
    assert findings == []


def test_no_known_token_formats_in_the_repository() -> None:
    findings = [
        f"{name}: {kind}"
        for name, text in _text_files()
        for kind, pattern in TOKEN_PATTERNS.items()
        if pattern.search(text)
    ]
    assert findings == []


@pytest.mark.parametrize(
    "path", ["docs/teams_bot_hosting.md", "docs/llm_kubernetes.md", ".env.example"]
)
def test_llm_key_assignments_are_placeholders(path: str) -> None:
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    for match in re.finditer(r"LLM_API_KEY\s*[=:]\s*['\"]?([^'\"\s]*)", text):
        value = match.group(1)
        assert (
            value == ""
            or value.startswith("<")
            or any(m in value.lower() for m in ("placeholder", "change_me", "your_"))
        ), f"{path}: LLM_API_KEY is not a placeholder"


def test_hosting_doc_uses_only_placeholder_or_local_urls() -> None:
    text = HOSTING_DOC.read_text(encoding="utf-8")
    for match in re.finditer(r"https?://[^\s)`'\"]+", text):
        url = match.group(0)
        assert "<" in url or re.match(
            r"https?://(localhost|127\.0\.0\.1)[:/]", url
        ), "docs/teams_bot_hosting.md: non-placeholder URL"


def test_hosting_doc_keeps_open_items_marked_tbd() -> None:
    text = HOSTING_DOC.read_text(encoding="utf-8")
    assert "Azure for Students works with the Nile email | TBD" in text
    assert "TBD (Free expected)" in text
    assert "to be decided with the doctor and it" in text.lower()
    assert (
        "Not applicable: LLM runs on Colab. Speed depends on the GPU Colab "
        "assigns each session." in text
    )
    owners = text.split("## Owners", 1)[1].split("\n## ", 1)[0]
    rows = [r for r in owners.splitlines() if r.startswith("| ") and "---" not in r][1:]
    assert rows and all(r.rstrip().endswith("| TBD |") for r in rows)
