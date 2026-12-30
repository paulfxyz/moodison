"""Company brain: one Markdown file of facts the models may use (offer, audience, claims, exclusions, voice).

Ported from Madison's company-brain idea, reduced to a single file. Models may quote only what is in it.
The skills/ folder holds the prompts; each one is a Markdown file with a short header.
"""
from __future__ import annotations

import os
from pathlib import Path

SKILLS = Path(__file__).parent / "skills"


def brain_path() -> Path:
    return Path(os.environ.get("MOODISON_BRAIN", "company_brain.md"))


def load_brain() -> str:
    p = brain_path()
    if p.exists():
        return p.read_text()
    ex = Path(__file__).resolve().parent.parent / "examples" / "company_brain.md"
    return ex.read_text() if ex.exists() else ""


def skill(name: str) -> str:
    p = SKILLS / f"{name}.md"
    if not p.exists():
        raise KeyError(f"no skill {name!r}; have: {', '.join(list_skills())}")
    return p.read_text()


def list_skills() -> list[str]:
    return sorted(p.stem for p in SKILLS.glob("*.md"))


def system_prompt(name: str) -> str:
    return skill(name) + "\n\n# Company brain\n\n" + load_brain()
