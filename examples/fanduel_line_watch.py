"""Log FanDuel line movement to a CSV.

Reads one board per round (5 credits), compares it with the previous round and
appends a row for every line or price that moved. The last board is kept in a
state file, so the script also works from cron with --rounds 1.

    python fanduel_line_watch.py nfl --every 900 --rounds 8
    python fanduel_line_watch.py nba --rounds 1 --log nba_moves.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from datetime import datetime, timezone

from fanduel_client import FanDuelClient, Price, ScrapeError

COLUMNS = ["seen_at", "event", "start", "market", "selection",
           "old_line", "new_line", "old_price", "new_price", "implied_change"]


def snapshot(rows: list[Price]) -> dict[str, dict]:
    """Key a board by event, market and side, so a moved line is an update."""
    return {
        f"{r.event_id}|{r.market}|{r.selection}": {
            "event": r.event, "start": r.start, "market": r.market,
            "selection": r.selection, "line": r.line, "price": r.american,
            "implied": round(r.implied, 4),
        }
        for r in rows
    }


def moves(old: dict[str, dict], new: dict[str, dict], seen_at: str) -> list[dict]:
    out = []
    for key, n in new.items():
        o = old.get(key)
        if not o or (o["line"], o["price"]) == (n["line"], n["price"]):
            continue
        out.append({
            "seen_at": seen_at, "event": n["event"], "start": n["start"],
            "market": n["market"], "selection": n["selection"],
            "old_line": o["line"], "new_line": n["line"],
            "old_price": o["price"], "new_price": n["price"],
            "implied_change": round(n["implied"] - o["implied"], 4),
        })
    return out


def append(path: str, rows: list[dict]) -> None:
    fresh = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        if fresh:
            w.writeheader()
        w.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description="Watch a FanDuel board for line movement")
    ap.add_argument("target", help="league name or board URL")
    ap.add_argument("--every", type=int, default=900, help="seconds between rounds")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--log", default="fanduel_moves.csv")
    ap.add_argument("--state", default="fanduel_state.json")
    a = ap.parse_args()

    fd = FanDuelClient()
    old: dict[str, dict] = {}
    if os.path.exists(a.state):
        with open(a.state, encoding="utf-8") as f:
            old = json.load(f)

    for i in range(a.rounds):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            new = snapshot(fd.board(a.target))
        except ScrapeError as err:
            print(f"{now}  skipped round: {err}")
        else:
            changed = moves(old, new, now)
            append(a.log, changed)
            gone = len(old.keys() - new.keys())
            print(f"{now}  {len(new)} prices, {len(changed)} moved, {gone} gone, {fd.credits} credits so far")
            for m in changed:
                print(f"    {m['event']} | {m['market']} | {m['selection']}: "
                      f"{m['old_line']} at {m['old_price']:+d} -> {m['new_line']} at {m['new_price']:+d}")
            old = new
            with open(a.state, "w", encoding="utf-8") as f:
                json.dump(old, f)
        if i < a.rounds - 1:
            time.sleep(a.every)


if __name__ == "__main__":
    main()
