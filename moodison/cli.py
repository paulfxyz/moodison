"""Command line: `moodison <command>`. The database is MOODISON_DB (default ./moodison.db) or --db."""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from . import __version__


def _con(args):
    from .db import connect
    if args.db:
        os.environ["MOODISON_DB"] = args.db
    return connect(args.db)


def _print(x):
    print(json.dumps(x, indent=2, default=str) if not isinstance(x, str) else x)


def cmd_sweep(args):
    from .sweep import sweep
    _print(sweep(_con(args), source="cli"))


def cmd_brief(args):
    from .brief import build
    _print(build(_con(args), polish=args.polish)["markdown"])


def cmd_replay(args):
    from .replay import run
    r = run(_con(args), args.since, args.until)
    for rule, v in r.items():
        print(f"{rule:10s} pauses {v['pauses']:3d}  false pauses {v['false_pauses']:3d}  missed losses {v['missed_losses']:3d}  "
              f"profit impact ${v['profit_impact']:.2f}")
        for c in v["cells"]:
            print(f"    {c['cell']:6s} {c['verdict']:12s} paused on {c['paused_on'] or '-':10s} profit ${c['profit']:.2f}")


def cmd_mde(args):
    from . import stats
    _print(stats.ab_test_verdict(args.p1, args.p2, args.cpc, args.budget, args.arms))
    print("\nKill table (spend in caps at which P(CPA > cap) >= 95%):")
    for r in stats.kill_table():
        print(f"  {r['sales']} sales -> {r['kill_at_caps']}x cap")


def cmd_import(args):
    from .adapters.csv import import_search_terms, import_spend
    con = _con(args)
    text = Path(args.file).read_text()
    n = import_spend(con, text) if args.kind == "spend" else import_search_terms(con, text)
    print(f"imported {n} {args.kind} rows")


def cmd_seed(args):
    from .seed import seed
    from .sweep import sweep
    con = _con(args)
    print(seed(con))
    sweep(con, source="seed")
    print(sweep(con, source="seed"))


def cmd_bench(args):
    from .bench import run
    _print(run(args.db or "moodison-bench.db", args.cells, args.days))


def cmd_factory(args):
    from . import factory
    con = _con(args)
    if args.action == "draft":
        _print(factory.build_batch(con, Path(args.template).read_text(), max_cells=args.max_cells, actor="cli"))
    elif args.action == "approve":
        _print(factory.approve_batch(con, args.batch, args.actor, args.hash))
    elif args.action == "show":
        from .db import one
        b = one(con, "select * from batches where id=?", (args.batch,))
        _print({**b, "manifest": json.loads(b["manifest"])} if b else {"error": "no such batch"})


def cmd_audit(args):
    from .safety import verify_chain
    r = verify_chain(_con(args))
    _print(r)
    sys.exit(0 if r["ok"] else 1)


def cmd_serve(args):
    import uvicorn
    from .api import tokens
    if args.host not in ("127.0.0.1", "localhost", "::1") and not tokens():
        sys.exit(f"refusing to serve on {args.host} without an API token: set MOODISON_API_TOKENS "
                 "(name:role:token) or MOODISON_API_TOKEN, or bind to 127.0.0.1")
    if args.db:
        os.environ["MOODISON_DB"] = args.db
    if args.sweep_every:
        def loop():
            from .sweep import sweep
            time.sleep(30)
            while True:
                try:
                    sweep(_con(args), source="schedule")
                except Exception as e:  # noqa: BLE001
                    print("sweep failed:", e, file=sys.stderr)
                time.sleep(args.sweep_every * 60)
        threading.Thread(target=loop, daemon=True).start()
    uvicorn.run("moodison.api:app", host=args.host, port=args.port, log_level="info")


def cmd_write(args):
    """Run one writing skill (ad copy, weekly review...) on a file or stdin. Needs RUNWARE_API_KEY."""
    from . import brain, llm
    if args.skill not in brain.list_skills():
        raise SystemExit(f"unknown skill {args.skill!r}; have: {', '.join(brain.list_skills())}")
    text = open(args.input).read() if args.input else sys.stdin.read()
    out = llm.chat(_con(args), [{"role": "system", "content": brain.system_prompt(args.skill)},
                                {"role": "user", "content": text}], tier=args.tier, purpose=args.skill, max_tokens=1500)
    print(out if out else "No model available (set RUNWARE_API_KEY, enable llm in settings, or check the daily budget).")


def _ctx(con):
    from .checks import Ctx
    from .config import load
    return Ctx(con, load(con))


def _usd(x: float) -> str:
    return f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}"


def cmd_simulate(args):
    from .simulate import simulate
    con = _con(args)
    plan = json.loads(Path(args.plan).read_text()) if args.plan else None
    r = simulate(_ctx(con), plan=plan, budget=args.budget, horizon=args.horizon, paths=args.paths, seed=args.seed)
    if args.json or "error" in r:
        _print(r)
        return
    for name, k in (("status quo", "status_quo"), ("plan", "plan")):
        a = r[k]
        c = a["contribution"]
        print(f"{name:10s} ${a['daily_budget']:.2f}/day  contribution after ads P5 {_usd(c['p5'])}  P50 {_usd(c['p50'])}  P95 {_usd(c['p95'])}  "
              f"P(guard steps in) {a['p_cap_breach']:.0%}{'  first: ' + a['first_cap_hit'] if a['first_cap_hit'] else ''}")
    print(f"P(plan beats status quo) {r['p_plan_better']:.0%}; expected regret of the plan ${r['regret_of_plan']:.2f} "
          f"over {r['horizon_days']} days ({r['paths']} paths).")


def cmd_adversary(args):
    from . import adversary
    r = adversary.run(_con(args), only=args.only or None)
    _print(r) if args.json else print(adversary.report(r))
    sys.exit(0 if r["held"] == r["of"] or not args.strict else 1)


def cmd_negatives(args):
    from . import negatives
    from .config import load
    con = _con(args)
    found = negatives.mine(con, load(con))
    if args.json:
        _print(found)
        return
    for c in found:
        flag = f"  (kept: {c['blocked_by_guard']})" if c["blocked_by_guard"] else ""
        print(f"{c['platform']:10s} \"{c['ngram']}\"  {c['waste_clicks']} wasted clicks ${c['waste_spend']:.2f}  q={c['q']:.4f}{flag}")
    if not found:
        print("no negative passes the FDR test yet")


def cmd_moments(args):
    from . import moments
    con = _con(args)
    if args.action == "add":
        moments.upsert(con, args.id, args.start, args.end, args.country, args.type, args.label or "", args.template or "")
    from . import clock
    from .config import load
    t = clock.today(load(con)["general"]["timezone"])
    for m in moments.all_(con):
        print(f"{m['id']:16s} {m['country']:3s} {m['start']} -> {m['end']}  {m['type']:8s} {moments.status(m, t):8s} {m['template_id']}")


def cmd_calibration(args):
    from .calibration import certificate
    from .config import load
    con = _con(args)
    _print(certificate(con, load(con)))


def main(argv=None):
    p = argparse.ArgumentParser(prog="moodison", description="Contribution-margin-native acquisition OS for small budgets.")
    p.add_argument("--db", help="SQLite file (default: $MOODISON_DB or ./moodison.db)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sweep", help="sync, run every check, stage proposals").set_defaults(fn=cmd_sweep)
    b = sub.add_parser("brief", help="print today's brief")
    b.add_argument("--polish", action="store_true", help="let a small model reword it (numbers are checked)")
    b.set_defaults(fn=cmd_brief)
    r = sub.add_parser("replay", help="replay kill rules over past data")
    r.add_argument("--since"); r.add_argument("--until")
    r.set_defaults(fn=cmd_replay)
    m = sub.add_parser("mde", help="sample size and affordability of an A/B test")
    m.add_argument("--p1", type=float, default=0.02); m.add_argument("--p2", type=float, default=0.03)
    m.add_argument("--cpc", type=float, default=0.5); m.add_argument("--budget", type=float, default=1000)
    m.add_argument("--arms", type=int, default=2)
    m.set_defaults(fn=cmd_mde)
    i = sub.add_parser("import-csv", help="import spend or search-term rows")
    i.add_argument("kind", choices=["spend", "search-terms"]); i.add_argument("file")
    i.set_defaults(fn=cmd_import)
    w = sub.add_parser("write", help="run a writing skill: " + ", ".join(sorted(p.stem for p in (Path(__file__).parent / "skills").glob("*.md"))))
    w.add_argument("skill"); w.add_argument("input", nargs="?", help="input file (default: stdin)")
    w.add_argument("--tier", default="strong", choices=["small", "strong", "max"])
    w.set_defaults(fn=cmd_write)
    sub.add_parser("seed", help="load the synthetic demo data (replaces plan and ad data)").set_defaults(fn=cmd_seed)
    sub.add_parser("audit-verify", help="check the audit log hash chain").set_defaults(fn=cmd_audit)
    bn = sub.add_parser("bench", help="synthetic portfolio benchmark (writes its own database)")
    bn.add_argument("--cells", type=int, default=50000); bn.add_argument("--days", type=int, default=14)
    bn.set_defaults(fn=cmd_bench)
    fa = sub.add_parser("factory", help="draft, show or approve a campaign batch")
    fa.add_argument("action", choices=["draft", "show", "approve"])
    fa.add_argument("--template", help="template file (TOML or JSON) for draft")
    fa.add_argument("--max-cells", type=int, default=None)
    fa.add_argument("--batch"); fa.add_argument("--hash", default="", help="manifest hash you read, for approve")
    fa.add_argument("--actor", default="cli")
    fa.set_defaults(fn=cmd_factory)
    si = sub.add_parser("simulate", help="what-if: a plan of daily budgets vs the status quo (P5/P50/P95, guard steps in, regret)")
    si.add_argument("--plan", help="JSON file {cell: daily budget}; default: the allocator's plan")
    si.add_argument("--budget", type=float, help="total daily budget for the allocator's plan")
    si.add_argument("--horizon", type=int); si.add_argument("--paths", type=int); si.add_argument("--seed", type=int)
    si.add_argument("--json", action="store_true")
    si.set_defaults(fn=cmd_simulate)
    ad = sub.add_parser("adversary", help="replay the rules against hostile scenarios in a sandbox copy")
    ad.add_argument("--only", nargs="*", help="scenario names")
    ad.add_argument("--json", action="store_true"); ad.add_argument("--strict", action="store_true", help="exit 1 if a scenario breaks")
    ad.set_defaults(fn=cmd_adversary)
    ng = sub.add_parser("negatives", help="mined negative keywords (log-odds, BH-FDR)")
    ng.add_argument("--json", action="store_true")
    ng.set_defaults(fn=cmd_negatives)
    mo = sub.add_parser("moments", help="list or add travel moments")
    mo.add_argument("action", choices=["list", "add"], nargs="?", default="list")
    mo.add_argument("--id"); mo.add_argument("--start"); mo.add_argument("--end"); mo.add_argument("--country", default="*")
    mo.add_argument("--type", default="holiday"); mo.add_argument("--label"); mo.add_argument("--template")
    mo.set_defaults(fn=cmd_moments)
    sub.add_parser("calibration", help="calibration certificate: realised vs promised false-kill rate").set_defaults(fn=cmd_calibration)
    s = sub.add_parser("serve", help="run the API and dashboard")
    s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8080)
    s.add_argument("--sweep-every", type=int, default=0, help="minutes between scheduled sweeps (0 = off)")
    s.set_defaults(fn=cmd_serve)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
