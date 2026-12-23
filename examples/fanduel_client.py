"""FanDuel Sportsbook odds from public pages, through ScrapingBee.

FanDuel's web app writes every price into the aria-label of its button, for
screen readers:

    <div aria-label="Spread, Houston Texans, -7, -110 Odds" role="button" ...>

This module renders a public page (5 credits), reads those labels in document
order and returns typed rows. It does not log in, place bets, or call the
site's backend.

    export SCRAPINGBEE_API_KEY=...
    python fanduel_client.py board nfl --csv nfl.csv
    python fanduel_client.py board nfl --tab anytime-tds
    python fanduel_client.py board https://sportsbook.fanduel.com/soccer/spanish-la-liga
    python fanduel_client.py event "<event url>" --open "Alternate Spread"
    python fanduel_client.py events --path football/nfl
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, fields
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlsplit

import requests

API = "https://app.scrapingbee.com/api/v1/"
SITE = "https://sportsbook.fanduel.com"
EVENTS_SITEMAP = f"{SITE}/sitemaps/sportsbook-events.xml"

# League boards listed in FanDuel's own sitemap (sportsbook-custom-pages.xml).
BOARDS = {
    name: f"{SITE}/navigation/{name}"
    for name in ("nfl", "nba", "nhl", "ncaaf", "ncaab", "wnba")
}

# From robots.txt. The league rules are written "/football/nfl$/". We read that
# as "stay off the league page itself"; event pages below it are in the sitemap.
ROBOTS_EXACT = {
    "/baseball/mlb", "/basketball/nba", "/basketball/ncaab",
    "/basketball/ncaa-basketball", "/basketball/ncaa-basketball-mens-matches",
    "/football/nfl", "/football/ncaaf", "/football/ncaa-football",
    "/football/ncaa-football-matches", "/ice-hockey/nhl",
}
ROBOTS_PREFIX = (
    "/forgot-password", "/join", "/login", "/reality-check", "/faq",
    "/my-bets", "/privacy", "/refer",
)
ROBOTS_QUERY = {"ampSessionId", "ampDeviceId", "amp_session_id", "amp_device_id"}

# A price button, on any page type. Used as wait_for and as the success check.
PRICE_BUTTON = '[role="button"][aria-label*=", +"], [role="button"][aria-label*=", -"]'

# Cards keep mounting after the first price appears. Without this pause, prop and
# college boards came back short (42 of 96 prices). The wait costs no credits.
SETTLE_MS = 8000

# A normal render takes 15 to 20 seconds, but a few stall. Past this limit the
# call ends as an unbilled HTTP 500 and is retried, which beats waiting it out.
TIMEOUT_MS = 40000

PRICE = re.compile(r"^(?P<body>.+), (?P<price>[+-]\d{3,})(?: Odds)?$")
NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
OVER_UNDER = re.compile(r"^(Over|Under) (\d+(?:\.\d+)?)$", re.I)
TRAILING_LINE = re.compile(r"^(.+?) ([+-]) ?(\d+(?:\.\d+)?)$")  # "Houston Texans + 2.5"
EVENT_PATH = re.compile(r"/([^/?]+)-(\d{6,})(?:\?|$)")


class ScrapeError(RuntimeError):
    pass


@dataclass
class Price:
    event_id: str | None
    event: str | None
    start: str | None
    market: str | None
    selection: str
    line: float | None
    american: int

    @property
    def decimal(self) -> float:
        a = self.american
        return round(1 + (a / 100 if a > 0 else 100 / -a), 4)

    @property
    def implied(self) -> float:
        """Probability implied by the price, bookmaker margin included."""
        a = self.american
        return 100 / (a + 100) if a > 0 else -a / (-a + 100)


# ------------------------------------------------------------------ label grammar


def parse_label(label: str) -> tuple[str | None, str, float | None, int] | None:
    """Turn one aria-label into (market, selection, line, american price)."""
    m = PRICE.match(label.strip())
    if not m or label.startswith("Add to betslip"):
        return None
    price = int(m["price"])
    parts = m["body"].split(", ")
    last = parts[-1]

    total = OVER_UNDER.match(last)
    if total:  # "Total Points, Houston Texans, OVER, Over 36.5"
        market = parts[0] if len(parts) > 1 else None
        return market, total[1].title(), float(total[2]), price
    if len(parts) >= 3 and NUMBER.match(last):  # "Spread, Houston Texans, -7"
        return parts[0], ", ".join(parts[1:-1]), float(last), price
    if len(parts) >= 2:  # "Moneyline, Houston Texans"
        return parts[0], ", ".join(parts[1:]), None, price
    if last == "both to tie":
        return "Match Result", "Draw", None, price
    if last.endswith(" to win"):
        return "Match Result", last[: -len(" to win")], None, price
    alt = TRAILING_LINE.match(last)
    if alt:  # "Philadelphia Eagles -2.5" inside an alternate line market
        return None, alt[1], float(alt[2] + alt[3]), price
    return None, last, None, price  # a player under a market heading


# -------------------------------------------------------------------- page parser


class _Tokens(HTMLParser):
    """Flatten a page to the four things that matter, in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple[str, str]] = []
        self.collapsed: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        label = a.get("aria-label") or ""
        if tag == "a" and EVENT_PATH.search(a.get("href") or ""):
            self.tokens.append(("event", a["href"]))
        elif tag == "time" and a.get("datetime"):
            self.tokens.append(("time", a["datetime"]))
        elif "aria-expanded" in a and label:
            if a["aria-expanded"] == "true":
                self.tokens.append(("market", label))
            elif label not in self.collapsed:
                self.collapsed.append(label)
        elif a.get("role") == "heading" and label:
            self.tokens.append(("heading", label))
        elif a.get("role") == "button" and PRICE.match(label.strip()):
            self.tokens.append(("price", label))


def split_event(href: str) -> tuple[str, str]:
    """'/football/nfl/houston-texans-@-philadelphia-eagles-35610172' -> id, name"""
    m = EVENT_PATH.search(unquote(href))
    return m[2], m[1].replace("-", " ").title()


def _tokenise(html: str) -> _Tokens:
    p = _Tokens()
    p.feed(html)
    return p


def sports_events(html: str) -> list[dict]:
    """The SportsEvent JSON-LD blocks: clean names and UTC start times, no odds."""
    found = []
    for block in re.findall(r'(?s)<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "SportsEvent":
                found.append(item)
    return found


def parse_board(html: str) -> list[Price]:
    """Prices from a league, competition or prop board.

    Two card layouts exist. A game card has the event link first, then its
    prices, then the same link again. A prop card lists players first and puts
    the event link last. The first price on the page tells them apart.
    """
    tokens = _tokenise(html).tokens
    kinds = [k for k, _ in tokens if k in ("event", "price")]
    link_last = bool(kinds) and kinds[0] == "price"

    rows: list[Price] = []
    pending: list[Price] = []
    starts: dict[str, str] = {}
    open_card: str | None = None
    last_event: str | None = None
    heading: str | None = None

    for kind, value in tokens:
        if kind in ("market", "heading"):
            heading = value
        elif kind == "event":
            event_id, name = split_event(value)
            if link_last:
                for row in pending:
                    row.event_id, row.event = event_id, name
                pending = []
            else:
                open_card = None if open_card == value else value
            last_event = event_id
        elif kind == "time" and last_event:
            starts.setdefault(last_event, value)
        elif kind == "price":
            parsed = parse_label(value)
            if not parsed:
                continue
            market, selection, line, american = parsed
            event_id, name = split_event(open_card) if open_card else (None, None)
            row = Price(event_id, name, None, market or heading, selection, line, american)
            rows.append(row)
            if link_last:
                pending.append(row)

    known = {split_event(e["url"])[0]: e for e in sports_events(html) if EVENT_PATH.search(e.get("url") or "")}
    for row in rows:
        if row.event_id:
            data = known.get(row.event_id, {})
            row.event = data.get("name") or row.event
            row.start = data.get("startDate") or starts.get(row.event_id)
    return rows


def parse_event(html: str, url: str) -> tuple[list[Price], list[str]]:
    """Prices from the open markets of one event page, plus the collapsed ones."""
    p = _tokenise(html)
    event_id, name = split_event(url)
    start = None
    for data in sports_events(html):
        name, start = data.get("name") or name, data.get("startDate")
    rows, heading = [], None
    for kind, value in p.tokens:
        if kind == "market":
            heading = value
        elif kind == "price" and (parsed := parse_label(value)):
            market, selection, line, american = parsed
            rows.append(Price(event_id, name, start, market or heading, selection, line, american))
    return rows, p.collapsed


# ------------------------------------------------------------------------- client


def check_url(url: str) -> str:
    """Refuse anything outside the sportsbook or covered by its robots.txt."""
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc != "sportsbook.fanduel.com":
        raise ScrapeError(f"not a sportsbook.fanduel.com URL: {url}")
    path = u.path.rstrip("/")
    if (path in ROBOTS_EXACT or path.startswith(ROBOTS_PREFIX)
            or ROBOTS_QUERY & {k for k, _ in parse_qsl(u.query, keep_blank_values=True)}):
        raise ScrapeError(f"robots.txt asks crawlers to skip {path}, use /navigation/<league>")
    return url


class FanDuelClient:
    def __init__(self, api_key: str | None = None, country_code: str = "us") -> None:
        self.key = api_key or os.environ.get("SCRAPINGBEE_API_KEY")
        if not self.key:
            raise SystemExit("set SCRAPINGBEE_API_KEY")
        self.country_code = country_code
        self.credits = 0

    def _get(self, url: str, tries: int = 3, **params) -> str:
        params = {"url": url, "country_code": self.country_code, **params}
        for attempt in range(tries):
            r = requests.get(API, params=params, timeout=150,
                             headers={"Authorization": f"Bearer {self.key}"})
            self.credits += int(r.headers.get("spb-cost") or 0)
            if r.status_code == 200:
                r.encoding = "utf-8"
                return r.text
            if r.status_code < 500 and r.status_code != 429:
                raise ScrapeError(f"HTTP {r.status_code}: {r.text[:200]}")
            if attempt < tries - 1:
                time.sleep(2 * 2 ** attempt)  # ScrapingBee does not bill a 500
        raise ScrapeError(f"HTTP {r.status_code} after {tries} tries: {url}")

    def _render(self, url: str, parse, tries: int = 2, **params):
        """Render, parse, and retry a 200 that carried no prices (it is billed)."""
        check_url(url)
        for _ in range(tries):
            result = parse(self._get(url, render_js="true", **params))
            if result[0] if isinstance(result, tuple) else result:
                return result
        raise ScrapeError(f"no price buttons on {url}")

    def board(self, league_or_url: str, tab: str | None = None) -> list[Price]:
        url = BOARDS.get(league_or_url, league_or_url)
        if tab:
            url += f"?tab={tab}"
        return self._render(url, parse_board, wait_for=PRICE_BUTTON,
                            wait=SETTLE_MS, timeout=TIMEOUT_MS)

    def event(self, url: str, open_markets: tuple[str, ...] = ()) -> tuple[list[Price], list[str]]:
        params: dict[str, str | int] = {
            "wait_for": PRICE_BUTTON, "wait": SETTLE_MS, "timeout": TIMEOUT_MS}
        if open_markets:  # click the same headings a visitor would
            steps: list[dict] = [{"wait_for": PRICE_BUTTON}, {"wait": 3000}]
            for name in open_markets:
                selector = f'[aria-expanded="false"][aria-label={json.dumps(name)}]'
                steps += [{"click": selector}, {"wait": 1200}]
            params = {"timeout": TIMEOUT_MS,
                      "js_scenario": json.dumps({"strict": False, "instructions": steps})}
        return self._render(url, lambda html: parse_event(html, url), **params)

    def event_urls(self, path: str = "/") -> list[str]:
        """Every event page in the sitemap under `path`. One credit, no browser."""
        path = "/" + path.strip("/")
        xml = self._get(EVENTS_SITEMAP, render_js="false")
        locs = re.findall(r"<loc>\s*([^<\s]+)", xml)
        return list(dict.fromkeys(
            u for u in locs if "?" not in u and urlsplit(u).path.startswith(path)))


# ---------------------------------------------------------------------------- cli


def no_vig(rows: list[Price]) -> list[tuple[Price, float, float]]:
    """(price, fair probability, overround) for every complete main market."""
    groups: dict[tuple, list[Price]] = {}
    for r in rows:
        if r.event_id and r.market:
            key = abs(r.line) if r.line is not None else None
            groups.setdefault((r.event_id, r.market, key), []).append(r)
    out = []
    for (_, market, _), g in groups.items():
        if len(g) != (3 if market == "Match Result" and any(x.selection == "Draw" for x in g) else 2):
            continue
        booksum = sum(x.implied for x in g)
        out += [(x, x.implied / booksum, booksum - 1) for x in g]
    return out


def save(rows: list[Price], csv_path: str | None, json_path: str | None) -> None:
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, [x.name for x in fields(Price)] + ["decimal", "implied"])
            w.writeheader()
            for r in rows:
                w.writerow({**asdict(r), "decimal": r.decimal, "implied": round(r.implied, 4)})
    if json_path:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump([asdict(r) for r in rows], f, indent=2, ensure_ascii=False)


def show(rows: list[Price]) -> None:
    event = object()
    for r in rows:
        if r.event_id != event:
            event = r.event_id
            print(f"\n{r.event or 'No single event'}  {r.start or ''}".rstrip())
        line = "" if r.line is None else f"{r.line:+g}" if r.selection not in ("Over", "Under") else f"{r.line:g}"
        print(f"  {(r.market or '')[:28]:28}  {r.selection[:26]:26} {line:>6} {r.american:+6d}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="FanDuel Sportsbook odds through ScrapingBee")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("board", help="all prices on a league or competition board")
    b.add_argument("target", help=f"{', '.join(BOARDS)} or a sportsbook URL")
    b.add_argument("--tab", help="for example anytime-tds or super-bowl")
    b.add_argument("--no-vig", action="store_true", help="print fair probabilities and the overround")
    e = sub.add_parser("event", help="one event page")
    e.add_argument("url")
    e.add_argument("--open", action="append", default=[], metavar="MARKET",
                   help="expand a collapsed market first, repeatable")
    s = sub.add_parser("events", help="event URLs from the sitemap")
    s.add_argument("--path", default="/", help="for example football/nfl")
    for p in (b, e):
        p.add_argument("--csv")
        p.add_argument("--json")
    a = ap.parse_args()

    fd = FanDuelClient()
    if a.cmd == "events":
        urls = fd.event_urls(a.path)
        print("\n".join(urls))
        print(f"{len(urls)} events, {fd.credits} credits", file=sys.stderr)
        return
    closed: list[str] = []
    if a.cmd == "board":
        rows = fd.board(a.target, a.tab)
    else:
        rows, closed = fd.event(a.url, tuple(a.open))
    if getattr(a, "no_vig", False):
        for r, fair, over in no_vig(rows):
            print(f"{r.event[:44]:44} {r.market[:12]:12} {r.selection[:22]:22} "
                  f"{r.american:+6d}  fair {fair:6.1%}  overround {over:5.2%}")
    else:
        show(rows)
    save(rows, a.csv, a.json)
    games = len({r.event_id for r in rows if r.event_id})
    print(f"\n{len(rows)} prices, {games} events, {fd.credits} credits", file=sys.stderr)
    if closed:
        print(f"{len(closed)} collapsed markets, e.g. {', '.join(closed[:4])}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except ScrapeError as err:
        sys.exit(f"error: {err}")
