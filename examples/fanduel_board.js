// FanDuel board as JSON lines. Node 18+, no dependencies.
// ScrapingBee runs the selectors, so only the labels travel back, not the page.
//
//   SCRAPINGBEE_API_KEY=... node fanduel_board.js nba
//   SCRAPINGBEE_API_KEY=... node fanduel_board.js "https://sportsbook.fanduel.com/soccer?tab=epl"

const API = "https://app.scrapingbee.com/api/v1/";
const BUTTON = '[role="button"][aria-label*=", +"], [role="button"][aria-label*=", -"]';
const LEAGUES = ["nfl", "nba", "nhl", "ncaaf", "ncaab", "wnba"];

const RULES = {
  title: "title",
  labels: { selector: BUTTON, type: "list", output: "@aria-label" },
};

function parseLabel(label) {
  const m = label.match(/^(.+), ([+-]\d{3,})(?: Odds)?$/);
  if (!m || label.startsWith("Add to betslip")) return null;
  const american = Number(m[2]);
  const parts = m[1].split(", ");
  const last = parts.at(-1);
  const total = last.match(/^(Over|Under) (\d+(?:\.\d+)?)$/i);
  if (total) return { market: parts.length > 1 ? parts[0] : null, selection: total[1], line: Number(total[2]), american };
  if (parts.length >= 3 && /^[+-]?\d+(\.\d+)?$/.test(last)) {
    return { market: parts[0], selection: parts.slice(1, -1).join(", "), line: Number(last), american };
  }
  if (parts.length >= 2) return { market: parts[0], selection: parts.slice(1).join(", "), line: null, american };
  if (last === "both to tie") return { market: "Match Result", selection: "Draw", line: null, american };
  if (last.endsWith(" to win")) return { market: "Match Result", selection: last.slice(0, -7), line: null, american };
  return { market: null, selection: last, line: null, american };
}

async function fetchLabels(url, tries = 3) {
  const qs = new URLSearchParams({
    url,
    render_js: "true",
    country_code: "us",
    wait_for: BUTTON,
    wait: "8000", // cards keep mounting after the first price appears
    timeout: "40000", // a stalled render becomes an unbilled 500 and is retried
    extract_rules: JSON.stringify(RULES),
  });
  for (let i = 0; i < tries; i++) {
    const res = await fetch(`${API}?${qs}`, {
      headers: { Authorization: `Bearer ${process.env.SCRAPINGBEE_API_KEY}` },
    });
    if (res.ok) return { data: await res.json(), cost: res.headers.get("spb-cost") };
    if (res.status < 500) throw new Error(`HTTP ${res.status}: ${(await res.text()).slice(0, 200)}`);
    await new Promise((r) => setTimeout(r, 2000 * 2 ** i)); // a 500 is not billed
  }
  throw new Error(`gave up after ${tries} tries: ${url}`);
}

async function main() {
  if (!process.env.SCRAPINGBEE_API_KEY) throw new Error("set SCRAPINGBEE_API_KEY");
  const target = process.argv[2] ?? "nfl";
  const url = LEAGUES.includes(target) ? `https://sportsbook.fanduel.com/navigation/${target}` : target;
  const { data, cost } = await fetchLabels(url);
  const rows = data.labels.map(parseLabel).filter(Boolean);
  for (const row of rows) console.log(JSON.stringify(row));
  console.error(`${data.title}: ${rows.length} prices, ${cost} credits`);
}

main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
