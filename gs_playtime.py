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

from gs_util import (ACTIVE_PROFILE, HOME, load_config, names_file, notify, report, update_config)
from gs_db import (removed_info, set_extra)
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
        if g["source"] == "lutris" and p and os.path.isfile(p):       # Lutris says which file it starts, not the folder
            return []                          # (see runs_file)
        if p and len(p) > 12 and g["source"] != "steam":
            out.append(p.lower() if g["source"] in ("rom", "manual") and Path(p).suffix else p.lower().rstrip("/") + "/")
        if g["source"] == "steam" and p and len(p) > 12:
            out.append(p.lower() + "/")
        if p and g["source"] in ("bottles", "wine") and "/drive_c/" in p:      # Wine shows these as C:\\...
            win = "c:\\" + p.lower().split("/drive_c/", 1)[1].rstrip("/").replace("/", "\\")
            out.append(win if Path(p).suffix else win + "\\")
        return out

    def runs_file(self, g: dict, procs: str) -> bool:
        """Is the program or disc image a Lutris game starts open now? Its whole name has to be there: "game" isn't "game2"."""
        p = (g.get("path") or "").lower()
        if g["source"] != "lutris" or len(p) <= 12:
            return False
        if any(names_file(x, procs) for x in (p, "z:" + p.replace("/", "\\"))) and os.path.isfile(g["path"]):
            return True
        win = "c:\\" + p.split("/drive_c/", 1)[1].replace("/", "\\") if "/drive_c/" in p else ""
        # the same C:\\ path can be another game's, in another prefix: external_pids looks at that too
        return bool(win) and names_file(win, procs) and bool(self.launcher.external_pids(g))

    @staticmethod
    def counted_elsewhere(g: dict, procs: str) -> bool:
        """Started from a Steam shortcut ("gameshelf launch <id>"): that process counts the play time itself."""
        if json.loads(g.get("launch") or "{}").get("type") not in ("file", "rom", "command"):
            return False                 # (a store's game: nobody else counts it)
        gid = g["id"].lower()
        return f"gameshelf launch {gid} " in procs or f"gameshelf.py launch {gid} " in procs

    @staticmethod
    def shared_dirs(games: list[dict]) -> set[str]:
        """Folders that hold more than one game (or are library folders): seeing them running says nothing."""
        paths = sorted({(g.get("path") or "").lower().rstrip("/") for g in games if g.get("path")})
        out = {os.path.expanduser(f.get("path", "")).lower().rstrip("/") + "/" for f in load_config().get("folders", [])}
        out |= {str(HOME).lower() + "/", str(HOME).lower() + "/games/"}
        files = [g["path"].lower() for g in games if g["source"] == "lutris" and g.get("path")]
        out |= {p for p in files if files.count(p) > 1}         # one launcher (Battle.net.exe) for several games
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
                        self.active.pop(g["id"], None)       # Gameshelf counts this one: don't add the same time later
                        continue
                    if self.counted_elsewhere(g, procs):
                        self.active[g["id"]], self.ticked[g["id"]] = now, mono
                        continue
                    on = any(m in procs for m in self.markers(g) if m not in shared) or (
                        (g.get("path") or "").lower() not in shared and self.runs_file(g, procs))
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
                        if getattr(self.launcher, "last_launch_id", None) == g["id"]:
                            self.launcher.last_launch = 0      # it's up: from here on only what's really running counts
                    else:
                        self.active.pop(g["id"], None)
            except Exception as e:  # noqa: BLE001
                report("playtime watcher:", e)


# ---------- play stats ----------
def profile_games(db: "DB") -> list[dict]:
    """Your visible games, and the ones you removed but kept the stats of, with the active profile's own play time, last
    played and status."""
    from gs_profiles import profile_rows  # noqa: PLC0415
    allg = [g for g in db.all() if not g.get("hidden") or removed_info(g)]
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
    # a game you removed counts for what you did with it, not as one you still have or plan to play
    gone = {g["id"] for g in allg if removed_info(g)}
    statuses: dict[str, int] = {}
    for g in allg:
        if g.get("status") and (g["id"] not in gone or g["status"] in ("beaten", "dropped")):
            statuses[g["status"]] = statuses.get(g["status"], 0) + 1
    return {"total_minutes": sum(g["playtime"] for g in played), "games_played": len(played),
            "games_owned": len({g["title"].lower() for g in allg if g["id"] not in gone or g.get("playtime")}),
            "never_played": sum(1 for g in allg if g["id"] not in gone and g.get("installed") and not g.get("playtime") and not g.get("last_played")),
            "top": [pick(g) for g in sorted(played, key=lambda g: -g["playtime"])[:12]],
            "month": sorted(({**pick(names[k]), "minutes": v} for k, v in recent.items()), key=lambda x: -x["minutes"])[:8],
            "by_platform": by("platform")[:10], "by_store": by("store")[:10], "weeks": weeks, "days": days,
            "tracking_since": min((r[0] for r in rows), default=None), "statuses": statuses}


# ---------- correcting play time by hand ----------
def _others(db: "DB", gid: str) -> int:
    """What the other profiles played of a game's total (the main profile's own part is the rest)."""
    return db.c.execute("SELECT COALESCE(SUM(playtime), 0) FROM profile_data WHERE profile!='main' AND game_id=?", (gid,)).fetchone()[0]


def _my_total(db: "DB", gid: str) -> int:
    if ACTIVE_PROFILE[0] != "main":
        r = db.c.execute("SELECT playtime FROM profile_data WHERE profile=? AND game_id=?", (ACTIVE_PROFILE[0], gid)).fetchone()
        return (r[0] if r else 0) or 0
    r = db.c.execute("SELECT playtime FROM games WHERE id=?", (gid,)).fetchone()
    return max(0, ((r[0] if r else 0) or 0) - _others(db, gid))


def playtime_of(db: "DB", gid: str | None = None, day: str | None = None) -> dict:
    """What there is to correct: one game's total and days, or one day's games. Only the active profile's own play time."""
    rows = db.play_rows()
    with db.lock:
        if gid:
            g = db.get(gid)
            if not g:
                raise RuntimeError("Game not found")
            return {"id": gid, "title": g["title"], "total": _my_total(db, gid), "others": _others(db, gid) if ACTIVE_PROFILE[0] == "main" else 0,
                    "days": sorted(({"day": d, "minutes": m} for d, i, m in rows if i == gid), key=lambda x: x["day"], reverse=True)}
        day = _date.fromisoformat(day or "").isoformat()
        out = []
        for d, i, m in rows:
            g = db.get(i) if d == day else None
            if g:
                out.append({"id": i, "title": g["title"], "platform": g["platform"], "minutes": m, "total": _my_total(db, i)})
    return {"day": day, "games": sorted(out, key=lambda x: -x["minutes"])}


def correct_playtime(db: "DB", days: list[dict], totals: dict[str, int]) -> dict:
    """Set the active profile's play time to what you typed: per day ({id, day, minutes}) and/or in total ({id: minutes}).
    Returns what it was, in the same shape, so it can be undone."""
    me = ACTIVE_PROFILE[0]
    if active_profile().get("kids"):
        raise RuntimeError("Play time can't be changed from a kids profile")
    todo = []
    for x in days or []:
        d, m = _date.fromisoformat(str(x["day"])).isoformat(), int(x["minutes"])
        if not 0 <= m <= 24 * 60:
            raise RuntimeError("A day has 24 hours: check the time you typed")
        if d > _date.today().isoformat():
            raise RuntimeError("That day hasn't been yet")
        todo.append((x["id"], d, m))
    tot = {gid: int(m) for gid, m in (totals or {}).items()}
    if any(not 0 <= m <= 100_000 * 60 for m in tot.values()):
        raise RuntimeError("Check the total you typed")
    was: dict = {"days": [], "totals": {}}
    with db.lock:
        if any(not db.get(gid) for gid in {*tot, *(x[0] for x in todo)}):
            raise RuntimeError("Game not found")
        c = db.c
        for gid, d, m in todo:
            whole = (c.execute("SELECT minutes FROM play_log WHERE day=? AND game_id=?", (d, gid)).fetchone() or [0])[0]
            if me == "main":
                rest = c.execute("SELECT COALESCE(SUM(minutes), 0) FROM play_log_profile WHERE day=? AND game_id=?", (d, gid)).fetchone()[0]
                now = max(0, whole - rest)
                whole = rest + m
            else:
                now = (c.execute("SELECT minutes FROM play_log_profile WHERE profile=? AND day=? AND game_id=?", (me, d, gid)).fetchone() or [0])[0]
                whole = max(m, whole + m - now)
                c.execute("DELETE FROM play_log_profile WHERE profile=? AND day=? AND game_id=?", (me, d, gid))
                if m:
                    c.execute("INSERT INTO play_log_profile(profile, day, game_id, minutes) VALUES(?,?,?,?)", (me, d, gid, m))
            c.execute("DELETE FROM play_log WHERE day=? AND game_id=?", (d, gid))
            if whole:
                c.execute("INSERT INTO play_log(day, game_id, minutes) VALUES(?,?,?)", (d, gid, whole))
            was["days"].append({"id": gid, "day": d, "minutes": now})
        for gid, m in tot.items():
            now, old = _my_total(db, gid), db.get(gid)
            was["totals"][gid] = now
            new = max(0, (old["playtime"] or 0) + m - now)
            if me != "main":
                c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (me, gid))
                c.execute("UPDATE profile_data SET playtime=? WHERE profile=? AND game_id=?", (m, me, gid))
            c.execute("UPDATE games SET playtime=? WHERE id=?", (new, gid))
            # Steam, Heroic and Lutris keep reporting their own number: remember the difference, so a rescan doesn't undo this
            ex = json.loads(old.get("extra") or "{}")
            set_extra(db, gid, pt_offset=(ex.get("pt_offset") or 0) + new - (old["playtime"] or 0))
        c.commit()
    return was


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
            ses = db.c.execute("SELECT game_id, end - start, start FROM sessions WHERE start>=? AND start<? ORDER BY end - start DESC", (a, b)).fetchall()
        # a session can't be longer than what was counted for that game (older ones could include the PC being asleep)
        logged = {(d, gid): m for d, gid, m in rows}

        def counted(gid, at):          # that day and the next, for a session past midnight; a day you corrected counts as corrected
            d = _date.fromtimestamp(at)
            return sum(logged.get((x.isoformat(), gid), 0) for x in (d, d + _td(days=1)))
        hit = next(((gid, sec // 60) for gid, sec, at in ses if gid in games and 0 < sec // 60 <= min(counted(gid, at) + 5, games[gid], 16 * 60)), None)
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
        if not g or removed_info(g):         # (back in the plan if you put it back)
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
