# Clothing Finder Agent

Upload a clothing photo, get back where it's likely from (if traceable) and
a list of similar items you can actually buy.

## Setup

```bash
pip install -r requirements.txt

cp .env.example .env    # then paste your keys into .env
```

`.env` is ignored by git, so your keys stay on your machine. `GOOGLE_API_KEY`
is required (free at aistudio.google.com/apikey); `SERPAPI_API_KEY` is optional.

Uses Gemini (`gemini-flash-lite-latest`) via Google AI Studio for both the image
analysis and the agent's reasoning

## Run

```bash
python3 clothing_agent.py path/to/photo.jpg
python3 clothing_agent.py path/to/photo.jpg 80          # with a $80 budget
python3 clothing_agent.py path/to/photo.jpg 80 https://example.com/photo.jpg  # with a public URL for reverse image search
```
To run on the web page 
```bash
python3 app.py
```

## How it works

1. **`analyze_clothing_image`** — sends the photo to Claude's vision model
   and gets back structured attributes (category, color, material, fit,
   distinctive features) plus a search-engine-friendly phrase.
2. **`reverse_image_search`** — if you have a *public URL* for the image
   (not just a local file), this runs a Google Lens search via SerpAPI to
   try to find the exact original listing. Skipped if you only pass a
   local file path.
3. **`shopping_search`** — searches Google Shopping using the phrase from
   step 1, optionally filtered by your budget, to surface purchasable
   similar items.

The agent (LangChain `AgentExecutor`) decides which tools to call and in
what order, then synthesizes the results into a plain-language answer.

## Store catalogue (crawler)

Besides SerpAPI, the app searches a local catalogue crawled from Shopify
fashion stores listed in `stores.json` (UK, Australia, Canada, India,
France, Germany, Denmark, US...). Shopify publishes each store's products
at `/products.json`, which gives full descriptions, fabric, tags and
colour options, at no per-search cost.

```bash
python catalog.py            # crawl every store (a few minutes; re-run daily-ish)
python catalog.py kith.com   # crawl one store
python catalog.py --stats    # what's indexed
```

The crawler checks robots.txt, waits at least 1s between requests, honours
Crawl-delay, and stops on rate limits. Products go into `catalog.db`
(SQLite full-text search). To add a store, add any Shopify store's domain
to `stores.json`.

SerpAPI is now optional: with no `SERPAPI_API_KEY`, the app searches the
catalogue only.

With a key, each lookup makes up to 5 SerpAPI searches: Google Shopping, Google
Images (which finds brands' own product pages, but has no prices) and Amazon
with the main description, then Shopping and Images again with other wordings,
since one wrong word ("collared" for a hood) can hide the product. If a brand
is visible on the item, the second Shopping search looks for that brand.

Crawled stores outside the shopper's market rank lower and are labelled
("store in Australia"), and store items that are a poor match are left out.

## Ranking (web app)

Results from every source are pooled and re-ranked by `ranking.py`, not
shown in the search engine's order. Each listing gets a 0–100 score from:

- **Visual match** (55%), in two rounds: Gemini skims small thumbnails of up
  to 180 candidates for lookalikes, then compares the best 12 with the photo
  in detail. "Likely exact match" needs a near-perfect score and no visible
  differences. Turn off with `VISUAL_RERANK=0`; `VISUAL_SCREEN=0` skips the
  first round.
- **Text match** (30%): weighted overlap between the garment's attributes
  (type, color, material, features...) and the listing title.
- **Quality** (15%): star rating weighted by review count.
- **Penalties**: wrong garment type, kids' sizing, costumes/sewing
  patterns, over budget, pre-owned (slight), sponsored (slight).
- **Diversity**: repeated listings from one store are nudged down.

Results appear as soon as the searches finish, ranked on text, and re-sort
once the visual check is done. If a source takes over 3 seconds, the others
are shown first. `/analyze` sends these stages as one JSON object per line.

If the photo shows several garments, the page offers the others as buttons.

A lookup makes about 4 Gemini calls. The free tier allows 15 a minute and 500
a day per model; past that the app uses the backup model, and if both are out,
results are ranked on text only.

Each card shows why it ranked there (e.g. "matches black, cardigan, zip").

## Notes / limitations

- Reverse image search only works well when the photo is already a
  product photo (e.g. saved from a retailer or Pinterest). A photo you
  personally took of a garment usually won't have an exact match —
  expect "similar items" results in that case, not "found it."
- SerpAPI's free tier has a monthly search cap; check current limits at
  https://serpapi.com/pricing before relying on this for heavy use.
- The agent is instructed never to invent a product link — it only
  reports links that actually came back from a tool call.
- No brand allow/deny list is hardcoded. If you want to bias results
  toward or away from certain kinds of brands (e.g. sustainability), the
  cleanest way is to add that as a filter/re-ranking step after
  `shopping_search` returns results, using whatever brand data you trust,
  rather than baking specific brand names into the prompt.
