"""
Shared core functions for the clothing finder — no LangChain/tool decorators
both the CLI agent and the Flask web app can callthese directly.

Requires:
  - GOOGLE_API_KEY   (Gemini, via Google AI Studio — vision model)
  - SERPAPI_API_KEY  (Google Lens + Google Shopping access)
"""

import os
import re
import json
import time
import mimetypes
import requests
from itertools import zip_longest
from urllib.parse import urlsplit
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, TimeoutError as FutureTimeout, wait

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
SERPAPI_KEY = None
GOOGLE_API_KEY = None


class ModelBusyError(RuntimeError):
    """Every Gemini model failed for a passing reason; trying later should work."""


class MissingKeyError(RuntimeError):
    """A required API key hasn't been set up yet."""


def _read_env_file() -> dict:
    values = {}
    try:
        with open(ENV_PATH, encoding="utf-8-sig") as f:
            for line in f:
                name, sep, value = line.strip().removeprefix("export ").partition("=")
                if sep and not name.startswith("#"):
                    values[name.strip()] = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return values


def load_keys() -> None:
    """Read API keys from the environment, or else from the private .env file.
    Called on every lookup, so saving .env takes effect without a restart."""
    global SERPAPI_KEY, GOOGLE_API_KEY, _client
    file_values = _read_env_file()
    google = os.environ.get("GOOGLE_API_KEY") or file_values.get("GOOGLE_API_KEY") or None
    if google != GOOGLE_API_KEY:
        _client = None  # rebuild the client with the new key
    GOOGLE_API_KEY = google
    SERPAPI_KEY = os.environ.get("SERPAPI_API_KEY") or file_values.get("SERPAPI_API_KEY") or None


def redact(text) -> str:
    """Strip API keys from a message before it is logged or shown."""
    text = str(text)
    for key in (GOOGLE_API_KEY, SERPAPI_KEY):
        if key:
            text = text.replace(key, "[hidden]")
    return text


# Flash-Lite describes garments about as well as full Flash but answers in
# ~2s instead of 20-30s. The others are backups for when it's overloaded.
VISION_MODELS = list(dict.fromkeys([
    os.environ.get("VISION_MODEL") or "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-flash-latest",
]))
GEMINI_TIMEOUT_S = 12  # fast models normally answer in 1-6s; past this, move on
SLOW_MODEL_TIMEOUT_S = 25  # last resort, full Flash
BACKUP_AFTER_S = 5  # no answer by now: also ask the next model, use whichever is first
SEARCH_TIMEOUT_S = 16  # show what we have rather than wait for a stalled source
EARLY_RESULTS_S = 3  # if a source is slower than this, show the others first


def log(message) -> None:
    print(redact(message), flush=True)

# One pooled HTTP session so repeated SerpAPI calls reuse connections.
_http = requests.Session()

_client = None
load_keys()
# Models differ in which "don't think" setting they accept. We try these in
# order and remember, per model, the first one that works.
_THINKING_CONFIGS = [
    types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
    types.ThinkingConfig(thinking_budget=0),
    None,
]
_thinking_idx = {}  # model name -> index into _THINKING_CONFIGS


def _get_client():
    global _client
    if _client is None:
        if not GOOGLE_API_KEY:
            raise MissingKeyError(
                "No Gemini API key yet. Paste it after GOOGLE_API_KEY= in the .env file, "
                "save, and try again."
            )
        _client = genai.Client(api_key=GOOGLE_API_KEY)
    return _client


# Regions the user can shop in. gl/hl/google_domain go to Google Shopping,
# amazon_domain to SerpAPI's Amazon engine.
REGIONS = {
    "us": {"name": "United States", "gl": "us", "hl": "en", "google_domain": "google.com", "amazon_domain": "amazon.com", "currency": "$"},
    "uk": {"name": "United Kingdom", "gl": "uk", "hl": "en", "google_domain": "google.co.uk", "amazon_domain": "amazon.co.uk", "currency": "£"},
    "ca": {"name": "Canada", "gl": "ca", "hl": "en", "google_domain": "google.ca", "amazon_domain": "amazon.ca", "currency": "CA$"},
    "au": {"name": "Australia", "gl": "au", "hl": "en", "google_domain": "google.com.au", "amazon_domain": "amazon.com.au", "currency": "A$"},
    "in": {"name": "India", "gl": "in", "hl": "en", "google_domain": "google.co.in", "amazon_domain": "amazon.in", "currency": "₹"},
    "de": {"name": "Germany", "gl": "de", "hl": "de", "google_domain": "google.de", "amazon_domain": "amazon.de", "currency": "€"},
    "fr": {"name": "France", "gl": "fr", "hl": "fr", "google_domain": "google.fr", "amazon_domain": "amazon.fr", "currency": "€"},
    "it": {"name": "Italy", "gl": "it", "hl": "it", "google_domain": "google.it", "amazon_domain": "amazon.it", "currency": "€"},
    "es": {"name": "Spain", "gl": "es", "hl": "es", "google_domain": "google.es", "amazon_domain": "amazon.es", "currency": "€"},
    "nl": {"name": "Netherlands", "gl": "nl", "hl": "nl", "google_domain": "google.nl", "amazon_domain": "amazon.nl", "currency": "€"},
    "dk": {"name": "Denmark", "gl": "dk", "hl": "da", "google_domain": "google.dk", "amazon_domain": "amazon.de", "currency": "kr"},
    "se": {"name": "Sweden", "gl": "se", "hl": "sv", "google_domain": "google.se", "amazon_domain": "amazon.se", "currency": "kr"},
    "jp": {"name": "Japan", "gl": "jp", "hl": "ja", "google_domain": "google.co.jp", "amazon_domain": "amazon.co.jp", "currency": "¥"},
    "sg": {"name": "Singapore", "gl": "sg", "hl": "en", "google_domain": "google.com.sg", "amazon_domain": "amazon.sg", "currency": "S$"},
    "ae": {"name": "UAE", "gl": "ae", "hl": "en", "google_domain": "google.ae", "amazon_domain": "amazon.ae", "currency": "AED"},
    "mx": {"name": "Mexico", "gl": "mx", "hl": "es", "google_domain": "google.com.mx", "amazon_domain": "amazon.com.mx", "currency": "MX$"},
    "br": {"name": "Brazil", "gl": "br", "hl": "pt", "google_domain": "google.com.br", "amazon_domain": "amazon.com.br", "currency": "R$"},
}
DEFAULT_REGION = "us"


def get_region(code: str | None) -> dict:
    return REGIONS.get((code or "").lower(), REGIONS[DEFAULT_REGION])


def _read_image(path: str) -> tuple[bytes, str]:
    mime_type, _ = mimetypes.guess_type(path)
    with open(path, "rb") as f:
        return f.read(), mime_type or "image/jpeg"


ANALYZE_PROMPT = """Look at this clothing image and return ONLY a JSON object
(no markdown fences, no extra text) with these fields:

{
  "category": "",
  "subcategory": "",
  "color": [],
  "pattern": "",
  "material_appearance": "",
  "fit": "",
  "length": "",
  "sleeve": "",
  "neckline": "",
  "closure": "",
  "hardware": "",
  "distinctive_features": [],
  "visible_brand_or_text": null,
  "search_phrase": "",
  "alternate_phrases": [],
  "other_garments": []
}

Describe ONE garment: %s
"visible_brand_or_text": look closely for a brand on neck labels, tags,
logos and prints. Labels are often partly hidden: if the letters you can see
fit only one clothing brand, give its full name ("...ITAGONIA" is Patagonia).
Use null if you see no lettering; never guess a brand from style alone.
List any other clothes, shoes or bags worn or shown in "other_garments" as
short names like "blue wide-leg jeans" (at most 4; [] if there are none).
"category" and "subcategory" must name the kind of garment itself, such as
"tops" and "camisole".

"search_phrase" should be a short, natural shopping-style query a person
would type into Google Shopping to find this item (e.g. "black cropped
knit cardigan silver zipper oversized sleeves"). Describe the garment
itself; do not add a brand or a country unless one is visibly printed on
the item (then put it in "visible_brand_or_text" instead).

"alternate_phrases": exactly 2 more shopping queries of 4 to 8 words for the
same garment, in case the first uses the wrong words. Each must name the
garment differently from "search_phrase" and from each other, the way another
shop might (henley, hoodie, cardigan, babydoll, corset, shacket, slip...),
and keep its color or pattern and its most unusual detail. Look again at what
you may have misread: how far the buttons or zip really go down (all the way,
or a short placket on a pullover), and whether a collar could be a hood lying
flat. If either is uncertain, make one query describe the other reading."""


def price_to_float(price) -> float | None:
    """Parse a price like '$25.99' or 25.99 into a float for sorting.
    Returns None if it can't be parsed."""
    if price is None:
        return None
    if isinstance(price, (int, float)):
        return float(price)
    match = re.search(r"[\d,]+\.?\d*", str(price))
    if not match:
        return None
    try:
        return float(match.group().replace(",", ""))
    except ValueError:
        return None


def _parse_json(text: str) -> dict:
    text = text.strip()
    # Model occasionally wraps in fences despite JSON mode — strip if present
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.lower().startswith("json"):
            text = text[4:]
    return json.loads(text)


def _generate(model: str, contents: list, temperature: float, low_res: bool = False):
    """One model call, stepping past thinking settings the model rejects."""
    idx = _thinking_idx.get(model, 0)
    timeout = SLOW_MODEL_TIMEOUT_S if model == "gemini-flash-latest" else GEMINI_TIMEOUT_S
    while True:
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            http_options=types.HttpOptions(timeout=timeout * 1000),
            thinking_config=_THINKING_CONFIGS[idx],
            temperature=temperature,
            media_resolution="MEDIA_RESOLUTION_LOW" if low_res else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        try:
            response = _get_client().models.generate_content(
                model=model, contents=contents, config=config
            )
        except genai_errors.ClientError as exc:
            if exc.code == 400 and "thinking" in str(exc).lower() and idx < len(_THINKING_CONFIGS) - 1:
                idx += 1
                continue
            raise
        _thinking_idx[model] = idx
        return _parse_json(response.text or "")


_gemini_pool = ThreadPoolExecutor(max_workers=12)


def gemini_json(
    contents: list, temperature: float = 0.2, models: list = None, low_res: bool = False,
    backup_after: float = None,
):
    """Ask Gemini for JSON and return the first usable answer.

    The next model is brought in as soon as one fails (overloaded, rate
    limited, retired, unreadable reply) or stays silent for `backup_after` seconds. `low_res` reads images
    in less detail, for calls with many of them."""
    backup_after = backup_after or BACKUP_AFTER_S
    _get_client()  # surface a missing key right away
    queue = list(models or VISION_MODELS)
    running, last_exc = {}, None
    while queue or running:
        if queue:
            model = queue.pop(0)
            running[_gemini_pool.submit(_generate, model, contents, temperature, low_res)] = model
        done, _ = wait(running, timeout=backup_after if queue else None, return_when=FIRST_COMPLETED)
        if not done:
            log(f"[gemini] no answer after {backup_after}s, also asking {queue[0]}")
        for fut in done:
            model = running.pop(fut)
            try:
                return fut.result()
            except genai_errors.APIError as exc:
                if exc.code not in (404, 429) and exc.code < 500:
                    raise  # bad key or bad request: another model won't help
                last_exc = exc
            except (httpx.TransportError, ValueError) as exc:
                last_exc = exc
            log(f"[gemini] {model} failed: {last_exc!r:.160}")
    raise last_exc


MAIN_GARMENT = """the one the photo is selling or showing off. If several are
worn, that is usually the one shown whole and in focus, not one that is cut
off at the edge of the photo."""


def _one_garment(answer) -> dict:
    """The model sometimes wraps its answer in a list; use the first garment."""
    if isinstance(answer, list):
        answer = next((a for a in answer if isinstance(a, dict)), None)
    if not isinstance(answer, dict) or not (answer.get("search_phrase") or answer.get("category")):
        raise ValueError("Couldn't find a garment in this photo. Try a clearer one.")
    return answer


def analyze_clothing_image(image_path: str, garment: str = None) -> dict:
    """Analyze a local clothing image and return structured attributes.
    `garment` picks which item to describe when the photo shows several.

    Speed notes: thinking is turned down to the minimum (this is a
    describe-what-you-see task, not a reasoning one) and JSON mode is on so
    the model doesn't spend tokens on prose or fences."""
    data, mime_type = _read_image(image_path)
    garment = " ".join(re.findall(r"[\w'&-]+", garment or ""))[:80]
    focus = f'the "{garment}" in this photo, and no other item.' if garment else MAIN_GARMENT
    contents = [types.Part.from_bytes(data=data, mime_type=mime_type), ANALYZE_PROMPT % focus]
    # Nothing works without this step. A stalled call often succeeds when simply
    # asked again, so the backup gets two chances before the slow last resort.
    models = VISION_MODELS[:2] + VISION_MODELS[1:]
    try:
        return _one_garment(gemini_json(contents, models=models))
    except (genai_errors.APIError, httpx.TransportError) as exc:
        if isinstance(exc, genai_errors.APIError) and exc.code not in (404, 429) and exc.code < 500:
            raise  # a bad key or request: say what's wrong
        raise ModelBusyError(
            "Gemini is overloaded or over its free limit right now. Wait a minute and try "
            "again. If it keeps happening, today's free quota is probably used up."
        ) from exc


def _serpapi(params: dict) -> dict:
    if not SERPAPI_KEY:
        raise RuntimeError("SERPAPI_API_KEY not configured.")
    resp = _http.get(
        "https://serpapi.com/search", params={**params, "api_key": SERPAPI_KEY}, timeout=20
    )
    if not resp.ok:
        try:
            detail = resp.json().get("error", resp.text)
        except ValueError:
            detail = resp.text
        raise RuntimeError(f"SerpAPI error ({resp.status_code}): {detail}")
    return resp.json()


def reverse_image_search(image_url: str, region: str = None) -> list:
    """Google Lens reverse image search on a public image URL."""
    r = get_region(region)
    data = _serpapi({"engine": "google_lens", "url": image_url, "country": r["gl"], "hl": r["hl"]})
    matches = data.get("visual_matches", [])[:8]
    return [
        {
            "title": m.get("title"),
            "source": m.get("source"),
            "link": m.get("link"),
            "price": m.get("price", {}).get("value") if m.get("price") else None,
            "thumbnail": m.get("thumbnail"),
        }
        for m in matches
    ]


def shopping_search(search_phrase: str, max_price: float = None, region: str = None) -> list:
    """Google Shopping search for purchasable items matching a phrase,
    localized to the shopper's region so local and international brands
    sold there show up (not just US retailers)."""
    r = get_region(region)
    params = {
        "engine": "google_shopping",
        "q": search_phrase,
        "gl": r["gl"],
        "hl": r["hl"],
        "google_domain": r["google_domain"],
    }
    if max_price:
        params["max_price"] = int(max_price)
    data = _serpapi(params)
    if not data.get("shopping_results") and (data.get("search_information") or {}).get("total_results"):
        # Google now and then sends an empty page for a search that has matches.
        log("[search] Google Shopping sent an empty page, asking again")
        data = _serpapi({**params, "no_cache": "true"})
    # Pull a wide candidate pool — the ranker decides what's on top.
    items = data.get("shopping_results", [])[:40]
    return [
        {
            "title": i.get("title"),
            "source": i.get("source"),
            "price": i.get("price"),
            "link": i.get("product_link") or i.get("link"),
            "thumbnail": i.get("thumbnail"),
            "rating": i.get("rating"),
            "reviews": i.get("reviews"),
            "second_hand": bool(i.get("second_hand_condition")),
            "origin": "google_shopping",
        }
        for i in items
    ]


# Pages that show clothes but don't sell them.
_NOT_SHOPS = re.compile(
    r"(^|\.)(pinterest|reddit|instagram|facebook|tiktok|youtube|tumblr|twitter|x|lemon8-app|"
    r"wikipedia|shutterstock|alamy|istockphoto|gettyimages|freepik|dreamstime|etsystatic|quora|threads)\.",
    re.I,
)
_PRODUCT_PATH = re.compile(r"/(p|pd|prd|dp|ip|itm|product|products|listing|item)/|\d{5,}", re.I)


def image_search(query: str, max_price: float = None, region: str = None) -> list:
    """Google Images search, kept to shops' product pages. It matches on
    meaning, not wording, so it finds a brand's own page even when the brand
    calls the item something else. It has no prices."""
    r = get_region(region)
    data = _serpapi({
        "engine": "google_images", "q": query,
        "gl": r["gl"], "hl": r["hl"], "google_domain": r["google_domain"],
    })
    results = []
    for i in data.get("images_results", []):
        url = urlsplit(i.get("link") or "")
        if url.scheme not in ("http", "https") or _NOT_SHOPS.search(url.hostname or ""):
            continue
        if not (i.get("is_product") or _PRODUCT_PATH.search(url.path)):
            continue  # a category page or article
        results.append({
            "title": i.get("title"),
            "source": i.get("source"),
            "price": None,
            "link": i.get("link"),
            "thumbnail": i.get("thumbnail"),
            "origin": "google_images",
        })
        if len(results) == 40:
            break
    return results


def amazon_search(search_phrase: str, max_price: float = None, region: str = None) -> list:
    """Search the shopper's local Amazon store for items matching a phrase."""
    r = get_region(region)
    data = _serpapi({"engine": "amazon", "k": search_phrase, "amazon_domain": r["amazon_domain"]})
    items = data.get("organic_results", [])[:20]

    results = []
    for i in items:
        price_info = i.get("price") or {}
        price_value = price_info.get("value") if isinstance(price_info, dict) else None
        if max_price is not None and price_value is not None and price_value > max_price:
            continue
        results.append(
            {
                "title": i.get("title"),
                "source": "Amazon",
                "price": price_info.get("raw") if isinstance(price_info, dict) else price_info,
                "link": i.get("link"),
                "thumbnail": i.get("thumbnail"),
                "rating": i.get("rating"),
                "reviews": i.get("reviews"),
                "sponsored": bool(i.get("sponsored")),
                "origin": "amazon",
            }
        )
        if len(results) == 15:
            break
    return results


_pool = ThreadPoolExecutor(max_workers=24)  # about five searches per lookup


def _dedupe(results: list) -> list:
    """Drop repeats: the same link, or the same title start from the same store at
    the same price (stores often list one product under several links)."""
    seen, out = set(), []
    for r in results:
        title = " ".join((r.get("title") or "").lower().split())[:45]  # size/color suffixes differ
        keys = {("item", title, (r.get("source") or "").lower(), str(r.get("price")))}
        if r.get("link"):
            keys.add(("link", r["link"]))
        if keys & seen:
            continue
        seen |= keys
        out.append(r)
    return out


def _brand_query(attributes: dict) -> tuple[str, str]:
    """(brand on the label, "brand color pattern type"), or two empty strings.
    Brands name their products plainly, so the plain query suits them best."""
    def text(key):
        value = attributes.get(key)
        value = (value[0] if value else "") if isinstance(value, list) else value
        value = value.strip() if isinstance(value, str) else ""
        return "" if value.lower() in ("none", "null", "unknown", "n/a") else value

    brand = " ".join(text("visible_brand_or_text").split()[:4])
    if not brand:
        return "", ""
    pattern = "" if text("pattern").lower() in ("solid", "plain") else text("pattern")
    kind = text("subcategory") or text("category")
    return brand, " ".join(f"{brand} {text('color')} {pattern} {kind}".split())


def _alternate_phrases(attributes: dict, phrase: str) -> list:
    """Up to two other wordings to search. One description that gets the shape
    wrong ("collared" for a hood lying flat) can miss the product everywhere."""
    given = attributes.get("alternate_phrases")
    out = []
    for p in given if isinstance(given, list) else [given]:
        p = " ".join(p.split())[:100] if isinstance(p, str) else ""
        if p and p.lower() not in {q.lower() for q in [phrase, *out]}:
            out.append(p)
    return out[:2]


def _pool_results(by_source: list) -> list:
    """Merge the sources' lists by taking turns, so each one's best results
    come first and none crowds out the others."""
    turns = zip_longest(*by_source)
    return _dedupe([r for turn in turns for r in turn if r is not None])


def search_all(
    attributes: dict, max_price: float = None, region: str = None, image_path: str = None
) -> tuple[list, list]:
    """Run every search and the full ranking. Returns (ranked results, errors)."""
    for results, errors, _ in search_stages(attributes, max_price, region, image_path):
        pass
    return results, errors


def search_stages(
    attributes: dict, max_price: float = None, region: str = None, image_path: str = None
):
    """Run every shopping search at once and yield (ranked results, errors,
    is_final) each time there is something better to show:
    1. whatever has arrived after EARLY_RESULTS_S, if a source is still slow
    2. every source, ranked on text
    3. the same, re-ranked with the visual check (always last, is_final=True)"""
    import ranking  # local import: ranking imports core

    phrase = attributes.get("search_phrase") or attributes.get("category") or "clothing item"
    import catalog

    jobs = {}
    if SERPAPI_KEY:
        jobs["Google Shopping"] = _pool.submit(shopping_search, phrase, max_price, region)
        jobs["Amazon"] = _pool.submit(amazon_search, phrase, max_price, region)
    if catalog.available():
        jobs["Store catalogue"] = _pool.submit(catalog.search, attributes, max_price, region)
    if not jobs:
        yield [], ["No sources configured: set SERPAPI_API_KEY or run `python catalog.py` to crawl stores."], True
        return
    if SERPAPI_KEY:
        brand, brand_query = _brand_query(attributes)
        named = brand.lower() in phrase.lower()  # also true when there is no brand
        jobs["Google Images"] = _pool.submit(
            image_search, phrase if named else f"{brand} {phrase}", max_price, region
        )
        others = _alternate_phrases(attributes, phrase)
        if others:
            log(f"[search] other wordings: {others}")
        if brand:
            log(f"[search] brand on the item, also searching: {brand_query}")
            jobs["Brand search"] = _pool.submit(shopping_search, brand_query, max_price, region)
        elif others:
            jobs["Google Shopping (2nd wording)"] = _pool.submit(
                shopping_search, others[0], max_price, region
            )
        if others:
            last = others[-1]
            jobs["Google Images (other wording)"] = _pool.submit(
                image_search, last if brand.lower() in last.lower() else f"{brand} {last}",
                max_price, region,
            )

    started = time.perf_counter()
    _, slow = wait(jobs.values(), timeout=EARLY_RESULTS_S)
    if slow:
        early = []
        for fut in jobs.values():
            if fut not in slow and not fut.exception():
                early.append(fut.result())
        if any(early):
            log(f"[search] showing early results, {len(slow)} source(s) still running")
            yield ranking.rank(_pool_results(early), attributes, budget=max_price, region=region), [], False

    results, errors = [], []
    for name, fut in jobs.items():
        try:
            results.append(fut.result(timeout=max(0, SEARCH_TIMEOUT_S - (time.perf_counter() - started))))
        except FutureTimeout:
            log(f"[search] {name} timed out")
            errors.append(f"{name} took too long and was skipped")
        except Exception as exc:
            errors.append(redact(f"{name}: {exc}"))
    log(f"[search] all sources done at {time.perf_counter() - started:.1f}s")

    for ranked, final in ranking.rank_stages(
        _pool_results(results), attributes, budget=max_price, image_path=image_path, region=region
    ):
        if final and ranking.VISUAL_RERANK and image_path and ranked:
            seen = sum(r["photo_seen"] for r in ranked)
            if seen < len(ranked) / 2:
                errors = errors + [
                    f"Only {seen} of these {len(ranked)} could be compared with your photo (Gemini "
                    "was busy or over its free limit), so the rest are ranked by description only. "
                    "Try again later for better matches"
                ]
        yield ranked, errors, final
