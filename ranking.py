"""
Relevance ranking for shopping results.

Search engines return listings in *their* order (ads, popularity, whatever
they're optimizing). This module re-orders them by how well each listing
matches the garment in the uploaded photo.

Pipeline
--------
1. Text match   — how many of the garment's attributes (type, color,
                  material, features...) appear in the listing title,
                  weighted by how much each attribute matters.
2. Garment type — a "cardigan" search returning a "sweater" is close; one
                  returning "earrings" is wrong. Wrong types get pushed down hard.
3. Penalties    — obvious wrong-kind results: kids' sizes, costumes, sewing
                  patterns, pet clothes, over-budget items.
4. Quality      — star rating weighted by review count; sponsored slots
                  get a small nudge down.
5. Visual check — in two rounds, because titles often say too little to find
                  the right product by text. First Gemini skims small
                  thumbnails of up to 180 candidates and picks out the
                  lookalikes; then it compares the best 12 with the photo in
                  detail. This is the strongest signal, so it carries the
                  most weight.
6. Diversity    — the same store can't take over the top of the list.

Every result gets a 0–100 `score`, a `match_label`, and human-readable
`reasons` so the UI can show *why* something ranks where it does.
"""

import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import core

VISUAL_RERANK = os.environ.get("VISUAL_RERANK", "1") != "0"
VISUAL_TOP_K = int(os.environ.get("VISUAL_TOP_K", "12"))
VISUAL_SCREEN = int(os.environ.get("VISUAL_SCREEN", "90"))  # per kind of source; 0 skips the quick first round
# Skips slow Flash; a stalled call often works when asked again, so the backup
# model gets a second chance.
VISUAL_MODELS = core.VISION_MODELS[:2] + core.VISION_MODELS[1:2]
TEXT_PICKS = 3  # best text matches that always get the detailed look
MAX_RESULTS = 100
VISUAL_BATCH = 12  # one detailed call per lookup: the free tier allows 15 a minute
MAX_THUMB_BYTES = 400_000

# How much each attribute counts toward the text-match score.
ATTR_WEIGHTS = {
    "subcategory": 3.0,
    "category": 1.0,
    "color": 2.0,
    "material_appearance": 1.5,
    "pattern": 1.0,
    "distinctive_features": 1.0,  # per feature, up to 3
    "fit": 0.75,
    "sleeve": 0.75,
    "neckline": 0.75,
    "length": 0.5,
    "closure": 0.5,
    "hardware": 0.5,
}

# A crawled store in another market costs more to ship from and return to.
FOREIGN_STORE = 0.75
EU = {"de", "fr", "it", "es", "nl", "dk", "se"}  # no customs between these
MIN_RESULTS = 20  # weak store matches are only dropped while this many remain

# Final blend when a visual score is available.
W_VISUAL, W_TEXT, W_QUALITY = 0.55, 0.30, 0.15

STOPWORDS = {
    "a", "an", "and", "the", "of", "with", "in", "on", "for", "to", "or",
    "none", "n", "na", "no", "null", "unknown", "regular", "standard",
    "normal", "item", "style", "visible", "appearance", "look", "like",
    "women", "woman", "womens", "ladies", "lady", "clothing", "clothe", "apparel",
    "garment", "at", "by", "from", "all", "over",
}

SYNONYMS = {
    "tee": "tshirt", "jumper": "sweater", "pullover": "sweater",
    "trouser": "pant", "slack": "pant", "trainer": "sneaker",
    "hoody": "hoodie", "grey": "gray", "zipper": "zip", "zippered": "zip",
    "purse": "handbag", "denim": "jean", "knitted": "knit", "knitwear": "knit",
    "crewneck": "crew", "vneck": "v", "turtleneck": "turtle", "colour": "color",
    "oversize": "oversized", "crop": "cropped",
}

# Garment types that are close enough to count as a partial match.
TYPE_GROUPS = [
    {"sweater", "cardigan", "knit", "hoodie", "sweatshirt", "fleece"},
    {"jacket", "coat", "blazer", "parka", "bomber", "puffer", "trench", "gilet", "vest", "windbreaker"},
    {"dress", "gown", "sundress", "jumpsuit", "romper"},
    {"pant", "jean", "chino", "legging", "jogger", "short", "trouser"},
    {"top", "blouse", "shirt", "tshirt", "tank", "cami", "camisole", "bodysuit", "polo", "tunic"},
    {"skirt", "skort"},
    {"shoe", "sneaker", "boot", "heel", "sandal", "loafer", "flat", "mule", "pump", "clog"},
    {"bag", "handbag", "tote", "clutch", "backpack", "crossbody"},
]
ALL_TYPES = set().union(*TYPE_GROUPS)

# A listing that says the opposite of the garment ("short sleeve" for a
# long-sleeve shirt) is a worse match than one that says nothing.
OPPOSITES = {
    "long": {"short"}, "short": {"long"},
    "mini": {"maxi", "midi"}, "midi": {"mini", "maxi"}, "maxi": {"mini", "midi"},
    "cropped": {"longline"}, "longline": {"cropped"},
    "oversized": {"slim", "skinny", "fitted"}, "relaxed": {"slim", "skinny"},
    "skinny": {"wide", "baggy", "flare", "oversized"}, "slim": {"wide", "baggy", "oversized"},
    "wide": {"skinny", "slim"}, "baggy": {"skinny", "slim"},
    "sleeveless": {"long", "short"},
}
COLORS = {
    "black", "white", "ivory", "cream", "beige", "tan", "camel", "brown", "chocolate",
    "gray", "charcoal", "silver", "gold", "navy", "blue", "teal", "green", "olive",
    "khaki", "sage", "mint", "yellow", "mustard", "orange", "rust", "red", "burgundy",
    "wine", "maroon", "pink", "blush", "fuchsia", "purple", "lilac", "lavender", "plum",
    "coral", "stone", "ecru", "indigo", "apricot", "peach", "champagne", "nude",
    "taupe", "mocha", "espresso", "cobalt", "turquoise", "emerald", "lime", "scarlet",
    "magenta", "rose", "copper", "bronze", "denim", "sand", "oatmeal", "chartreuse",
}
NEUTRAL_NEAR = [  # colors close enough not to count as a clash
    {"white", "ivory", "cream", "ecru"}, {"beige", "tan", "camel", "stone", "khaki", "sand", "oatmeal", "taupe", "nude", "champagne"},
    {"brown", "chocolate", "mocha", "espresso", "copper", "bronze"}, {"gray", "charcoal", "silver"}, {"navy", "blue", "indigo", "cobalt", "denim", "turquoise", "teal"},
    {"red", "burgundy", "wine", "maroon"}, {"pink", "blush", "fuchsia", "rose", "magenta"},
    {"purple", "lilac", "lavender", "plum"}, {"green", "olive", "sage", "khaki", "mint"},
    {"yellow", "mustard", "gold"}, {"orange", "rust", "coral", "apricot", "peach"},
]


def _color_family(c: str) -> set:
    fam = {c}
    for group in NEUTRAL_NEAR:
        if c in group:
            fam |= group
    return fam


KIDS_TERMS = {"kid", "girl", "boy", "toddler", "baby", "infant", "child", "children", "youth", "junior"}
JUNK_TERMS = {"costume", "doll", "dog", "pet", "cat", "sewing", "halloween", "cosplay", "barbie"}


# ---------------------------------------------------------------- text utils

def _stem(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        tok = tok[:-3] + "y"
    elif len(tok) > 4 and tok.endswith("sses"):
        tok = tok[:-2]
    elif len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        tok = tok[:-1]
    return SYNONYMS.get(tok, tok)


def tokenize(text) -> set:
    if not text:
        return set()
    if isinstance(text, (list, tuple)):
        text = " ".join(str(t) for t in text if t)
    text = str(text).lower()
    text = re.sub(r"\bt[\s-]?shirts?\b", "tshirt", text)
    text = re.sub(r"\bv[\s-]neck\b", "vneck", text)
    words = [w for w in re.findall(r"[a-z0-9]+", text) if len(w) > 1 or w == "v"]
    return {_stem(w) for w in words if w not in STOPWORDS} - STOPWORDS


def _attr_phrases(attributes: dict) -> list[tuple[str, set, float]]:
    """(attribute name, tokens, weight) for every attribute worth matching."""
    out = []
    for key, weight in ATTR_WEIGHTS.items():
        value = attributes.get(key)
        if key == "distinctive_features":
            for feat in (value or [])[:3]:
                toks = tokenize(feat)
                if toks:
                    out.append((key, toks, weight))
            continue
        if key == "color" and isinstance(value, list):
            # Each color counts separately; the main (first) color matters most.
            for i, c in enumerate(value[:3]):
                toks = tokenize(c)
                if toks:
                    out.append((key, toks, weight if i == 0 else weight * 0.4))
            continue
        toks = tokenize(value)
        if key == "pattern" and toks & {"solid", "plain"}:
            weight *= 0.3  # titles rarely say "solid"
        if toks:
            out.append((key, toks, weight))
    return out


def _types_in(tokens: set) -> set:
    return tokens & ALL_TYPES


def _type_match(garment_types: set, title_types: set) -> float:
    """1.0 same type, 0.5 related type, 0.0 a different type, 0.6 unknown."""
    if not garment_types:
        return 0.6
    if garment_types & title_types:
        return 1.0
    if not title_types:
        return 0.6  # title doesn't name a type — can't tell
    for group in TYPE_GROUPS:
        if garment_types & group and title_types & group:
            return 0.5
    return 0.0


# ---------------------------------------------------------------- scoring

def _quality(item: dict) -> float:
    rating = item.get("rating")
    reviews = item.get("reviews") or 0
    try:
        rating = float(rating) if rating is not None else None
        reviews = int(str(reviews).replace(",", "")) if reviews else 0
    except ValueError:
        rating, reviews = None, 0
    if rating is None:
        q = 0.45  # neutral: plenty of good small shops have no ratings
    else:
        confidence = min(1.0, math.log10(reviews + 1) / 3)  # ~1000 reviews = full confidence
        q = 0.45 + (rating / 5 - 0.45) * confidence
    if not item.get("thumbnail"):
        q *= 0.8
    if item.get("sponsored"):
        q *= 0.9
    return q


def _text_score(item, phrases, total_weight, garment_types, brand_toks, wants_kids, budget,
                shape_toks=frozenset(), garment_colors=frozenset()):
    title_toks = tokenize(item.get("title"))
    source_toks = tokenize(item.get("source"))
    # Crawled catalogue items also carry a description, tags and product
    # type. Attributes found only there count half — they're real
    # information about the product, but less prominent than the title.
    extra_toks = tokenize(
        " ".join(str(item.get(k) or "") for k in ("product_type", "tags", "description"))
    ) - title_toks
    reasons, matched, described = [], [], []

    raw = 0.0
    for key, toks, weight in phrases:
        hit = toks & title_toks
        extra_hit = (toks & extra_toks) - hit
        if hit or extra_hit:
            raw += weight * (len(hit) + 0.5 * len(extra_hit)) / len(toks)
            matched.extend(sorted(hit))
            described.extend(sorted(extra_hit))
    text = raw / total_weight if total_weight else 0.0

    title_types = _types_in(title_toks) or _types_in(tokenize(item.get("product_type")))
    type_m = _type_match(garment_types, title_types)
    penalty = 1.0
    if type_m == 0.0:
        penalty *= 0.25
        reasons.append("different kind of item")
    elif type_m == 0.5:
        penalty *= 0.75

    if brand_toks and brand_toks <= (title_toks | source_toks):
        text = min(1.0, text + 0.35)
        reasons.append("same brand")

    clash = {o for t in shape_toks for o in OPPOSITES.get(t, ())} & title_toks
    clash -= shape_toks
    if clash:
        penalty *= 0.7
        reasons.append("says " + ", ".join(sorted(clash)))

    if garment_colors:
        title_colors = title_toks & COLORS
        allowed = set().union(*(_color_family(c) for c in garment_colors))
        if title_colors and not title_colors & allowed:
            penalty *= 0.6
            reasons.append("different color (" + ", ".join(sorted(title_colors)) + ")")

    if not wants_kids and title_toks & KIDS_TERMS:
        penalty *= 0.4
        reasons.append("kids' sizing")
    if title_toks & JUNK_TERMS:
        penalty *= 0.3
        reasons.append("costume / pattern / pet item")
    if item.get("second_hand"):
        penalty *= 0.95
        reasons.append("pre-owned")

    price = item.get("budget_price")
    if price is None:
        price = core.price_to_float(item.get("price"))
    if budget and price is not None and price > budget and item.get("budget_comparable", True):
        penalty *= 0.5
        reasons.append("over budget")
    elif budget and price is None:
        reasons.append("price not listed")

    seen, uniq = set(), []
    for m in matched:
        if m not in seen:
            seen.add(m)
            uniq.append(m)
    if uniq:
        reasons.insert(0, "matches " + ", ".join(uniq[:5]))
    desc_only = [d for d in dict.fromkeys(described) if d not in seen]
    if desc_only:
        reasons.append("description mentions " + ", ".join(desc_only[:3]))
    if item.get("on_sale"):
        reasons.append("on sale")
    return text, type_m, penalty, reasons


# ---------------------------------------------------------------- visual

VISUAL_PROMPT = """The FIRST image shows a garment a shopper photographed: "%s".
Judge only that garment, not other clothes in the photo. The following images
are candidate product listings, each between tags with its number. For each
candidate, rate how visually similar it is to the shopper's garment on a 0-10
scale, judging garment type, silhouette, color, pattern, material and
distinctive details (9-10 = could be the same product, 7 = very close
alternative, 4 = same kind of item but clearly different, 0 = unrelated).
Ignore background, model and photo quality.

For candidates you score 9 or 10, also compare the construction piece by
piece: number and position of buckles, straps, buttons, toggles, zips and
pockets; collar or neckline; seams, trims and hem; print and logo placement.
Put up to 3 visible differences in "diff", including details the shopper's
garment has and the candidate lacks. Use "diff": [] only if there are none and
both photos show enough of the garment to be sure.

Return ONLY a JSON array with every candidate, like:
[{"i": 1, "score": 9, "diff": ["no ankle strap"], "reason": "same slouchy shape, no ankle strap"},
 {"i": 2, "score": 5, "reason": "similar color, shorter"}]
Keep each reason under 8 words."""

SCREEN_PROMPT = """The FIRST image shows a shopper's item: "%s". The other images
are shop listings; each image sits between tags with its number.
Pick the listings that look most like that item: same kind of garment, color,
pattern, cut and details. Ignore the model, the background and other clothes
worn with it.
Return ONLY a JSON array of up to 10 listings, best first, like
[{"i": 12, "score": 9}], with scores from 0 to 10 (10 = the same product)."""


def _fetch_thumb(url: str):
    if not url or not url.startswith("http"):
        return None
    try:
        resp = core._http.get(url, timeout=4)
        if not resp.ok or len(resp.content) > MAX_THUMB_BYTES:
            return None
        mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
        if not mime.startswith("image/"):
            return None
        return resp.content, mime
    except Exception:
        return None


_thumb_pool = ThreadPoolExecutor(max_workers=48)


_batch_pool = ThreadPoolExecutor(max_workers=8)


def _in_batches(items: list, size: int, score) -> dict:
    """Run `score` on batches in parallel and merge {index: value} results.
    A failed batch just leaves its items out."""
    batches = [(i, _batch_pool.submit(score, items[i:i + size])) for i in range(0, len(items), size)]
    out = {}
    for offset, fut in batches:
        try:
            out.update({offset + idx: v for idx, v in fut.result().items()})
        except Exception as exc:
            core.log(f"[ranking] a visual batch was skipped: {exc!r:.160}")
    return out


def _compare(prompt: str, label: str, image_path: str, items: list, small: bool, **gemini) -> dict:
    """Show Gemini the photo and the items' thumbnails; {index: its entry}."""
    def url(item):
        link = item.get("thumbnail")
        return re.sub(r"\bwidth=400$", "width=256", link) if small and link else link

    thumbs = list(_thumb_pool.map(lambda it: _fetch_thumb(url(it)), items))
    usable = [(idx, t) for idx, t in enumerate(thumbs) if t]
    if not usable:
        return {}

    from google.genai import types

    data, mime = core._read_image(image_path)
    contents = [prompt, types.Part.from_bytes(data=data, mime_type=mime)]
    for n, (_, (tdata, tmime)) in enumerate(usable, start=1):
        # Marked on both sides: with only a number before each image, the model
        # credited more than half its picks to the listing next door.
        contents += [
            f"<{label} number={n}>", types.Part.from_bytes(data=tdata, mime_type=tmime), f"</{label} {n}>"
        ]

    parsed = core.gemini_json(contents, temperature=0.0, **gemini)
    if isinstance(parsed, dict):  # tolerate {"results": [...]}
        parsed = next((v for v in parsed.values() if isinstance(v, list)), [])
    out = {}
    for entry in parsed or []:
        try:
            n = int(entry["i"])
            entry["score"] = max(0.0, min(10.0, float(entry["score"]))) / 10
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= n <= len(usable):
            out[usable[n - 1][0]] = entry
    return out


def visual_scores(image_path: str, items: list, garment: str = "") -> dict:
    """{index: {"score": 0-1, "reason", "same"}} for the items compared in detail.
    "same" means the model looked for differences and found none."""
    def score(batch):
        found = _compare(
            VISUAL_PROMPT % garment, "candidate", image_path, batch, small=False,
            models=VISUAL_MODELS, backup_after=7,
        )
        return {
            i: {
                "score": e["score"],
                "reason": str(e.get("reason") or "").strip(),
                "same": e.get("diff") == [],
            }
            for i, e in found.items()
        }

    return _in_batches(items, VISUAL_BATCH, score)


def screen(image_path: str, items: list, garment: str = "") -> int:
    """Quick first round: set "_screen" to a 0-1 score on the lookalikes, and
    to 0.0 on items seen but not picked. Returns how many items were seen.

    Crawled stores and web searches are skimmed separately, each in the order
    its search returned them, so neither can crowd out the other."""
    ordered = sorted(items, key=lambda r: r["_order"])
    groups = [
        [r for r in ordered if (r.get("origin") == "catalog") == crawled][:VISUAL_SCREEN]
        for crawled in (False, True)
    ]

    def score(batch):
        found = _compare(
            SCREEN_PROMPT % garment, "listing", image_path, batch, small=True,
            models=VISUAL_MODELS, low_res=True, backup_after=8,
        )
        return {i: found[i]["score"] if i in found else 0.0 for i in range(len(batch))} if found else {}

    seen = 0
    for group, fut in [(g, _batch_pool.submit(score, g)) for g in groups if g]:
        try:
            for i, value in fut.result().items():
                group[i]["_screen"] = value
                seen += 1
        except Exception as exc:
            core.log(f"[ranking] a skim was skipped: {exc!r:.160}")
    return seen


# ---------------------------------------------------------------- main entry

def _label(score: float, same: bool, seen: bool = True) -> str:
    """`seen` is whether the listing was compared with the photo. Matching
    words alone never earn a "Strong match"."""
    if same:
        return "Likely exact match"
    if score >= 70 and seen:
        return "Strong match"
    if score >= 45:
        return "Similar"
    return "Loose match"


def _diversify(items: list, key: str = "_final") -> list:
    """Greedy re-order: each repeat appearance of a store costs 12%, so
    one retailer can't fill the whole top of the list."""
    remaining = sorted(items, key=lambda r: r[key], reverse=True)
    counts, out = {}, []
    while remaining:
        best = max(
            remaining,
            key=lambda r: r[key] * (0.88 ** counts.get((r.get("source") or "").lower(), 0)),
        )
        remaining.remove(best)
        src = (best.get("source") or "").lower()
        best["_eff"] = best[key] * (0.88 ** counts.get(src, 0))
        counts[src] = counts.get(src, 0) + 1
        out.append(best)
    return out


def rank(
    results: list, attributes: dict, budget: float = None, image_path: str = None, region: str = None
) -> list:
    """The finished ranking, visual check included."""
    for ranked, _ in rank_stages(results, attributes, budget, image_path, region):
        pass
    return ranked


def rank_stages(
    results: list, attributes: dict, budget: float = None, image_path: str = None, region: str = None
):
    """Yield (ranked list, is_final): first the instant text ranking, then the
    ranking with the visual check. Just one, final, when no check will run."""
    results = [{**r, "_order": i} for i, r in enumerate(results)]  # scoring adds scratch fields
    if not results:
        yield [], True
        return

    phrases = _attr_phrases(attributes)
    total_weight = sum(w for _, _, w in phrases)
    garment_types = _types_in(
        tokenize(attributes.get("subcategory")) | tokenize(attributes.get("category"))
    )
    brand = attributes.get("visible_brand_or_text")
    brand_toks = tokenize(brand) if isinstance(brand, str) else set()
    wants_kids = bool(tokenize(attributes.get("search_phrase")) & KIDS_TERMS)
    shape_toks = frozenset(
        tokenize(attributes.get("fit")) | tokenize(attributes.get("length"))
        | tokenize(attributes.get("sleeve")) | tokenize(attributes.get("subcategory"))
    ) & set(OPPOSITES)
    garment_colors = frozenset(tokenize(attributes.get("color")) & COLORS)

    # 1-4: cheap scoring for every candidate
    for r in results:
        text, type_m, penalty, reasons = _text_score(
            r, phrases, total_weight, garment_types, brand_toks, wants_kids, budget,
            shape_toks, garment_colors,
        )
        r["_text"], r["_penalty"], r["_quality"] = text, penalty, _quality(r)
        if region and r.get("store_region") == region:
            r["_quality"] = min(1.0, r["_quality"] + 0.1)  # local brand: easier shipping/returns
            reasons.append("local brand")
        elif region and r.get("store_region") and not {region, r["store_region"]} <= EU:
            r["_penalty"] *= FOREIGN_STORE
            reasons.insert(0, f"store in {core.get_region(r['store_region'])['name']}")
        r["_reasons"] = reasons

    # Normalize text against the best in this pool: titles are short, so even
    # perfect matches only hit a fraction of all attributes.
    top_text = max(r["_text"] for r in results) or 1.0
    for r in results:
        r["_text_n"] = r["_text"] / top_text
        r["_pre"] = (0.75 * r["_text_n"] + 0.25 * r["_quality"]) * r["_penalty"]

    # 5: visual check, a quick round then a detailed one
    results.sort(key=lambda r: r["_pre"], reverse=True)
    visual = {}
    if VISUAL_RERANK and image_path:
        yield _finish(results, {}), False
        garment = re.sub(r'["%]', "", str(attributes.get("search_phrase") or "garment"))
        started = time.perf_counter()
        try:
            skimmed = screen(image_path, results, garment) if VISUAL_SCREEN else 0
            core.log(f"[ranking] skimmed {skimmed} in {time.perf_counter() - started:.1f}s")
            # Unseen items sit between the lookalikes and the rejected ones.
            text_picks = {id(r) for r in results[:TEXT_PICKS]}
            results.sort(
                key=lambda r: (id(r) in text_picks, r.get("_screen", 0.05), r["_pre"]), reverse=True
            )
            visual = visual_scores(image_path, results[:VISUAL_TOP_K], garment)
            core.log(f"[ranking] visual check took {time.perf_counter() - started:.1f}s")
        except Exception as exc:  # ranking still works on text alone
            core.log(f"[ranking] visual rerank skipped: {exc}")

    yield _finish(results, visual), True


def _weak_store_match(r: dict) -> bool:
    """The catalogue always returns its nearest items, however far off. True
    for the ones that neither look like the photo nor fit the description."""
    if r.get("origin") != "catalog":
        return False
    if r["_visual"] is not None:
        return r["_visual"] < 0.3
    if r.get("_screen"):
        return False
    # Passed over by the skim, or never seen: the words must fit well.
    return r["_text_n"] * r["_penalty"] < (0.75 if "_screen" in r else 0.6)


def _finish(results: list, visual: dict) -> list:
    """Blend in the visual scores (if any), order, and label the results."""
    results = [{**r, "_reasons": list(r["_reasons"])} for r in results]
    for idx, r in enumerate(results):
        v, skim = visual.get(idx), r.get("_screen")
        r["_visual"] = v["score"] if v else None
        r["_same"] = bool(v and v["same"] and v["score"] >= 0.9)
        # A skim is less certain than a comparison, so it can't score as high.
        look = v["score"] if v else min(skim, 0.7) if skim else None
        if look is not None:
            base = W_VISUAL * look + W_TEXT * r["_text_n"] + W_QUALITY * r["_quality"]
            r["_final"] = base * r["_penalty"]
            if v and v["reason"]:
                r["_reasons"].insert(0, v["reason"])
        else:
            # Items not compared rank on text, held back so they can't
            # leapfrog listings that were; more so if a skim passed them over.
            r["_final"] = r["_pre"] * (0.6 if skim == 0 else 0.7 if visual else 1.0)

        # Items the visual check flagged as clearly different sink below
        # everything unchecked.
        if v and v["score"] < 0.3:
            r["_final"] *= 0.4

    strong = [r for r in results if not _weak_store_match(r)]
    if len(strong) >= MIN_RESULTS:
        results = strong
    ordered = _diversify(results)[:MAX_RESULTS]

    out = []
    for r in ordered:
        score = round(100 * min(1.0, r["_eff"] / 0.85))
        rating, reviews = r.get("rating"), r.get("reviews")
        reasons = r["_reasons"]
        if rating and reviews:
            reasons.append(f"{rating}★ ({reviews} reviews)")
        photo_seen = r["_visual"] is not None or "_screen" in r
        clean = {k: v for k, v in r.items() if not k.startswith("_")}
        clean.update(
            score=score,
            match_label=_label(score, r["_same"], photo_seen),
            visual_checked=r["_visual"] is not None,
            photo_seen=photo_seen,
            reasons=reasons[:4],
        )
        out.append(clean)
    return out
