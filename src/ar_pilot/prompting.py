"""Prompt loading and rendering."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


def load_prompt(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def render(template: str, **kwargs) -> str:
    return re.sub(r"\{(\w+)\}", lambda match: str(kwargs.get(match[1], match[0])), template)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
