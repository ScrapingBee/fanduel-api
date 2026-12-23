# FanDuel API

<p align="center">
  <a href="https://www.scrapingbee.com/">
    <img src="assets/banner.webp" alt="fanduel-api" />
  </a>
</p>

[![checks](https://github.com/ScrapingBee/fanduel-api/workflows/checks/badge.svg)](https://github.com/ScrapingBee/fanduel-api/actions)
[![license](https://img.shields.io/github/license/ScrapingBee/fanduel-api.svg)](LICENSE)

This [FanDuel API](https://www.scrapingbee.com/scrapers/fanduel-api/) client turns public FanDuel Sportsbook pages into typed odds: spreads, moneylines, totals, player props and futures. Every rendered page costs 5 [ScrapingBee](https://www.scrapingbee.com/) credits, and one NFL board returned 192 prices across 32 games.

It works because of an accessibility feature. FanDuel describes each price button in a sentence meant for screen readers:

```html
<div aria-label="Spread, Houston Texans, -7, -110 Odds" role="button" aria-selected="false" tabindex="0"
     class="am an bj bi cp cy ae af cz ii db s cn jy bs y kg kh bv ki h i j ah ai m aj o ak q al">
  <span class="jt ju aw kc ew fr">-7</span>
  <span class="jt ju fe ew kc kd fr">-110</span>
</div>
```

The class names are generated and say nothing. The `aria-label` holds the market, the team, the line and the price, in that order. This README is mostly about reading that one string correctly.

All output below comes from live runs on 2026-12-23. Odds move, so yours will differ.

## Quick start

```bash
pip install requests
export SCRAPINGBEE_API_KEY=your_key
python examples/fanduel_client.py board nfl --csv nfl.csv
```

```text
Houston Texans @ Philadelphia Eagles  2026-12-25T01:15:00.000Z
  Spread                        Houston Texans                 -7   -110
  Moneyline                     Houston Texans                      -370
  Total Points                  Over                         36.5   -110
  Spread                        Philadelphia Eagles            +7   -110
  Moneyline                     Philadelphia Eagles                 +295
  Total Points                  Under                        36.5   -110
...
192 prices, 32 events, 5 credits
```

| File | Job |
|---|---|
| [`examples/fanduel_client.py`](examples/fanduel_client.py) | `FanDuelClient`, the label parser, CSV and JSON export, a command line |
| [`examples/fanduel_line_watch.py`](examples/fanduel_line_watch.py) | compares a board with its last snapshot and logs every move |
| [`examples/fanduel_board.js`](examples/fanduel_board.js) | Node 18+, one JSON line per price, no dependencies |

## The label grammar

Labels come in seven shapes. These are real strings from NFL, NBA, La Liga and futures pages:

| Label | Market | Selection | Line | Price |
|---|---|---|---|---|
| `Spread, Houston Texans, -7, -110 Odds` | Spread | Houston Texans | -7 | -110 |
| `Moneyline, Philadelphia Eagles, +295 Odds` | Moneyline | Philadelphia Eagles | | +295 |
| `Total Points, Houston Texans, OVER, Over 36.5, -110 Odds` | Total Points | Over | 36.5 | -110 |
| `Atletico Madrid to win, -140 Odds` | Match Result | Atletico Madrid | | -140 |
| `both to tie, +280 Odds` | Match Result | Draw | | +280 |
| `Houston Texans + 2.5, -500 Odds` | from the heading | Houston Texans | +2.5 | -500 |
| `Nico Collins, +150` | from the heading | Nico Collins | | +150 |

Three details cause wrong data if you miss them:

- **The word "Odds" is optional.** Game lines have it, props and futures do not.
- **A total names a team.** `Total Points, Houston Texans, OVER` sits in the Texans row of the table, but it is the over for the whole game.
- **One button is an advert.** `Add to betslip. +3475 Odds, $10 wager wins $347.52` is a suggested parlay, not a market.

The parser reads from the right, because the price is always last:

```python
PRICE = re.compile(r"^(?P<body>.+), (?P<price>[+-]\d{3,})(?: Odds)?$")

parse_label("Total Points, Houston Texans, OVER, Over 36.5, -110 Odds")
# ('Total Points', 'Over', 36.5, -110)
parse_label("Houston Texans + 2.5, -500 Odds")
# (None, 'Houston Texans', 2.5, -500)
```

## Matching a price to its game

A label never says which game it belongs to. Position in the document does, and FanDuel uses two layouts:

```text
game card                              prop card
  link  /football/nfl/...-35610172       Nico Collins, +150
  Spread, Houston Texans, ...            Woody Marks, +165
  Moneyline, Houston Texans, ...         ...
  link  /football/nfl/...-35610172       link  /football/nfl/...-35610172
```

On a game card the link opens the group. On a prop card it closes it. Assume the first layout everywhere and every touchdown scorer lands in the previous game. `parse_board()` checks whether the page's first price appears before its first event link, then picks the direction.

Names and kick off times come from the JSON-LD on the same page, joined on the event id at the end of the URL:

```json
{
  "@type": "SportsEvent",
  "name": "Houston Texans @ Philadelphia Eagles",
  "url": "https://sportsbook.fanduel.com/football/nfl/houston-texans-@-philadelphia-eagles-35610172",
  "startDate": "2026-12-25T01:15:00.000Z"
}
```

The JSON-LD has no prices, so it cannot replace the labels.

## What a request needs

FanDuel Sportsbook is a JavaScript app. We requested the same NFL game page at each tier:

| Request | Credits | Size | Odds in the HTML |
|---|---|---|---|
| `render_js=false` | 1 | 11 KB | no, "You need to enable JavaScript to run this app." |
| `render_js=true` | 5 | 580 KB | yes |
| `render_js=false&premium_proxy=true` | 10 | 11 KB | no |
| `render_js=true&premium_proxy=true` | 25 | 561 KB | yes |
| `stealth_proxy=true` | 75 | 526 KB | yes |

The 5 credit tier is enough. Timing matters more than the proxy, because cards keep loading after the first price shows up. These boards all returned HTTP 200:

| Board | `wait_for` only | plus `wait=3000` | plus `wait=8000` |
|---|---|---|---|
| NFL anytime touchdown props | 42 and 54 | 96 | 96 |
| College football | 204 | 222 | 228 |
| NBA | 120 | 120 | 120 |

A short board looks perfectly healthy, so the client always sends both parameters. The extra wait is free:

```python
import os, requests

r = requests.get(
    "https://app.scrapingbee.com/api/v1/",
    headers={"Authorization": f"Bearer {os.environ['SCRAPINGBEE_API_KEY']}"},
    params={
        "url": "https://sportsbook.fanduel.com/navigation/nfl",
        "render_js": "true",
        "country_code": "us",
        "wait_for": '[role="button"][aria-label*=", +"], [role="button"][aria-label*=", -"]',
        "wait": 8000,
        "timeout": 40000,
    },
    timeout=150,
)
print(r.status_code, r.headers["spb-cost"])
```

Most renders took 15 to 20 seconds. A few stalled, so `timeout=40000` ends them early as an HTTP 500, which ScrapingBee does not bill, and the client tries again.

## FanDuel odds API by page type

| You want | Page | Command |
|---|---|---|
| All games in a league | `/navigation/nfl` | `board nfl` |
| A prop or futures board | `/navigation/nfl?tab=anytime-tds` | `board nfl --tab anytime-tds` |
| A soccer competition | `/soccer/spanish-la-liga` | `board <url>` |
| One game | `/football/nfl/<teams>-<id>` | `event <url>` |
| Every event URL | the events sitemap, 1 credit | `events --path football/nfl` |

`nfl`, `nba`, `nhl`, `ncaaf`, `ncaab` and `wnba` work as short names. The board shows whatever FanDuel features that day. During our test the NHL board held six Stanley Cup futures and no games.

### Opening collapsed markets

A game page loads with the main lines open and the rest folded. On Texans at Eagles, 95 headings were still closed after we opened two. Name the ones you need and the client clicks them, as a visitor would:

```bash
python examples/fanduel_client.py event \
  "https://sportsbook.fanduel.com/football/nfl/houston-texans-@-philadelphia-eagles-35610172" \
  --open "Alternate Spread" --open "1st Half Spread"
```

```text
  Alternate Spread              Philadelphia Eagles          -1.5   +320
  Alternate Spread              Houston Texans               +1.5   -460
  Alternate Spread              Philadelphia Eagles          -2.5   +340
  ...
  1st Half Spread               Houston Texans               -3.5   -120
  1st Half Spread               Philadelphia Eagles          +3.5   +100
```

Behind `--open` is a [JavaScript scenario](https://www.scrapingbee.com/documentation/js-scenario/), and the cost stays at 5 credits:

```json
{"strict": false, "instructions": [
  {"wait_for": "[role=\"button\"][aria-label*=\", +\"], [role=\"button\"][aria-label*=\", -\"]"},
  {"wait": 3000},
  {"click": "[aria-expanded=\"false\"][aria-label=\"Alternate Spread\"]"},
  {"wait": 1200}
]}
```

The command also prints how many headings are still closed. Long markets show only their first few selections until someone presses "Show more", which this client does not do.

## Using the FanDuel API in Python

```python
from fanduel_client import FanDuelClient, no_vig

fd = FanDuelClient()
rows = fd.board("nfl")

underdogs = [r for r in rows if r.market == "Moneyline" and r.american >= 250]
for r in underdogs:
    print(r.event, r.selection, r.american, r.decimal, round(r.implied, 3))

print(fd.credits, "credits used")
```

Each row is a `Price` dataclass:

```python
Price(event_id='35610172', event='Houston Texans @ Philadelphia Eagles',
      start='2026-12-25T01:15:00.000Z', market='Spread',
      selection='Houston Texans', line=-7.0, american=-110)
```

`event()` returns two values, the prices and the names of the markets that were still closed. Both methods raise `ScrapeError` when a page has no price buttons, so an empty render never passes as an empty board.

### Taking the margin out

The implied probabilities of both sides add up to more than 100%. The excess is the overround, the bookmaker's margin. `no_vig()` scales it away:

```bash
python examples/fanduel_client.py board nfl --no-vig
```

```text
Houston Texans @ Philadelphia Eagles   Moneyline    Houston Texans           -370  fair  75.7%  overround 4.04%
Houston Texans @ Philadelphia Eagles   Moneyline    Philadelphia Eagles      +295  fair  24.3%  overround 4.04%
Green Bay Packers @ Chicago Bears      Moneyline    Green Bay Packers        +154  fair  37.8%  overround 4.16%
Green Bay Packers @ Chicago Bears      Moneyline    Chicago Bears            -184  fair  62.2%  overround 4.16%
```

Averaged over the 32 NFL games on the board that day:

| Market | Average overround | Range |
|---|---|---|
| Moneyline | 4.04% | 3.66% to 4.22% |
| Spread | 4.69% | 4.55% to 4.76% |
| Total Points | 4.72% | 4.55% to 4.76% |

Scaling both sides equally is the simplest method. It ignores the tendency of longshots to carry more margin, so treat the fair column as an estimate.

## Logging line movement

FanDuel's page shows the current price only. To get a history you have to record it:

```bash
python examples/fanduel_line_watch.py nfl --every 900 --rounds 8
```

We compared a board with one saved seven minutes earlier. Only Packers at Bears had moved:

```text
192 prices, 4 moved, 0 gone, 5 credits so far
    Green Bay Packers @ Chicago Bears | Moneyline | Green Bay Packers: None at +148 -> None at +154
    Green Bay Packers @ Chicago Bears | Total Points | Over: 48.5 at -114 -> 48.5 at -105
    Green Bay Packers @ Chicago Bears | Moneyline | Chicago Bears: None at -178 -> None at -184
    Green Bay Packers @ Chicago Bears | Total Points | Under: 48.5 at -106 -> 48.5 at -115
```

Each move becomes a CSV row with the old and new line, the old and new price, and the change in implied probability. The last snapshot lives in `fanduel_state.json`, so `--rounds 1` works from cron. One read every 15 minutes is 96 a day, or 480 credits per league.

## Node.js

The Node script lets ScrapingBee run the selector through [`extract_rules`](https://www.scrapingbee.com/documentation/data-extraction/), so it receives a list of labels instead of half a megabyte of HTML:

```javascript
const RULES = {
  title: "title",
  labels: { selector: BUTTON, type: "list", output: "@aria-label" },
};
```

```bash
node examples/fanduel_board.js nba
```

```text
{"market":"Spread","selection":"Charlotte Hornets","line":3.5,"american":-114}
{"market":"Moneyline","selection":"Charlotte Hornets","line":null,"american":130}
{"market":"Total Points","selection":"Over","line":207.5,"american":-110}
NBA Odds: Betting Lines, Spreads & Moneylines | FanDuel: 120 prices, 5 credits
```

A flat list loses the document order of links and headings, so these rows carry no game id. Use the Python client when you need one.

## Rules of access

From `https://sportsbook.fanduel.com/robots.txt`, trimmed:

```text
User-agent: *
Disallow: /basketball/nba$/
Disallow: /football/nfl$/
Disallow: /ice-hockey/nhl$/
Disallow: /login/
Disallow: /my-bets/
Sitemap: https://sportsbook.fanduel.com/sitemaps/sitemap-index.xml
```

The `$/` ending is unusual. We take the cautious reading and skip those league pages completely. The `/navigation/` boards and the game pages used here are both listed in FanDuel's own sitemap. `check_url()` refuses the rest before any credit is spent.

robots.txt is not the whole story. The [terms on fanduel.com](https://www.fanduel.com/terms) prohibit robots, spiders and scrapers without written permission, with an exception for RSS feeds. We could not read the separate sportsbook terms, because that page returned no text when rendered. Read both, and get permission or legal advice before you build a product on this data.

This code opens logged out pages only. It has no account, bet slip or bet placement features, and ScrapingBee does not allow scraping behind a login. Boards can differ by state, and `country_code=us` does not let you pick one.

Sports betting is restricted to adults in licensed states. If gambling is causing harm, FanDuel's own pages list 1-800-GAMBLER.

## Costs and related scrapers

A new account has 1,000 free credits, enough for 200 rendered boards. See [pricing](https://www.scrapingbee.com/pricing/) for more, and the [API documentation](https://www.scrapingbee.com/documentation/) for every parameter.

- [Odds API](https://www.scrapingbee.com/scrapers/odds-api/) for reading odds from Oddschecker
- [Polymarket API](https://www.scrapingbee.com/scrapers/polymarket-api/) for prediction market prices
- [Google Sports Results API](https://www.scrapingbee.com/scrapers/google-sports-results-api/) for scores to settle against
- [Football News API](https://www.scrapingbee.com/scrapers/football-news-api/) and [Transfermarkt API](https://www.scrapingbee.com/scrapers/transfermarkt-api/) for soccer context

## FAQ

**Does FanDuel have an official public API?**
We found no public developer API or odds feed mentioned in FanDuel's terms or in the index it publishes for AI tools. This repo reads the public web pages instead.

**What does a FanDuel sportsbook API return?**
Here, one row per price: event id, event name, start time, market, selection, line and American odds. Decimal odds and implied probability are calculated for you and included in the CSV.

**How do I use the FanDuel API in Python?**
Install `requests`, set `SCRAPINGBEE_API_KEY`, and call `FanDuelClient().board("nfl")`. The list it returns loads straight into pandas or a CSV file.

**Is there a free FanDuel odds API?**
The code is MIT licensed. Requests go through ScrapingBee at 5 credits per board, and the 1,000 trial credits need no card.

**Can I get FanDuel player props?**
Yes. Use a league prop tab such as `board nfl --tab anytime-tds`, a tab on a game page such as `?tab=passing-props`, or `--open` with the market's name.

**Can I get historical FanDuel odds?**
Not from these pages, which show current prices only. Run `fanduel_line_watch.py` on a schedule to build your own history.

**Why is my FanDuel scraper returning an empty page?**
Without JavaScript the site sends an 11 KB shell with HTTP 200. Set `render_js=true`, wait for a price button, then add a few seconds so the remaining cards can load.

## License

MIT. See [LICENSE](LICENSE).
