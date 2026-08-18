# Clothing Finder Agent

Upload a clothing photo, get back where it's likely from (if traceable) and
a list of similar items you can actually buy.

## Setup

```bash
pip install -r requirements.txt

export GOOGLE_API_KEY="your-google-ai-studio-key"   # get one free at aistudio.google.com/apikey
export SERPAPI_API_KEY="your-serpapi-key"           # serpapi.com — free tier available
```

Uses Gemini (`gemini-flash-latest`) via Google AI Studio for both the image
analysis and the agent's reasoning — no Anthropic key needed. The
`-latest` alias always points at Google's current Flash model, so it
won't break when a dated version gets retired.

## Run

```bash
python clothing_agent.py path/to/photo.jpg
python clothing_agent.py path/to/photo.jpg 80          # with a $80 budget
python clothing_agent.py path/to/photo.jpg 80 https://example.com/photo.jpg  # with a public URL for reverse image search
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
