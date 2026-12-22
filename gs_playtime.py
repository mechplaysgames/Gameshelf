"""Gameshelf: Playtime: live tracking, stats, weekly recap, backlog planner, "I've got N hours"."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import date as _date
from datetime import datetime
from datetime import timedelta as _td
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (ACTIVE_PROFILE, HOME, load_config, notify, report, update_config)
from gs_db import (set_extra)
from gs_steam import (running_cmdlines)
from gs_view import (grouped, public)
from gs_online import (is_mature)
from gs_profiles import (active_profile, overlay_profile)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher


# =========================================================================== #
# 7. Live playtime for games launched outside Gameshelf (Steam, Heroic, Lutris, ...)
# =========================================================================== #
class PlaytimeWatcher(threading.Thread):
    TICK = 20

    def __init__(self, db: "DB", launcher: "Launcher"):
        super().__init__(daemon=True)
        self.db, self.launcher = db, launcher
        self.active: dict[str, float] = {}
        self.ticked: dict[str, float] = {}     # when each was last counted, on a clock that stops while the PC sleeps

    def markers(self, g: dict) -> list[str]:
        out = []
        if g["source"] == "steam" and g.get("steam_appid"):
            out.append(f"appid={g['steam_appid']} ")
        p = g.get("path")
        if p and len(p) > 12 and g["source"] != "steam":
            out.append(p.lower() if g["source"] in ("rom", "manual") and Path(p).suffix else p.lower().rstrip("/") + "/")
        if g["source"] == "steam" and p and len(p) > 12:
            out.append(p.lower() + "/")
        if p and g["source"] in ("bottles", "wine") and "/drive_c/" in p:      # Wine shows these as C:\\...
            win = "c:\\" + p.lower().split("/drive_c/", 1)[1].rstrip("/").replace("/", "\\")
            out.append(win if Path(p).suffix else win + "\\")
        return out

    @staticmethod
    def shared_dirs(games: list[dict]) -> set[str]:
        """Folders that hold more than one game (or are library folders): seeing them running says nothing."""
        paths = sorted({(g.get("path") or "").lower().rstrip("/") for g in games if g.get("path")})
        out = {os.path.expanduser(f.get("path", "")).lower().rstrip("/") + "/" for f in load_config().get("folders", [])}
        out |= {str(HOME).lower() + "/", str(HOME).lower() + "/games/"}
        for i, p in enumerate(paths):
            if i + 1 < len(paths) and paths[i + 1].startswith(p + "/"):
                out.add(p + "/")
        return out

    def run(self):
        while True:
            time.sleep(self.TICK)
            try:
                procs = " \n ".join(c + " " for c in running_cmdlines())
                now, mono = time.time(), time.monotonic()
                games = self.db.all("installed=1")
                shared = self.shared_dirs(games)
                for g in games:
                    if g["id"] in self.launcher.running:
                        continue
                    on = any(m in procs for m in self.markers(g) if m not in shared)
                    if on:
                        last = self.ticked.get(g["id"]) if g["id"] in self.active else None
                        if last is not None:
                            with self.db.lock:      # the game as it is now: you may have just saved a note or setting
                                cur = self.db.get(g["id"])
                                if cur:
                                    frac = (json.loads(cur.get("extra") or "{}").get("pt_frac") or 0) + (mono - last) / 60
                                    whole = int(frac)
                                    self.db.update(g["id"], playtime=(cur.get("playtime") or 0) + whole, last_played=int(now))
                                    set_extra(self.db, g["id"], pt_frac=frac - whole)
                        else:
                            self.db.update(g["id"], last_played=int(now))
                        self.active[g["id"]] = now
                        self.ticked[g["id"]] = mono
                    else:
                        self.active.pop(g["id"], None)
            except Exception as e:  # noqa: BLE001
                report("playtime watcher:", e)


# ---------- play stats ----------
def profile_games(db: "DB") -> list[dict]:
    """Your visible games with the active profile's own play time, last played and status."""
    from gs_profiles import profile_rows  # noqa: PLC0415
    allg = [g for g in db.all() if not g.get("hidden")]
    me = ACTIVE_PROFILE[0]
    if me == "main":
        with db.lock:
            others = dict(db.c.execute("SELECT game_id, SUM(playtime) FROM profile_data WHERE profile!='main' GROUP BY game_id").fetchall())
        return [{**g, "playtime": max(0, (g.get("playtime") or 0) - (others.get(g["id"]) or 0))} for g in allg]
    mine, kids = profile_rows(db, me), active_profile().get("kids")
    return [{**g, **{k: (mine.get(g["id"]) or {}).get(k) for k in ("playtime", "last_played", "status")}} for g in allg
            if not (kids and is_mature(g))]


def play_stats(db: "DB") -> dict:
    allg = profile_games(db)
    played = [g for g in allg if (g.get("playtime") or 0) > 0]
    by = lambda k: sorted(((name, sum(g["playtime"] for g in played if (g.get(k) or "Other") == name))   # noqa: E731
                           for name in {(g.get(k) or "Other") for g in played}), key=lambda x: -x[1])
    rows = db.play_rows()
    today = _date.today()
    monday = today - _td(days=today.weekday())
    weeks = []
    for i in range(11, -1, -1):
        start = monday - _td(weeks=i)
        end = start + _td(days=7)
        mins = sum(r[2] for r in rows if start.isoformat() <= r[0] < end.isoformat())
        weeks.append({"week": start.isoformat(), "minutes": mins})
    days = []
    for i in range(13, -1, -1):
        d = (today - _td(days=i)).isoformat()
        days.append({"day": d, "minutes": sum(r[2] for r in rows if r[0] == d)})
    names = {g["id"]: g for g in allg}
    recent: dict[str, int] = {}
    cut = (today - _td(days=30)).isoformat()
    for d, gid, m in rows:
        if d >= cut and gid in names:
            recent[gid] = recent.get(gid, 0) + m
    pick = lambda g: {"id": g["id"], "title": g["title"], "cover": public(g)["cover"], "platform": g["platform"],   # noqa: E731
                      "playtime": g.get("playtime") or 0, "last_played": g.get("last_played") or 0}
    statuses: dict[str, int] = {}
    for g in allg:
        if g.get("status"):
            statuses[g["status"]] = statuses.get(g["status"], 0) + 1
    return {"total_minutes": sum(g["playtime"] for g in played), "games_played": len(played),
            "games_owned": len({g["title"].lower() for g in allg}),
            "never_played": sum(1 for g in allg if g.get("installed") and not g.get("playtime") and not g.get("last_played")),
            "top": [pick(g) for g in sorted(played, key=lambda g: -g["playtime"])[:12]],
            "month": sorted(({**pick(names[k]), "minutes": v} for k, v in recent.items()), key=lambda x: -x["minutes"])[:8],
            "by_platform": by("platform")[:10], "by_store": by("store")[:10], "weeks": weeks, "days": days,
            "tracking_since": min((r[0] for r in rows), default=None), "statuses": statuses}


# ---------- year in review ----------
def year_review(db: "DB", year: int | None = None) -> dict:
    """The active profile's year: totals, top games, months, the busiest day and the longest session."""
    rows = db.play_rows()
    years = sorted({int(d[:4]) for d, _g, _m in rows}, reverse=True)
    year = year or (years[0] if years else _date.today().year)
    names = {g["id"]: g for g in profile_games(db)}
    days: dict[str, int] = {}
    games: dict[str, int] = {}
    months = [0] * 12
    for d, gid, m in rows:
        if not d.startswith(f"{year}-") or gid not in names:
            continue
        days[d] = days.get(d, 0) + m
        games[gid] = games.get(gid, 0) + m
        months[int(d[5:7]) - 1] += m
    top = sorted(games.items(), key=lambda x: -x[1])
    plats: dict[str, int] = {}
    for gid, m in top:
        p = names[gid].get("platform") or "PC"
        plats[p] = plats.get(p, 0) + m
    streak = best = 0
    prev = None
    for d in sorted(days):
        cur = _date.fromisoformat(d)
        streak = streak + 1 if prev and (cur - prev).days == 1 else 1
        best, prev = max(best, streak), cur
    longest = None
    if ACTIVE_PROFILE[0] == "main":           # sessions aren't kept per profile
        a, b = (int(datetime(y, 1, 1).timestamp()) for y in (year, year + 1))
        with db.lock:
            ses = db.c.execute("SELECT game_id, end - start FROM sessions WHERE start>=? AND start<? ORDER BY end - start DESC", (a, b)).fetchall()
        # a session can't be longer than what was counted for that game (older ones could include the PC being asleep)
        hit = next(((gid, sec // 60) for gid, sec in ses if gid in games and 0 < sec // 60 <= min(games[gid], 16 * 60)), None)
        longest = hit and {"title": names[hit[0]]["title"], "minutes": hit[1]}
    pub = {gid: public(names[gid]) for gid, _m in top[:5]}
    busiest = max(days.items(), key=lambda x: x[1], default=None)
    return {"year": year, "years": years, "minutes": sum(games.values()), "games": len(games), "days": len(days), "streak": best, "months": months,
            "top": [{"id": gid, "title": names[gid]["title"], "platform": names[gid].get("platform"), "cover": pub[gid]["cover"], "minutes": m} for gid, m in top[:5]],
            "platform": max(plats.items(), key=lambda x: x[1])[0] if plats else None, "busiest": busiest and {"day": busiest[0], "minutes": busiest[1]},
            "longest": longest, "since": min((d for d, _g, _m in rows if d.startswith(f"{year}-")), default=None),
            "name": active_profile().get("name") if ACTIVE_PROFILE[0] != "main" else ""}


# ---------- "I've got N hours" ----------
def suggest(db: "DB", hours: float) -> dict:
    mins = hours * 60
    pool = []
    for k, lst in grouped([g for g in db.all("installed=1") if not g.get("hidden")]).items():
        g = lst[0]
        if (g.get("status") or "") in ("beaten", "dropped"):
            continue
        h = json.loads(g.get("extra") or "{}").get("hltb") or {}
        pool.append((g, h))
    pick = lambda g, h, why: {**public(g), "why": why, "hltb_main": h.get("main")}   # noqa: E731
    finish, short, keep = [], [], []
    for g, h in pool:
        played = g.get("playtime") or 0
        main = (h.get("main") or 0) * 60
        if main and played > 30 and 0 < main - played <= mins:
            finish.append((main - played, pick(g, h, f"About {fmtm(main - played)} left of the main story")))
        elif main and not played and main <= mins * 1.25:
            short.append((main, pick(g, h, f"Main story is about {fmtm(main)}")))
        if g.get("status") == "playing" or (played and g.get("last_played") and time.time() - g["last_played"] < 30 * 86400):
            if not (main and played >= main):
                keep.append((-(g.get("last_played") or 0), pick(g, h, "You've been playing this" + (f" · {fmtm(max(0, main - played))} left" if main else ""))))
    srt = lambda x: [i for _, i in sorted(x, key=lambda y: y[0])][:6]   # noqa: E731
    known = sum(1 for _, h in pool if h.get("main"))
    return {"finish": srt(finish), "short": srt(short), "keep": srt(keep), "known": known, "total": len(pool)}


def fmtm(m: float) -> str:
    return f"{round(m)} min" if m < 60 else f"{m / 60:.1f}".rstrip("0").rstrip(".") + " hrs"


# ---------- weekly recap ----------
def weekly_recap(db: "DB", force=False) -> dict | None:
    now = datetime.now()
    week = now.strftime("%G-W%V")
    cfg = load_config()
    if not force and (cfg.get("recap") is False or now.weekday() != 6 or now.hour < 18 or cfg.get("recap_last") == week):
        return None
    monday = (_date.today() - _td(days=_date.today().weekday())).isoformat()
    by: dict[str, int] = {}
    for d, gid, m in db.play_rows():
        if d >= monday:
            by[gid] = by.get(gid, 0) + m
    rows = sorted(by.items(), key=lambda x: -x[1])
    total = sum(m for _, m in rows)
    top = db.get(rows[0][0]) if rows else None
    sales = [w for w in db.wish_all() if w.get("price") is not None and w.get("retail") and w["price"] < w["retail"] - 0.01]
    news = [g for g in db.all("hidden=0") if (((json.loads(g.get("extra") or "{}").get("news") or {}).get("items") or [{}])[0].get("date") or 0)
            > time.time() - 7 * 86400]
    lines = []
    if total:
        lines.append(f"You played {fmtm(total)} this week" + (f", mostly {top['title']}" if top else "") +
                     (f" ({len(rows)} games)" if len(rows) > 1 else "") + ".")
    else:
        lines.append("No games played this week.")
    if sales:
        lines.append(f"{len(sales)} game{'s' if len(sales) > 1 else ''} on your wishlist {'are' if len(sales) > 1 else 'is'} on sale: "
                     + ", ".join(w["title"] for w in sales[:3]) + ("…" if len(sales) > 3 else ""))
    if news:
        lines.append(f"News for {len(news)} of your games: " + ", ".join(g["title"] for g in news[:3]) + ("…" if len(news) > 3 else ""))
    recap = {"title": "Your week in games", "lines": lines, "minutes": total, "week": week}
    if not force:
        update_config(recap_last=week)
        notify(recap["title"], "\n".join(lines))
    return recap


# =========================================================================== #
# Backlog planner
# =========================================================================== #
def weekly_minutes(db: "DB") -> tuple[int, bool]:
    """Your usual play time per week (last 4 weeks), and whether it's a guess."""
    today = _date.today()
    rows, since = db.play_rows(), (today - _td(days=27)).isoformat()
    first = min((d for d, _g, _m in rows), default=None)
    total = sum(m for d, _g, m in rows if d >= since)
    if not first:
        return 300, True
    days = min(28, (today - _date.fromisoformat(first)).days + 1)
    if days < 7 or total < 60:
        return 300, True
    return max(60, round(total / days * 7)), False


def plan_ids() -> list[str]:
    return list((load_config().get("plans") or {}).get(ACTIVE_PROFILE[0], []))


def plan_save(ids: list[str]):
    plans = load_config().get("plans") or {}
    plans[ACTIVE_PROFILE[0]] = list(dict.fromkeys(ids))
    update_config(plans=plans)


def plan_get(db: "DB") -> dict:
    weekly, guess = weekly_minutes(db)
    items, cum = [], 0
    for gid in plan_ids():
        g = db.get(gid)
        if not g:
            continue
        ov = overlay_profile(db, [public(g)])
        if not ov:
            continue
        pg = ov[0]
        ex = json.loads(g.get("extra") or "{}")
        est = round(float(ex["plan_hours"]) * 60) if ex.get("plan_hours") else (round(ex["hltb"]["main"] * 60) if (ex.get("hltb") or {}).get("main") else None)
        played = pg.get("playtime") or 0
        rem = max(0, est - played) if est else None
        if rem is not None:
            cum += rem
        items.append({**{k: pg.get(k) for k in ("id", "title", "cover", "platform", "store", "installed", "status", "last_played")},
                      "played": played, "est": est, "est_custom": bool(ex.get("plan_hours")), "remaining": rem,
                      "progress": min(0.99, played / est) if est else None,
                      "done_by": (_date.today() + _td(days=round(cum / weekly * 7))).isoformat() if rem is not None else None,
                      "hltb_id": (ex.get("hltb") or {}).get("id")})
    return {"items": items, "weekly": weekly, "weekly_guess": guess, "total_remaining": cum,
            "unknown": sum(1 for i in items if i["est"] is None)}
