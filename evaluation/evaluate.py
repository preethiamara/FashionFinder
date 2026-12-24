"""Known-item test: given a photo of a product that is in the store catalogue,
does the app find that exact product, and how high does it rank it?

    python evaluation/evaluate.py               # summarise results.json
    python evaluation/evaluate.py --retrieval   # rerun the searches (needs catalog.db)
    python evaluation/evaluate.py --ranking     # rerun the photo comparison (needs a
                                                # Gemini key; about 3 calls per item)
Add --save to overwrite that part of results.json. Rerun numbers drift as the
stores change their products and when the Gemini models change."""

import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
RESULTS = os.path.join(HERE, "results.json")
RANKING_ITEMS = 18  # the recorded run stopped here to stay inside the free quota


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def place(urls, url):
    return urls.index(url) + 1 if url in urls else None


def links(results):
    return [r["link"] for r in results]


def run_retrieval(items):
    """Position of the right product in each search's list, or null. The
    descriptions in items.json are Gemini's, saved so that no key is needed."""
    import baseline_search
    import catalog

    conn = catalog.connect()
    rows = []
    for item in items:
        a, url = item["attributes"], item["url"]
        rows.append({
            "url": url,
            "set": item["set"],
            "baseline_40": place(baseline_search.search(conn, a), url),
            "baseline_150": place(baseline_search.search(conn, a, 150, 15), url),
            "current_40": place(links(catalog.search(a, None, "us", limit=40, per_store=8)), url),
            "current_150": place(links(catalog.search(a, None, "us")), url),
        })
    return rows


def run_ranking(items):
    """Rank the catalogue results on text alone and with the photo comparison,
    for items whose test photo is not the one in the listing and whose product
    was found by the search."""
    import catalog
    import core
    import ranking

    rows = []
    for item in items:
        if item["set"] != "B" or not item["other_photo"]:
            continue
        pool = catalog.search(item["attributes"], None, "us")
        if item["url"] not in links(pool):
            continue
        photo = core._http.get(item["photo"], params={"width": 1024}, timeout=15)
        photo.raise_for_status()
        kind = photo.headers.get("Content-Type", "").split(";")[0]
        suffix = {"image/png": ".png", "image/webp": ".webp"}.get(kind, ".jpg")
        with tempfile.NamedTemporaryFile(suffix=suffix) as f:
            f.write(photo.content)
            f.flush()
            stages = list(ranking.rank_stages(pool, item["attributes"], None, f.name, "us"))
        final = stages[-1][0]
        if not any(r["visual_checked"] for r in final):
            sys.exit("Gemini didn't compare any photos (busy or over its limit). Try again later.")
        rows.append({
            "url": item["url"],
            "text_only": place(links(stages[0][0]), item["url"]),
            "with_photo": place(links(final), item["url"]),
        })
        print(f"  {item['title'][:45]:<45} {rows[-1]['text_only']} -> {rows[-1]['with_photo']}", flush=True)
        if len(rows) == RANKING_ITEMS:
            break
        time.sleep(12)  # the free tier allows 15 calls a minute
    return rows


def share(n, total):
    return f"{n:>3} of {total} ({100 * n / total:.0f}%)"


def report(results):
    rows = results["retrieval"]
    print("Retrieval: is the right product anywhere in the list?")
    for key, label in (
        ("baseline_40", "bm25 only, 40 results"),
        ("current_40", "current search, 40 results"),
        ("baseline_150", "bm25 only, 150 results"),
        ("current_150", "current search, 150 results"),
    ):
        by_set = ", ".join(
            f"{s} {sum(r[key] is not None for r in rows if r['set'] == s)}/{sum(r['set'] == s for r in rows)}"
            for s in "ABC"
        )
        print(f"  {label:<28} {share(sum(r[key] is not None for r in rows), len(rows))}   [{by_set}]")
    rows = results["ranking"]
    print("\nRanking: where is the right product, once retrieved?")
    for key, label in (("text_only", "text only"), ("with_photo", "with photo comparison")):
        first, top5 = (sum(r[key] is not None and r[key] <= n for r in rows) for n in (1, 5))
        print(f"  {label:<28} first {share(first, len(rows))}   top five {share(top5, len(rows))}")


def main(argv):
    results = load("results.json") if os.path.exists(RESULTS) else {}
    if "--retrieval" in argv:
        results["retrieval"] = run_retrieval(load("items.json"))
    if "--ranking" in argv:
        results["ranking"] = run_ranking(load("items.json"))
    if "--save" in argv:
        with open(RESULTS, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    report(results)


if __name__ == "__main__":
    main(sys.argv[1:])
