"""The campaign factory: from an angle grammar to thousands of penny campaigns, safely.

    template (axes x networks x constraints)
      -> enumerate (stratified sample above `max_enumerate`) -> constraint filter
      -> pairwise-coverage selection (angle limits) -> stable cell ids -> dedupe (fingerprint + shingles)
      -> names + UTMs -> sharding across ad accounts -> immutable batch manifest (sha256)
      -> human approval quoting the hash -> create PAUSED -> verify -> canary 5% -> 25% -> 100% -> live
      -> retire

Nothing here spends money by itself. Creation is paused; every release stage needs a person who quotes
the manifest hash, at least `stage_hours` since the previous stage, and passing halt checks. Resumes go
through the safety kernel (caps, fail-closed) like any other increase. Full guide: docs/factory.md.

Template (TOML or JSON):

    id = "canada-family"
    version = 1
    networks = ["google", "meta"]
    daily_budget = 5.0
    cpa_cap = 18.0
    max_cells = 120
    [axes]
    package = ["ca4", "ca5"]
    country = ["CA", "US"]
    moment = ["holidays", "spring-break"]
    audience = ["family", "couples"]
    language = ["en", "fr"]
    angle = ["value", "no-roaming-bill", "four-lines-one-price"]
    [[exclude]]               # drop combinations that match every key
    country = "US"
    language = "fr"
    [copy]
    headline = "{package} eSIM for {audience} trips to {country}"
"""
from __future__ import annotations

import base64
import hashlib
import itertools
import json
import math
import re

import numpy as np

from . import clock
from .db import one, rows, tx

AXES = ("package", "country", "moment", "audience", "language", "angle")
NET_CODE = {"google": "g", "microsoft": "ms", "meta": "m", "reddit": "r", "tiktok": "t", "linkedin": "li", "pinterest": "p"}
STATES = ("draft", "approved", "created_paused", "verified", "canary", "live", "retiring", "retired", "failed", "halted")


# ----------------------------------------------------------------- templates
def parse_template(text_or_dict) -> dict:
    """Read a template from TOML, JSON or a dict and normalise it."""
    if isinstance(text_or_dict, dict):
        t = dict(text_or_dict)
    else:
        txt = text_or_dict.strip()
        if txt.startswith("{"):
            t = json.loads(txt)
        else:
            import tomllib
            t = tomllib.loads(txt)
    if not t.get("id") or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", t["id"]):
        raise ValueError("template id: lowercase letters, digits and dashes, up to 40 characters")
    axes = t.get("axes") or {}
    for a in AXES:
        v = axes.get(a) or [""]
        axes[a] = [str(x) for x in (v if isinstance(v, list) else [v])]
    t["axes"] = axes
    t["version"] = int(t.get("version") or 1)
    t["networks"] = [n.lower() for n in (t.get("networks") or ["google"])]
    t["exclude"] = t.get("exclude") or []
    t["daily_budget"] = float(t.get("daily_budget") or 5.0)
    if t.get("cpa_cap") is None:
        raise ValueError("template needs a cpa_cap")
    return t


def save_template(con, t: dict) -> None:
    con.execute("insert or replace into templates values(?,?,?,?)",
                (t["id"], t["version"], json.dumps(t, sort_keys=True), clock.iso()))


def _matches(combo: dict, rule: dict) -> bool:
    for k, v in rule.items():
        vals = v if isinstance(v, list) else [v]
        if str(combo.get(k)) not in [str(x) for x in vals]:
            return False
    return True


# ----------------------------------------------------------------- identity
def cell_id(t: dict, combo: dict) -> str:
    """Stable cell identity: the same axes from the same template version always give the same id."""
    canon = json.dumps({"t": t["id"], "v": t["version"], **{a: combo[a] for a in AXES}, "network": combo["network"]},
                       sort_keys=True, separators=(",", ":"))
    return "c" + base64.b32encode(hashlib.sha256(canon.encode()).digest()).decode().lower()[:12]


def fingerprint(combo: dict) -> str:
    """What the auction sees: the same network, package, country, moment, audience, language and angle are one
    campaign, whichever template produced them."""
    return hashlib.sha256("|".join([combo["network"]] + [combo[a].lower() for a in AXES]).encode()).hexdigest()[:20]


def slot(combo: dict) -> tuple:
    """Campaigns in one slot compete in the same auction; only the angle differs."""
    return (combo["network"],) + tuple(combo[a] for a in AXES if a != "angle")


def shingles(text: str, k: int = 3) -> set:
    w = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(w[i:i + k]) for i in range(max(len(w) - k + 1, 1))}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


def render(t: dict, combo: dict) -> dict:
    out = {}
    for k, v in (t.get("copy") or {}).items():
        try:
            out[k] = str(v).format(**combo)
        except (KeyError, IndexError, ValueError):
            out[k] = str(v)
    return out


def _short(x: str, n: int) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "", x.replace(" ", "-"))[:n]


def campaign_name(t: dict, combo: dict, cid: str) -> str:
    """MO|<net>|<pkg>|<CC>|<moment>|<aud>|<lang>|<angle>|v<n>|<cell_id>, at most 120 characters.
    The cell id is always last and whole, so cells.cell_from_name can read it back."""
    parts = [NET_CODE.get(combo["network"], combo["network"][:2]), _short(combo["package"], 16), _short(combo["country"], 3).upper(),
             _short(combo["moment"], 16), _short(combo["audience"], 14), _short(combo["language"], 5), _short(combo["angle"], 24)]
    name = "MO|" + "|".join(parts) + f"|v{t['version']}|{cid}"
    while len(name) > 120:
        i = max(range(1, len(parts)), key=lambda j: len(parts[j]))
        parts[i] = parts[i][:-1]
        name = "MO|" + "|".join(parts) + f"|v{t['version']}|{cid}"
    return name


def utm(combo: dict, name: str, cid: str) -> dict:
    medium = "cpc" if combo["network"] in ("google", "microsoft") else "paid_social"
    return {"utm_source": combo["network"], "utm_medium": medium, "utm_campaign": name, "utm_content": combo["angle"],
            "utm_term": cid}


# ----------------------------------------------------------------- generation
def enumerate_combos(t: dict, max_enumerate: int, seed: int = 7) -> tuple[list[dict], int]:
    """All combinations (or a stratified random sample above max_enumerate). Returns (combos, full size)."""
    axes = [t["axes"][a] for a in AXES] + [t["networks"]]
    keys = list(AXES) + ["network"]
    size = math.prod(len(a) for a in axes)
    if size <= max_enumerate:
        combos = [dict(zip(keys, c)) for c in itertools.product(*axes)]
    else:
        rng = np.random.default_rng(seed)
        idx = np.unique(rng.integers(0, size, size=max_enumerate * 2))[:max_enumerate] if size > 2 ** 62 else \
            rng.choice(size, size=max_enumerate, replace=False)
        radix = [len(a) for a in axes]
        combos = []
        for i in np.sort(idx):
            i = int(i)
            c = {}
            for k, a, r in zip(reversed(keys), reversed(axes), reversed(radix)):
                c[k] = a[i % r]
                i //= r
            combos.append({k: c[k] for k in keys})
        # stratify: every level of every axis appears at least once
        for k, a in zip(keys, axes):
            seen = {c[k] for c in combos}
            for lv in a:
                if lv not in seen and combos:
                    combos.append({**combos[len(combos) // 2], k: lv})
    return [c for c in combos if not any(_matches(c, r) for r in t["exclude"])], size


def select(combos: list[dict], n: int, max_angle_share: float, max_angles_per_slot: int) -> list[dict]:
    """Greedy pairwise coverage: each pick covers the most not-yet-covered (axis level, axis level) pairs.
    Respects the angle share (no angle above max_angle_share of the batch, once the batch has 10 cells)
    and at most `max_angles_per_slot` angles per auction slot. Vectorised over candidates."""
    if not combos or n <= 0:
        return []
    keys = list(AXES) + ["network"]
    pairs = list(itertools.combinations(range(len(keys)), 2))
    codes = {}
    cols = []
    for c in combos:
        cols.append([codes.setdefault((k, c[k]), len(codes)) for k in keys])
    M = np.array(cols, dtype=np.int64)
    V = len(codes)
    P = np.stack([M[:, i] * V + M[:, j] for i, j in pairs], axis=1)        # pair ids per candidate
    covered = np.zeros(V * V, dtype=bool)
    taken = np.zeros(len(combos), dtype=bool)
    angle_n: dict = {}
    slot_n: dict = {}
    out = []
    slots = [slot(c) for c in combos]
    # with k angles no angle can be below 1/k of the batch; allow 50% headroom over an even split
    n_angles = len({c["angle"] for c in combos})
    max_angle_share = max(max_angle_share, 1.5 / max(n_angles, 1))
    for _ in range(min(n, len(combos))):
        score = (~covered[P]).sum(axis=1).astype(float)
        score[taken] = -1
        for _try in range(len(combos)):
            i = int(np.argmax(score))
            if score[i] < 0:
                return out
            a = combos[i]["angle"]
            ok_angle = len(out) < 10 or (angle_n.get(a, 0) + 1) / (len(out) + 1) <= max_angle_share
            ok_slot = slot_n.get(slots[i], 0) < max_angles_per_slot
            if ok_angle and ok_slot:
                break
            score[i] = -1
        else:
            return out
        if score[i] < 0:
            return out
        taken[i] = True
        covered[P[i]] = True
        angle_n[a] = angle_n.get(a, 0) + 1
        slot_n[slots[i]] = slot_n.get(slots[i], 0) + 1
        out.append(combos[i])
    return out


# ----------------------------------------------------------------- sharding
def account_fill(con, network: str) -> dict:
    """{account: (active campaigns, max_active)} for one network."""
    out = {}
    for a in rows(con, "select * from ad_accounts where network=? and status='active'", (network,)):
        n = one(con, "select count(*) n from campaigns where account=? and coalesce(status,'') not in ('removed','deleted')",
                (a["account_id"],))["n"]
        n += one(con, "select count(*) n from factory_cells where account=? and state in ('draft','approved')",
                 (a["account_id"],))["n"]
        out[a["account_id"]] = (n, a["max_active"] or 10 ** 9)
    return out


def shard(cid: str, fills: dict, max_fill: float) -> str | None:
    """Rendezvous hashing: the account with the highest hash(cell, account) among those under max_fill.
    Stable: adding an account moves only the cells that now prefer it."""
    best, best_h = None, -1
    for acc, (n, cap) in fills.items():
        if n + 1 > max_fill * cap:
            continue
        h = int(hashlib.sha256(f"{cid}|{acc}".encode()).hexdigest()[:12], 16)
        if h > best_h:
            best, best_h = acc, h
    return best


# ----------------------------------------------------------------- batches
def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def manifest_hash(manifest: dict) -> str:
    return hashlib.sha256(canonical(manifest).encode()).hexdigest()


def limits_ok(con, networks, max_age_days: int) -> list[str]:
    """Launches need network limits verified within max_age_days (min budget, campaigns per account...)."""
    bad = []
    for n in networks:
        r = one(con, "select * from network_limits where network=?", (n,))
        if not r or not r["verified_at"]:
            bad.append(f"{n}: network limits not recorded: verify them against current docs first")
        elif (clock.now() - clock.parse(r["verified_at"])).days > max_age_days:
            bad.append(f"{n}: network limits last verified {r['verified_at'][:10]}: check again")
    return bad


def build_batch(con, template, s: dict | None = None, max_cells: int | None = None, actor: str = "moodison") -> dict:
    """Generate cells from a template and store them as one draft batch with an immutable manifest."""
    from .config import load as load_settings
    from .safety import audit, overdelivery
    s = s or load_settings(con)
    F = s["factory"]
    t = parse_template(template)
    save_template(con, t)
    want = min(int(max_cells or t.get("max_cells") or F["max_cells_per_batch"]), F["max_cells_per_batch"])
    combos, size = enumerate_combos(t, F["max_enumerate"])
    # dedupe against everything the factory already made (same auction = same campaign)
    have = {r["fingerprint"] for r in rows(con, "select fingerprint from factory_cells where state not in ('retired','failed')")}
    fresh = [c for c in combos if fingerprint(c) not in have]
    picked = select(fresh, want * 2, F["max_angle_share"], F["max_angles_per_slot"])
    cells, skipped = [], {"duplicate": len(combos) - len(fresh), "near_duplicate_copy": 0, "no_account": 0,
                          "below_network_min": 0}
    by_slot: dict = {}
    limits = {r["network"]: r for r in rows(con, "select * from network_limits")}
    fills = {n: account_fill(con, n) for n in t["networks"]}
    for c in picked:
        if len(cells) >= want:
            break
        cid = cell_id(t, c)
        copy = render(t, c)
        sh = shingles(" ".join(copy.values()) or " ".join(c[a] for a in AXES))
        if any(jaccard(sh, o) >= F["shingle_jaccard"] for o in by_slot.get(slot(c), [])) and copy:
            skipped["near_duplicate_copy"] += 1
            continue
        lim = limits.get(c["network"]) or {}
        budget = max(t["daily_budget"], s["allocator"]["floor"])
        if lim.get("min_daily") and budget < lim["min_daily"]:
            skipped["below_network_min"] += 1
            continue
        acc = shard(cid, fills[c["network"]], F["account_fill"]) if fills[c["network"]] else ""
        if acc is None:
            skipped["no_account"] += 1
            continue
        if acc:
            n, cap = fills[c["network"]][acc]
            fills[c["network"]][acc] = (n + 1, cap)
        by_slot.setdefault(slot(c), []).append(sh)
        name = campaign_name(t, c, cid)
        cells.append({"cell_id": cid, "network": c["network"], "account": acc, "name": name, "axes": {a: c[a] for a in AXES},
                      "daily_budget": round(budget, 2), "cpa_cap": float(t["cpa_cap"]), "utm": utm(c, name, cid),
                      "copy": copy, "fingerprint": fingerprint(c)})
    cells.sort(key=lambda x: x["cell_id"])
    max_daily = round(sum(x["daily_budget"] * overdelivery(x["network"], s) for x in cells), 2)
    manifest = {"template": {"id": t["id"], "version": t["version"]}, "cells": cells, "count": len(cells),
                "budget_per_day": round(sum(x["daily_budget"] for x in cells), 2), "worst_case_per_day": max_daily,
                "canary": F["canary"], "created_at": clock.iso()}
    h = manifest_hash(manifest)
    bid = "b" + h[:10]
    with tx(con):
        con.execute("insert into batches(id, kind, template_id, manifest, manifest_hash, state, stage, cells, max_daily, created_at)"
                    " values(?,?,?,?,?,?,?,?,?,?)", (bid, "launch", t["id"], canonical(manifest), h, "draft", 0, len(cells),
                                                     max_daily, clock.iso()))
        for x in cells:
            con.execute("insert into factory_cells(cell_id, template_id, template_version, axes, network, account, name, utm,"
                        " fingerprint, daily_budget, state, batch_id, created_at, updated_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (x["cell_id"], t["id"], t["version"], canonical(x["axes"]), x["network"], x["account"], x["name"],
                         canonical(x["utm"]), x["fingerprint"], x["daily_budget"], "draft", bid, clock.iso(), clock.iso()))
    audit(con, actor, "batch.drafted", bid, {"cells": len(cells), "hash": h, "skipped": skipped})
    return {"batch_id": bid, "manifest_hash": h, "cells": len(cells), "space": size, "candidates": len(combos),
            "skipped": skipped, "budget_per_day": manifest["budget_per_day"], "worst_case_per_day": max_daily}


def verify_manifest(con, batch_id: str) -> bool:
    """The stored manifest still hashes to the stored hash, and every cell row still matches it."""
    b = one(con, "select * from batches where id=?", (batch_id,))
    if not b:
        return False
    m = json.loads(b["manifest"])
    if manifest_hash(m) != b["manifest_hash"]:
        return False
    stored = {r["cell_id"]: r for r in rows(con, "select * from factory_cells where batch_id=?", (batch_id,))}
    for x in m["cells"]:
        r = stored.get(x["cell_id"])
        if not r or r["name"] != x["name"] or abs((r["daily_budget"] or 0) - x["daily_budget"]) > 1e-9 or r["account"] != x["account"]:
            return False
    return len(stored) == len(m["cells"])


def approve_batch(con, batch_id: str, actor: str, quoted_hash: str, s: dict | None = None) -> dict:
    """A person approves the exact manifest they read: the quoted hash must match. Queues paused creation."""
    from .config import load as load_settings
    from .jobs import enqueue
    from .safety import audit
    s = s or load_settings(con)
    b = one(con, "select * from batches where id=?", (batch_id,))
    if not b:
        return {"ok": False, "error": "no such batch"}
    if b["state"] != "draft":
        return {"ok": False, "error": f"batch is {b['state']}"}
    if not quoted_hash or quoted_hash != b["manifest_hash"]:
        return {"ok": False, "error": "the quoted hash does not match the manifest: read it again"}
    if not verify_manifest(con, batch_id):
        return {"ok": False, "error": "manifest or cells changed since drafting: draft a new batch"}
    m = json.loads(b["manifest"])
    bad = limits_ok(con, {x["network"] for x in m["cells"]}, s["factory"]["limits_max_age_days"])
    if bad:
        return {"ok": False, "error": "; ".join(bad)}
    with tx(con):
        con.execute("update batches set state='approved', approved_by=?, approved_at=?, approved_hash=? where id=? and state='draft'",
                    (actor, clock.iso(), quoted_hash, batch_id))
        con.execute("update factory_cells set state='approved', updated_at=? where batch_id=?", (clock.iso(), batch_id))
        for x in m["cells"]:
            enqueue(con, "create", x["network"], x["account"], {"cell_id": x["cell_id"], "batch_id": batch_id},
                    f"create|{batch_id}|{x['cell_id']}", batch_id)
    audit(con, actor, "batch.approved", batch_id, {"hash": quoted_hash, "cells": len(m["cells"])})
    return {"ok": True, "batch_id": batch_id, "queued": len(m["cells"])}


def create_cell(con, adapter, cell_id: str) -> dict:
    """Job executor for 'create': make the campaign paused, map it to its cell, register the cell."""
    fc = one(con, "select * from factory_cells where cell_id=?", (cell_id,))
    if not fc or fc["state"] not in ("approved",):
        return {"ok": True, "skipped": f"cell is {fc['state'] if fc else 'missing'}"}
    b = one(con, "select manifest from batches where id=?", (fc["batch_id"],))
    spec = next(x for x in json.loads(b["manifest"])["cells"] if x["cell_id"] == cell_id)
    res = adapter.create_campaign(spec, f"create|{cell_id}")
    with tx(con):
        con.execute("insert or replace into campaign_map values(?,?,?,?)", (res.external_id, cell_id, "factory", clock.iso()))
        ax = spec["axes"]
        con.execute("insert or ignore into cells(cell, play, country, pack, cpa_cap, daily_cap, moment, audience, language, angle,"
                    " network, template_id, state, created_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cell_id, f"{ax['package']} {ax['angle']}", ax["country"], ax["package"], spec["cpa_cap"],
                     round(spec["daily_budget"] * 2, 2), ax["moment"], ax["audience"], ax["language"], ax["angle"],
                     spec["network"], fc["template_id"], "created_paused", clock.iso()))
        con.execute("update campaigns set cell=? where id=?", (cell_id, res.external_id))
        con.execute("update factory_cells set state='created_paused', campaign_id=?, updated_at=? where cell_id=?",
                    (res.external_id, clock.iso(), cell_id))
    return {"ok": True, "campaign_id": res.external_id}


def verify_batch(con, adapter, batch_id: str) -> dict:
    """Every created campaign exists, is paused and has the manifest budget. Moves the batch to 'verified'."""
    from .safety import audit
    cells = rows(con, "select * from factory_cells where batch_id=?", (batch_id,))
    bad, ok = [], 0
    for c in cells:
        if c["state"] != "created_paused":
            if c["state"] not in ("verified",):
                bad.append(f"{c['cell_id']}: {c['state']}")
            continue
        st = adapter.get_campaign(c["campaign_id"]) if c["campaign_id"] else None
        if not st or st.status != "paused" or abs((st.daily_budget or 0) - c["daily_budget"]) > 0.01:
            bad.append(f"{c['cell_id']}: not paused at ${c['daily_budget']:.2f}")
            continue
        con.execute("update factory_cells set state='verified', updated_at=? where cell_id=?", (clock.iso(), c["cell_id"]))
        ok += 1
    if not bad:
        con.execute("update batches set state='verified', stage_at=? where id=?", (clock.iso(), batch_id))
    audit(con, "moodison", "batch.verified" if not bad else "batch.verify_failed", batch_id, {"ok": ok, "bad": bad[:20]})
    return {"ok": not bad, "verified": ok, "problems": bad}


def halt_reasons(con, batch_id: str, s: dict) -> list[str]:
    """Stop the release when creation errors, disapprovals or exposure run high."""
    F = s["factory"]
    cells = rows(con, "select state, campaign_id from factory_cells where batch_id=?", (batch_id,))
    n = max(len(cells), 1)
    out = []
    failed = sum(1 for c in cells if c["state"] == "failed")
    if failed / n > F["halt_create_errors"]:
        out.append(f"{failed} of {n} creations failed")
    dis = one(con, "select count(*) n from campaigns where id in (select campaign_id from factory_cells where batch_id=?)"
                   " and status in ('disapproved','rejected')", (batch_id,))["n"]
    if dis / n > F["halt_disapprovals"]:
        out.append(f"{dis} of {n} campaigns disapproved")
    from .safety import exposure
    ex = exposure(con, s)
    w = ex["levels"].get(f"window:{ex['window']}") if ex["window"] else None
    if w and w["share"] and w["share"] >= F["halt_exposure_share"]:
        out.append(f"window exposure at {w['share']:.0%} of its cap")
    return out


def advance(con, adapter, batch_id: str, actor: str, quoted_hash: str, s: dict | None = None) -> dict:
    """Release the next canary stage (5% -> 25% -> 100%). Each stage needs a person quoting the hash,
    `stage_hours` since the previous stage, no halt reason, and room under every cap (fail closed)."""
    from .config import load as load_settings
    from .jobs import enqueue
    from .safety import audit
    s = s or load_settings(con)
    F = s["factory"]
    b = one(con, "select * from batches where id=?", (batch_id,))
    if not b or b["state"] not in ("verified", "canary"):
        return {"ok": False, "error": f"batch is {b['state'] if b else 'missing'}: verify it first"}
    if quoted_hash != b["manifest_hash"] or not verify_manifest(con, batch_id):
        return {"ok": False, "error": "the quoted hash does not match the manifest"}
    stage = b["stage"] or 0
    if stage >= len(F["canary"]):
        return {"ok": False, "error": "already fully released"}
    if stage > 0 and b["stage_at"] and (clock.now() - clock.parse(b["stage_at"])).total_seconds() < F["stage_hours"] * 3600:
        return {"ok": False, "error": f"wait {F['stage_hours']} hours between stages"}
    halt = halt_reasons(con, batch_id, s)
    if halt:
        con.execute("update batches set state='halted', halted=? where id=?", ("; ".join(halt), batch_id))
        audit(con, actor, "batch.halted", batch_id, {"why": halt})
        return {"ok": False, "error": "halted: " + "; ".join(halt)}
    cells = sorted(rows(con, "select * from factory_cells where batch_id=? and state in ('verified','canary','live')", (batch_id,)),
                   key=lambda c: hashlib.sha256(c["cell_id"].encode()).hexdigest())
    frac = F["canary"][stage]
    target = len(cells) if frac >= 1 else min(len(cells), max(F["canary_min_cells"], math.ceil(frac * len(cells))))
    release = [c for c in cells[:target] if c["state"] == "verified"]
    with tx(con):
        for c in release:
            enqueue(con, "resume", c["network"], c["account"], {"cell_id": c["cell_id"], "campaign_id": c["campaign_id"],
                                                                 "actor": actor}, f"resume|{batch_id}|{c['cell_id']}", batch_id)
            con.execute("update factory_cells set state=?, updated_at=? where cell_id=?",
                        ("live" if frac >= 1 else "canary", clock.iso(), c["cell_id"]))
        if frac >= 1:
            con.execute("update factory_cells set state='live', live_at=coalesce(live_at, ?) where batch_id=? and state='canary'",
                        (clock.iso(), batch_id))
        con.execute("update batches set state=?, stage=?, stage_at=? where id=?",
                    ("live" if frac >= 1 else "canary", stage + 1, clock.iso(), batch_id))
    audit(con, actor, "batch.stage", batch_id, {"stage": stage + 1, "share": frac, "released": len(release)})
    return {"ok": True, "stage": stage + 1, "share": frac, "released": len(release), "of": len(cells)}


def resume_cell(con, adapter, payload: dict) -> dict:
    """Job executor for 'resume': through the safety kernel (caps, fail closed), approved by the batch approver."""
    from . import safety
    cid = payload["campaign_id"]
    p = safety.propose(con, adapter, action="resume", campaign_id=cid, reason=f"canary release of {payload['cell_id']}",
                       check_id="factory", kind="performance", actor=payload.get("actor", "factory"))
    if "blocked" in p:
        return {"ok": False, "blocked": p["blocked"]}
    r = safety.approve(con, p["id"], payload.get("actor", "factory"), adapter)
    if r["status"] == "applied":
        con.execute("update factory_cells set live_at=coalesce(live_at, ?) where cell_id=?", (clock.iso(), payload["cell_id"]))
    return {"ok": r["status"] == "applied", **r}


def in_learning(con, campaign_id: str) -> bool:
    """A factory campaign is in its network's learning phase for `learning_days` after going live.
    Performance budget changes wait (they reset learning); safety cuts and pauses never wait."""
    r = one(con, "select f.live_at, l.learning_days from factory_cells f left join network_limits l on l.network=f.network"
                 " where f.campaign_id=?", (campaign_id,))
    if not r or not r["live_at"] or not r["learning_days"]:
        return False
    return (clock.now() - clock.parse(r["live_at"])).days < r["learning_days"]


def retire(con, cell_ids: list[str], reason: str, actor: str) -> dict:
    """Pause and retire cells (queued as 'stop' jobs, the highest priority)."""
    from .jobs import enqueue
    from .safety import audit
    n = 0
    with tx(con):
        for cid in cell_ids:
            c = one(con, "select * from factory_cells where cell_id=? and state not in ('retired','retiring')", (cid,))
            if not c:
                continue
            con.execute("update factory_cells set state='retiring', retire_reason=?, updated_at=? where cell_id=?",
                        (reason, clock.iso(), cid))
            con.execute("update cells set state='retiring' where cell=?", (cid,))
            if c["campaign_id"]:
                enqueue(con, "stop", c["network"], c["account"], {"cell_id": cid, "campaign_id": c["campaign_id"]},
                        f"stop|{cid}", c["batch_id"])
            n += 1
    audit(con, actor, "cells.retiring", "", {"cells": n, "reason": reason})
    return {"retiring": n}


def retire_candidates(con, s: dict) -> list[str]:
    """Live factory cells with no impressions for `retire_no_delivery_days`."""
    since = clock.add_days(clock.today(s["general"]["timezone"]), -s["factory"]["retire_no_delivery_days"])
    return [r["cell_id"] for r in rows(con, """select f.cell_id from factory_cells f where f.state='live' and f.live_at<=?
               and not exists(select 1 from daily_metrics d where d.campaign_id=f.campaign_id and d.date>=? and d.impressions>0)""",
                                       (since + "T23:59:59Z", since))]
