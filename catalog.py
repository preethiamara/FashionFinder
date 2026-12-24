"""
Local product catalogue built by crawling Shopify fashion stores.

Many independent and international brands run on Shopify, which publishes
each store's catalogue as public JSON at /products.json. Crawling those
gives us, at no per-search cost, far richer data than a search-results
page: full descriptions, fabric content, tags, colour/size options.

Crawl (run occasionally, e.g. daily):
    python catalog.py                 # every store in stores.json
    python catalog.py ohpolly.com     # one store
    python catalog.py --stats         # what's in the catalogue

Politeness: we check robots.txt, honour Crawl-delay (default 1s between
requests), send an identifying User-Agent, and cap pages per store.
"""

import html
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.robotparser
from datetime import datetime, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("CATALOG_DB", os.path.join(HERE, "catalog.db"))
STORES_PATH = os.path.join(HERE, "stores.json")

USER_AGENT = "FashionFinderBot/0.1 (personal shopping-search project)"
DEFAULT_DELAY = 1.0
MAX_PAGES = int(os.environ.get("CATALOG_MAX_PAGES", "20"))  # 250 products per page

CURRENCY_SYMBOLS = {
    "USD": "$", "GBP": "£", "EUR": "€", "CAD": "CA$", "AUD": "A$", "INR": "₹",
    "JPY": "¥", "DKK": "kr ", "SEK": "kr ", "NOK": "kr ", "SGD": "S$",
    "AED": "AED ", "MXN": "MX$", "BRL": "R$", "NZD": "NZ$",
}
REGION_CURRENCY = {
    "us": "USD", "uk": "GBP", "ca": "CAD", "au": "AUD", "in": "INR", "de": "EUR",
    "fr": "EUR", "it": "EUR", "es": "EUR", "nl": "EUR", "dk": "DKK", "se": "SEK",
    "jp": "JPY", "sg": "SGD", "ae": "AED", "mx": "MXN", "br": "BRL",
}

# Rough USD value of one unit of each currency. Only used to check prices
# against the shopper's budget (with 10% leeway), never shown as a price.
# Update now and then; being a few percent off doesn't matter here.
APPROX_USD = {
    "USD": 1.0, "GBP": 1.27, "EUR": 1.08, "CAD": 0.72, "AUD": 0.65, "NZD": 0.59,
    "INR": 0.012, "JPY": 0.0066, "DKK": 0.145, "SEK": 0.094, "NOK": 0.092,
    "SGD": 0.74, "AED": 0.272, "MXN": 0.054, "BRL": 0.18,
}
BUDGET_LEEWAY = 1.10


def to_region_currency(amount: float, cur: str, region_cur: str):
    """Approximate `amount` in the shopper's currency, or None if unknown."""
    if cur == region_cur:
        return amount
    if cur in APPROX_USD and region_cur in APPROX_USD:
        return amount * APPROX_USD[cur] / APPROX_USD[region_cur]
    return None


SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    domain TEXT PRIMARY KEY,
    name TEXT, region TEXT, currency TEXT,
    product_count INTEGER, crawled_at TEXT, status TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS products USING fts5(
    title, product_type, tags, options, vendor, body,
    domain UNINDEXED, product_id UNINDEXED, price UNINDEXED,
    compare_at UNINDEXED, image UNINDEXED, url UNINDEXED,
    tokenize = 'porter unicode61'
);
"""


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# ------------------------------------------------------------------ crawling

def _strip_html(text: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _product_row(p: dict, domain: str):
    variants = p.get("variants") or []
    available = [v for v in variants if v.get("available", True)]
    if variants and not available:
        return None  # sold out everywhere — not useful to show
    prices = [float(v["price"]) for v in (available or variants) if v.get("price")]
    if not prices:
        return None
    compare = [float(v["compare_at_price"]) for v in variants if v.get("compare_at_price")]
    options = " ".join(
        f"{o.get('name', '')} {' '.join(o.get('values') or [])}" for o in p.get("options") or []
    )
    tags = p.get("tags")
    tags = " ".join(tags) if isinstance(tags, list) else (tags or "")
    images = p.get("images") or []
    return (
        p.get("title") or "",
        p.get("product_type") or "",
        tags,
        options,
        p.get("vendor") or "",
        _strip_html(p.get("body_html"))[:2000],
        domain,
        str(p.get("id")),
        min(prices),
        max(compare) if compare else None,
        images[0].get("src") if images else None,
        f"https://{domain}/products/{p.get('handle')}",
    )


def crawl_store(conn, store: dict, session=None, log=print) -> int:
    domain = store["domain"]
    base = f"https://{domain}"
    s = session or requests.Session()
    s.headers["User-Agent"] = USER_AGENT

    rp = urllib.robotparser.RobotFileParser()
    try:
        r = s.get(f"{base}/robots.txt", timeout=15)
        rp.parse(r.text.splitlines() if r.ok else [])
    except requests.RequestException:
        rp.parse([])
    if not rp.can_fetch(USER_AGENT, f"{base}/products.json"):
        _save_store(conn, store, None, 0, "blocked by robots.txt")
        log(f"  {domain}: robots.txt disallows /products.json — skipped")
        return 0
    delay = max(DEFAULT_DELAY, float(rp.crawl_delay(USER_AGENT) or 0))

    currency = None
    try:
        currency = s.get(f"{base}/cart.js", timeout=15).json().get("currency")
    except (requests.RequestException, ValueError):
        pass
    currency = currency or REGION_CURRENCY.get(store.get("region") or "")

    rows = []
    for page in range(1, MAX_PAGES + 1):
        time.sleep(delay)
        try:
            r = s.get(f"{base}/products.json", params={"limit": 250, "page": page}, timeout=30)
        except requests.RequestException as exc:
            log(f"  {domain}: page {page} failed ({exc}) — stopping")
            break
        if r.status_code == 429:
            log(f"  {domain}: rate limited — stopping early")
            break
        if not r.ok:
            break
        try:
            batch = r.json().get("products", [])
        except ValueError:
            break
        if not batch:
            break
        rows.extend(row for row in (_product_row(p, domain) for p in batch) if row)
        log(f"  {domain}: page {page}, {len(rows)} products so far")

    if not rows:
        _save_store(conn, store, currency, 0, "no products")
        return 0
    with conn:  # swap this store's products atomically
        conn.execute("DELETE FROM products WHERE domain = ?", (domain,))
        conn.executemany(f"INSERT INTO products VALUES ({','.join('?' * 12)})", rows)
    _save_store(conn, store, currency, len(rows), "ok")
    return len(rows)


def _save_store(conn, store, currency, count, status):
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO stores VALUES (?,?,?,?,?,?,?)",
            (store["domain"], store.get("name"), store.get("region"), currency, count,
             datetime.now(timezone.utc).isoformat(timespec="seconds"), status),
        )


def load_stores() -> list:
    with open(STORES_PATH) as f:
        return json.load(f)["stores"]


# ------------------------------------------------------------------ searching

_conn = None

FTS_STOP = {
    "a", "an", "and", "the", "of", "with", "in", "on", "for", "to", "or", "none",
    "no", "null", "unknown", "regular", "standard", "n", "na", "visible", "style",
}


def _words(value) -> list:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        value = " ".join(str(v) for v in value if v)
    return [w for w in re.findall(r"[a-z0-9]+", str(value).lower()) if w not in FTS_STOP and len(w) > 1]


def _fts_or(words) -> str:
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


def available() -> bool:
    return os.path.exists(DB_PATH)


CANDIDATES = 1500  # rows the text index hands to the closer scoring below

# Some stores write titles and tags in French or German.
TRANSLATE = {
    "noir": "black", "noire": "black", "blanc": "white", "blanche": "white", "rouge": "red",
    "bleu": "blue", "vert": "green", "marron": "brown", "haut": "top", "jupe": "skirt",
    "robe": "dress", "veste": "jacket", "pantalon": "pant", "fleuri": "floral",
    "velour": "velvet", "manche": "sleeve", "longue": "long", "courte": "short",
    "dentelle": "lace", "maille": "knit", "soie": "silk", "coton": "cotton",
    "bouton": "button", "volant": "ruffle", "strick": "knit", "hosen": "pant",
    "kleid": "dress", "kleider": "dress", "jacke": "jacket", "jacken": "jacket", "hemd": "shirt",
}

# How much a word from each part of the description counts.
DETAIL_WEIGHTS = {
    "search_phrase": 1.0, "material_appearance": 0.6, "pattern": 0.6, "neckline": 0.5,
    "length": 0.5, "distinctive_features": 0.5, "sleeve": 0.4, "fit": 0.4, "closure": 0.4,
}
COLOR_WEIGHT = 2.0


def _tokens(text) -> set:
    import ranking

    return {TRANSLATE.get(t, t) for t in ranking.tokenize(text)}


_row_tokens = {}  # product url -> tokens of each field; filled in as products come up


def _fields(row):
    toks = _row_tokens.get(row["url"])
    if toks is None:
        toks = _row_tokens[row["url"]] = (
            _tokens(row["title"]), _tokens(row["product_type"]), _tokens(row["options"]),
            _tokens(row["tags"]), _tokens(row["body"][:900]),
        )
    return toks


def _score_rows(attributes: dict, rows: list) -> list:
    """Order candidates by how well they fit the described garment.

    bm25 treats every word alike. This knows that color and garment type
    matter most, that navy is nearly blue, that a rare word ("feather") says
    more than a common one ("long"), and that contradictions count against."""
    import ranking as R

    phrase, color = _tokens(attributes.get("search_phrase")), attributes.get("color") or []
    color = color if isinstance(color, list) else [color]

    def family(colors):
        return set().union(*(R._color_family(c) for c in colors))

    main = _tokens(color[0]) & R.COLORS if color else set()
    main_family, any_family = family(main), family(_tokens(color) & R.COLORS)

    details = {}
    for key, weight in DETAIL_WEIGHTS.items():
        for t in _tokens(attributes.get(key)) - R.COLORS - R.ALL_TYPES:
            details[t] = max(details.get(t, 0), weight)
    types = R._types_in(_tokens(attributes.get("subcategory"))) or R._types_in(
        _tokens(attributes.get("category"))
    )
    shape = _tokens([attributes.get(k) for k in ("search_phrase", "fit", "length", "sleeve")])
    shape &= set(R.OPPOSITES)
    opposite = {o for t in shape for o in R.OPPOSITES[t]} - shape

    fields = [_fields(r) for r in rows]
    everything = [set().union(*f) for f in fields]
    rarity = {
        t: math.log((len(rows) + 1) / (sum(t in e for e in everything) + 1)) for t in details
    }

    scored = []
    for title, ptype, options, tags, body in fields:
        score = 0.0
        for t, weight in details.items():
            where = (1.0 if t in title else 0.9 if t in ptype or t in options
                     else 0.6 if t in tags else 0.5 if t in body else 0.0)
            score += weight * rarity[t] * where
        shown = (title | options) & R.COLORS
        if main:
            score += COLOR_WEIGHT * (
                1.0 if shown & main else 0.8 if shown & main_family else 0.5 if shown & any_family
                else 0.45 if (tags | body) & main_family else 0.0
            )
        if shown and any_family and not shown & any_family:
            score *= 0.5
        kind = R._type_match(types, R._types_in(title) | R._types_in(ptype))
        score *= {1.0: 1.0, 0.0: 0.25}.get(kind, 0.7)
        if opposite & (title | ptype):
            score *= 0.7
        if (title | ptype) & (R.KIDS_TERMS | R.JUNK_TERMS) and not phrase & R.KIDS_TERMS:
            score *= 0.5
        scored.append(score)
    # bm25 (the order the rows came in) and this score catch different
    # products, so blend the two rankings: high in either one is enough.
    by_score = sorted(range(len(rows)), key=lambda i: -scored[i])
    blend = [1 / (20 + i) for i in range(len(rows))]
    for place, i in enumerate(by_score):
        blend[i] += 1 / (20 + place)
    return [rows[i] for i in sorted(range(len(rows)), key=lambda i: -blend[i])]


def search(
    attributes: dict, max_price: float = None, region: str = None, limit: int = 150, per_store: int = 15
) -> list:
    """Find catalogue products matching the garment: the text index picks
    candidates of the same or a related type, then _score_rows orders them."""
    global _conn
    if not available():
        return []
    if _conn is None:
        _conn = connect()

    import ranking  # for garment-type groups

    named = _words([attributes.get(k) for k in ("subcategory", "category", "search_phrase")])
    garment = {w for w in named if ranking._stem(w) in ranking.ALL_TYPES}
    related = set(garment)
    for g in garment:
        for group in ranking.TYPE_GROUPS:
            if ranking._stem(g) in group:
                related |= group
    related |= {word for word, english in TRANSLATE.items() if english in related}
    detail_words = []
    for key in ("color", "material_appearance", "pattern", "fit", "length", "sleeve", "neckline",
                "closure", "distinctive_features", "search_phrase"):
        detail_words += _words(attributes.get(key))

    type_q, details = _fts_or(sorted(related)), _fts_or(detail_words)
    queries = [f"({type_q}) AND ({details})"] if type_q and details else []
    queries += [q for q in (type_q, details) if q]

    rows = []
    for q in queries:
        rows = _conn.execute(
            """SELECT p.*, s.name AS store_name, s.region AS store_region, s.currency
               FROM products p JOIN stores s ON s.domain = p.domain
               WHERE products MATCH ?
               ORDER BY bm25(products, 3.0, 3.0, 2.0, 3.0, 0.0, 1.0)
               LIMIT ?""",
            (q, CANDIDATES),
        ).fetchall()
        if len(rows) >= 10:
            break
    rows = _score_rows(attributes, rows)

    region_cur = REGION_CURRENCY.get((region or "").lower())
    results, per_store_count = [], {}
    for r in rows:
        # Big stores would otherwise crowd out smaller ones in the pool.
        if per_store_count.get(r["domain"], 0) >= per_store:
            continue
        cur = r["currency"]
        local_price = to_region_currency(r["price"], cur, region_cur)
        comparable = local_price is not None
        if max_price and comparable and local_price > max_price * BUDGET_LEEWAY:
            continue
        sym = CURRENCY_SYMBOLS.get(cur, f"{cur} " if cur else "")
        results.append({
            "title": r["title"],
            "source": r["store_name"] or r["domain"],
            "price": f"{sym}{r['price']:,.2f}",
            "link": r["url"],
            "thumbnail": _thumb(r["image"]),
            "description": r["body"][:600],
            "tags": r["tags"],
            "product_type": r["product_type"],
            "on_sale": bool(r["compare_at"] and r["compare_at"] > r["price"]),
            "currency": cur,
            "budget_comparable": comparable,
            "budget_price": local_price,
            "store_region": r["store_region"],
            "origin": "catalog",
        })
        per_store_count[r["domain"]] = per_store_count.get(r["domain"], 0) + 1
        if len(results) >= limit:
            break
    return results


def _thumb(src):
    """Shopify CDN images can be resized via a width param: a small one keeps
    the page and the visual check fast."""
    if not src:
        return None
    sep = "&" if "?" in src else "?"
    return f"{src}{sep}width=400"


def stats() -> list:
    if not available():
        return []
    return [dict(r) for r in connect().execute("SELECT * FROM stores ORDER BY product_count DESC")]


# ------------------------------------------------------------------ CLI

def main(argv):
    conn = connect()
    if "--stats" in argv:
        total = 0
        for s in stats():
            total += s["product_count"] or 0
            print(f"{s['name'] or s['domain']:<22} {s['region']:<3} {s['currency'] or '?':<4} "
                  f"{s['product_count']:>6}  {s['status']:<22} {s['crawled_at']}")
        print(f"total products: {total}")
        return
    stores = load_stores()
    wanted = [a for a in argv if not a.startswith("-")]
    if wanted:
        stores = [s for s in stores if s["domain"] in wanted] or [
            {"name": d, "domain": d, "region": None} for d in wanted
        ]
    session = requests.Session()
    total = 0
    for store in stores:
        print(f"Crawling {store.get('name') or store['domain']}…")
        try:
            total += crawl_store(conn, store, session)
        except Exception as exc:  # one bad store shouldn't stop the run
            print(f"  {store['domain']}: failed ({exc})")
            _save_store(conn, store, None, 0, f"error: {exc}"[:80])
    print(f"Done. {total} products indexed.")


if __name__ == "__main__":
    main(sys.argv[1:])
