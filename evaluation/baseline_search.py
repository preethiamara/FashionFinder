"""The first version of the catalogue search, kept only as a baseline: SQLite's
bm25 text ranking on its own, without the attribute scoring in catalog.py."""

import ranking
from catalog import _fts_or, _words


def search(conn, attributes: dict, limit: int = 40, per_store: int = 8) -> list:
    """URLs of the matching products, best first."""

    type_words = _words(attributes.get("subcategory")) + _words(attributes.get("category"))
    garment = [w for w in type_words if ranking._stem(w) in ranking.ALL_TYPES]
    detail_words = []
    for key in ("color", "material_appearance", "pattern", "fit", "sleeve", "neckline",
                "closure", "hardware", "distinctive_features", "search_phrase"):
        detail_words += _words(attributes.get(key))

    queries = []
    if garment:
        queries.append(_fts_or(garment))
        related = set()
        for g in garment:
            for group in ranking.TYPE_GROUPS:
                if ranking._stem(g) in group:
                    related |= group
        if related:
            queries.append(_fts_or(sorted(related)))
    queries.append(None)  # last resort: no type constraint

    details = _fts_or(detail_words)
    rows = []
    for type_q in queries:
        if type_q and details:
            q = f"({type_q}) AND ({type_q} OR {details})"
        else:
            q = type_q or details
        if not q:
            continue
        rows = conn.execute(
            """SELECT p.url, p.domain
               FROM products p JOIN stores s ON s.domain = p.domain
               WHERE products MATCH ?
               ORDER BY bm25(products, 6.0, 4.0, 2.0, 2.0, 1.0, 1.0)
               LIMIT ?""",
            (q, limit * 8),
        ).fetchall()
        if len(rows) >= 10:
            break

    urls, per_store_count = [], {}
    for r in rows:
        if per_store_count.get(r["domain"], 0) >= per_store:
            continue
        per_store_count[r["domain"]] = per_store_count.get(r["domain"], 0) + 1
        urls.append(r["url"])
        if len(urls) >= limit:
            break
    return urls
