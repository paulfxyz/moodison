"""Which cell a campaign belongs to.

Order of truth (first hit wins):
1. the `campaign_map` table (set by the campaign factory or by hand),
2. the cell already stored on the campaign,
3. a window name `<BRAND>_<platform>_W<n>_<CELL>_...`, with a 2-4 capital-letter brand prefix such as
   `NR` (the window part is skipped, so W10 is never a cell),
4. a factory name `MO|g|pkg|CC|moment|aud|lang|angle|v1|<cell_id>` (last field),
5. the legacy pattern: a letter and two digits between underscores, never `W<digits>`.
Set MOODISON_CELL_REGEX (one capture group) to replace steps 3 and 5 for another naming scheme.
"""
from __future__ import annotations

import os
import re

_WINDOW = re.compile(r"^[A-Z]{2,4}_[A-Za-z]+_W\d+_([A-Za-z0-9]+)")
_LEGACY = re.compile(r"(?:^|_)(?!W\d)([A-Z]\d{2})(?:_|$)")
_CUSTOM = os.environ.get("MOODISON_CELL_REGEX")


def cell_from_name(name: str | None) -> str | None:
    if not name:
        return None
    if _CUSTOM:
        m = re.search(_CUSTOM, name)
        return m.group(1) if m else None
    m = _WINDOW.match(name)
    if m:
        return m.group(1)
    if name.startswith("MO|"):
        last = name.rsplit("|", 1)[-1]
        return last or None
    m = _LEGACY.search(name)
    return m.group(1) if m else None


def resolve(con, campaign_id: str, name: str | None, stored: str | None = None) -> str | None:
    r = con.execute("select cell from campaign_map where campaign_id=?", (campaign_id,)).fetchone()
    if r:
        return r["cell"]
    return stored or cell_from_name(name)
