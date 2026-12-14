# id: ade.burn
# what: the 7-day burn as one command: this machine's Claude Code and Codex token use, per day and by surface, thread, model and class, priced in meter points
# cmd: ade telemetry --week [--json] [--since ISO] [--until ISO]
# reads: grok usage rows in .ade/records.jsonl, $CLAUDE_CONFIG_DIR or ~/.claude projects/**/*.jsonl (usage, model, timestamp, entrypoint, isSidechain only), $CODEX_HOME or ~/.codex sessions token counts, .ade/records.jsonl usage rows and the machine lanes.jsonl (lane labels), ade/meter.json, the meter readings (telemetry.readings)
# writes: -
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ade import records, telemetry
from ade.refuse import refuse

PLAIN = re.compile(r"claude-(opus|sonnet|haiku|fable)-\d+(-\d+)*(-\d{8})?(\[1m\])?")  # a family id; any other id is named in the burn
SURFACE = {"cli": "terminal", "claude-desktop": "desktop", "sdk-cli": "headless/SDK", "sdk-ts": "headless/SDK", "sdk-py": "headless/SDK"}
BLIND = "not visible here: cloud sessions, claude.ai, other machines"


def _lines(root, pattern, since=None):
    # Every line of every matching file, unreadable files skipped (and, given `since`, files last written before it); the caller keeps only the fields it needs.
    for p in sorted(root.glob(pattern)):
        try:
            if since and datetime.fromtimestamp(p.stat().st_mtime, timezone.utc) < since:
                continue
            yield from p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue


def _n(u, k):
    # One count under whichever of the provider's names for it is present (Codex says cached_input_tokens).
    return next((u[n] for n in telemetry.NAMES[k] if u.get(n)), 0)


def _json(line, *needles):
    if all(n in line for n in needles):
        try:
            r = json.loads(line)
        except ValueError:
            return None
        return r if isinstance(r, dict) else None


def rows(ctx, since, info=None, until=None, bare=False):
    """One dict per API message (Claude: once per message id and request id) or Codex token delta since `since`."""
    cfg = Path(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))
    lanes, nrepos = ([], 0) if bare else telemetry.lane_calls(ctx)
    seen, out = {}, []
    hl = telemetry._model(ctx).get("headless", {}).get("entrypoints", [])
    if info is not None:
        info["lane_repos"] = nrepos
    for line in _lines(cfg, "projects/**/*.jsonl", since):
        r = _json(line, '"usage"')
        m = (r or {}).get("message")
        at = telemetry._when((r or {}).get("timestamp"))
        if not (r and r.get("type") == "assistant" and isinstance(m, dict) and isinstance(m.get("usage"), dict) and at and since <= at <= (until or at)):
            continue
        key = (m.get("id"), r.get("requestId"))
        u = m["usage"]
        if key in seen:  # one message is written as several lines; the first may hold a partial count, so keep each field's max
            seen[key].update({k: max(seen[key][k], _n(u, k)) for k in telemetry.KINDS})
            continue
        lane = any(end - timedelta(seconds=w + 5) <= at <= end + timedelta(seconds=5) for end, w in lanes if end)
        seen[key] = {"at": at, "day": at.astimezone(timezone.utc).date().isoformat(), "model": str(m.get("model", "?")),
                     "surface": "ADE lanes" if lane else SURFACE.get(r.get("entrypoint"), r.get("entrypoint") or "other"),
                     "headless": lane or r.get("entrypoint") in hl,
                     "thread": "subagent" if r.get("isSidechain") else "main", "priced": True,
                     **{k: _n(u, k) for k in telemetry.KINDS}}
        out.append(seen[key])
    home = Path(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"))
    last = {}
    for f in sorted((home / "sessions").glob("*/*/*/rollout-*.jsonl")):
        prev = defaultdict(int)
        for line in _lines(f.parent, f.name, since):
            r = _json(line, '"token_count"')
            p = (r or {}).get("payload") or {}
            tot = (p.get("info") or {}).get("total_token_usage")
            at = telemetry._when(r.get("timestamp")) if r else None
            if not (isinstance(tot, dict) and p.get("type") == "token_count" and at):
                continue
            now = {k: _n(tot, k) for k in telemetry.KINDS}
            d = {k: now[k] - prev[k] for k in now}
            prev.update(now)
            d["tokens_in"] -= d["cache_read"]  # codex counts cached tokens inside input
            if since <= at <= (until or at) and min(d.values()) >= 0 and any(d.values()):
                out.append({"at": at, "day": at.astimezone(timezone.utc).date().isoformat(), "model": "codex", "surface": "codex",
                            "thread": "main", "priced": False, **d})
    for u in records.read(ctx, "usage"):  # grok keeps no transcript read here: its rows are the usage rows each lane call wrote
        at = telemetry._when(u.get("at"))
        if u.get("provider") == "grok" and at and since <= at <= (until or at) and any(u.get(k) for k in telemetry.KINDS):
            out.append({"at": at, "day": at.astimezone(timezone.utc).date().isoformat(), "model": "grok", "surface": "grok",
                        "thread": "main", "priced": False, **{k: u.get(k) or 0 for k in telemetry.KINDS}})
    return out


def _meter_at(ctx, name, until):
    # telemetry._reading as the meter stood at `until`: the last reading seen by then, judged against `until`, not now.
    rs = [r for r in telemetry.readings(ctx) if r["provider"] == name and "week" in r and (telemetry._when(r["seen"]) or until) <= until]
    if not rs:
        return "none", None, None, None
    last, seen = rs[-1], telemetry._when(rs[-1]["seen"])
    resets = telemetry._when(last.get("week_resets")) if last.get("week_resets") else None
    if last.get("week_resets") and (resets is None or resets <= until):
        return "reset", None, None, None
    return ("stale" if until - seen > telemetry.STALE else "ok"), last["week"], last.get("five_hour"), last.get("week_resets")


def week(ctx, since=None, until=None, bare=False):
    """The burn as plain data: the same dict is printed and dumped as JSON; given `until`, as it stood then."""
    until = until if not until or until.tzinfo else until.replace(tzinfo=timezone.utc)
    now = until or datetime.now(timezone.utc)
    reset = None if bare else (_meter_at(ctx, "claude", until) if until else telemetry._reading(ctx, "claude"))[3]
    start = since or (now - timedelta(days=7) if until else None) or (telemetry._when(reset) - timedelta(days=7) if reset and telemetry._when(reset) else None) or now - timedelta(days=7)
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    info = {}
    m, data = telemetry._model(ctx), rows(ctx, start, info, until, bare)
    days = max((now - start).total_seconds() / 86400, 1)
    for r in data:
        r["tokens"] = sum(r[k] for k in telemetry.KINDS)
        r["points"] = telemetry.points(ctx, r, m) * 100 if r["priced"] else 0.0
    def by(key):
        t = defaultdict(lambda: dict.fromkeys(("tokens", "points", *telemetry.KINDS), 0))
        for r in data:
            for k in ("tokens", "points", *telemetry.KINDS):
                t[r[key]][k] += r[k]
        return {n: {k: round(v, 3) for k, v in sorted(t[n].items())} for n in sorted(t)}
    odd = {}
    for r in data:
        if r["priced"] and not PLAIN.fullmatch(r["model"]):
            e = odd.setdefault(r["model"], {"model": r["model"], "first_seen": r["at"], "last_seen": r["at"], "tokens": 0,
                                            "priced_as": next((k for k in ("sonnet", "haiku", "fable") if k in r["model"].lower()), "opus")})
            e.update(first_seen=min(e["first_seen"], r["at"]), last_seen=max(e["last_seen"], r["at"]), tokens=e["tokens"] + r["tokens"])
    odd = [{**e, "first_seen": e["first_seen"].isoformat(timespec="seconds"), "last_seen": e["last_seen"].isoformat(timespec="seconds")} for _, e in sorted(odd.items())]
    cards = {c: {"calls": t["calls"], "tokens": sum(t[k] for k in telemetry.KINDS), "wall_s": round(t["wall_s"], 1)}
             for c, t in sorted(({} if bare else telemetry.totals(ctx, since=start, until=until)[0]).items(), key=lambda x: -sum(x[1][k] for k in telemetry.KINDS))}
    full = {k: sum(r[k] for r in data) for k in ("tokens", "points", *telemetry.KINDS)}
    total = {k: round(v, 3) for k, v in full.items()}
    meters = {n: {"state": s, "week": w, "five_hour": f} for n in ("claude", "codex") if not bare for s, w, f in [(_meter_at(ctx, n, until) if until else telemetry.reading(ctx, n))[:3]] if s != "none"}
    cl = meters.get("claude", {})
    gap = cl.get("week") if cl.get("state") == "ok" else None
    rs = telemetry._when(reset) if reset else None
    wk = rs - timedelta(days=7) if rs else None  # the current meter week starts here; the gap never reaches before it
    span = bool(since) and wk is None
    if span:
        gap = None
    gap_rows = [r for r in data if wk is None or r["at"] >= wk]
    from_week = wk.date().isoformat() if wk and wk > start else None
    rdg = [r for r in ([] if bare else telemetry.readings(ctx)) if not until or (telemetry._when(r["seen"]) or until) <= until]
    seen = max((r["seen"] for r in rdg if r["provider"] == "claude" and "week" in r), default=None)
    mbd = {}  # per provider and UTC day: the last weekly reading, and whether the day crossed a weekly reset
    for r in rdg:
        at = telemetry._when(r["seen"])
        if at and at >= start and isinstance(r.get("week"), (int, float)):
            e = mbd.setdefault(r["provider"], {}).setdefault(at.astimezone(timezone.utc).date().isoformat(), {"resets": []})
            e.update(week=r["week"])
            e["resets"].append(telemetry._when(r.get("week_resets")))  # an hour's drift is the same week, as in telemetry
    for v in mbd.values():  # a reset between one day's last reading and the next day's first is marked on the later day
        last = None
        for d in sorted(v):
            e = v[d]
            first = e["resets"][0]
            e["reset"] = any(a and b and abs(a - b) > timedelta(hours=1) for a, b in zip(e["resets"], e["resets"][1:])) or bool(last and first and abs(first - last) > timedelta(hours=1))
            last = e["resets"][-1]
    mbd = {n: {d: {"week": e["week"], "reset": e["reset"], "fell_without_reset": bool(i and not e["reset"] and e["week"] < v[sorted(v)[i - 1]]["week"])}
               for i, (d, e) in enumerate(sorted(v.items()))} for n, v in sorted(mbd.items())}
    extra = {"plan": ctx.cfg["usage"]["plan"], "until": now.isoformat(timespec="seconds")} if bare else {}
    return {**extra, "meter_by_day": mbd, "since": start.isoformat(timespec="seconds"), "days": round(days, 2), "total": total,
            "per_day_average": {k: round(v / days, 3) for k, v in full.items()},
            "by_day": by("day"), "by_surface": by("surface"), "by_thread": by("thread"), "by_model": by("model"), "unrecognised_models": odd, "by_card": cards,
            "by_class": {k: total[k] for k in telemetry.KINDS}, "meters": meters,
            "meter_seen": seen if cl and cl["state"] != "ok" else None,
            "priced_vs_meter_points": None if gap is None else round(gap * 100 - sum(r["points"] for r in gap_rows), 3),
            "gap_since": from_week, "gap_may_span_reset": span,
            "lane_repos": info["lane_repos"], "unit": "points are priced by ade/meter.json for Claude only; Codex shows tokens", "blind": BLIND}


def show(d):
    t, a = d["total"], d["per_day_average"]
    if "plan" in d:  # no ade.toml: a read-only look on the kit template's defaults
        print(f"window {d['since']} to {d['until']}; covers this machine's Claude Code and Codex transcripts")
        print(f"points assume the template's [usage] plan {d['plan']} (an estimate); per-card figures need `ade init`")
    print(f"since {d['since'][:10]} ({d['days']} days): {t['tokens']} tokens, {t['points']:.1f} points; per day {a['tokens']:.0f} tokens, {a['points']:.1f} points")
    for title, key in (("day", "by_day"), ("surface", "by_surface"), ("thread", "by_thread"), ("model", "by_model")):
        print(f"by {title}:")
        for n, v in d[key].items():
            print(f"  {n:<22} {v['tokens']:>12} tokens {v['points']:>8.1f} points")
    for e in d["unrecognised_models"]:
        print(f"unrecognised model {e['model']}: {e['first_seen']} to {e['last_seen']}, {e['tokens']} tokens, priced as {e['priced_as']}")
    print("by card (ADE lane calls only):")
    for c, v in d["by_card"].items():
        print(f"  {c:<22} {v['calls']:>5} calls {v['tokens']:>12} tokens {v['wall_s'] / 60:>8.1f} min")
    print(f"lanes from {d['lane_repos']} repo{'s' * (d['lane_repos'] != 1)} on this machine")
    print("by class: " + ", ".join(f"{k[7:] if k.startswith('tokens_') else k} {v}" for k, v in d["by_class"].items()))
    for n, v in d["meters"].items():
        print(f"{n} meter: {v['state']}, week {'?' if v['week'] is None else format(v['week'], '.0%')}" + (", no five-hour window reported" if v["five_hour"] is None else f", 5h {v['five_hour']:.0%}"))
    if d["priced_vs_meter_points"] is not None:
        print(f"meter minus priced burn: {d['priced_vs_meter_points']:.1f} points" + (f" (only the week since {d['gap_since']})" if d.get("gap_since") else ""))
    elif d.get("gap_may_span_reset"):
        print("no meter-minus-priced gap: the reset is unknown, so this window may span a reset")
    elif "claude" in d["meters"]:
        if d["meters"]["claude"]["state"] == "reset":
            print("no fresh meter reading since the week reset")
        else:
            print(f"no fresh meter reading since {d['meter_seen']}")
    if d["meter_by_day"]:
        print("meter by day:")
        for n, v in d["meter_by_day"].items():
            for day, e in v.items():
                print(f"  {day}  {n} {e['week']:.0%}" + (" (reset)" if e["reset"] else "") + (" (fell, no weekly reset)" if e["fell_without_reset"] else ""))
    print(d["blind"])


def run(ctx, args, bare=False):
    if (args.since or args.until or args.json) and not args.week:
        refuse("burn-args", "--json, --since and --until go with --week", "run ade telemetry --week [--json] [--since ISO] [--until ISO]")
    d = week(ctx, args.since, args.until, bare)
    print(json.dumps(d, indent=1, sort_keys=True)) if args.json else show(d)
