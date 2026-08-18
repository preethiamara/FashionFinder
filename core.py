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
import base64
import mimetypes
import requests

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import HumanMessage

SERPAPI_KEY = os.environ.get("SERPAPI_API_KEY")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")

_vision_model = None


def _get_vision_model():
    global _vision_model
    if _vision_model is None:
        if not GOOGLE_API_KEY:
            raise RuntimeError(
                "Set the GOOGLE_API_KEY environment variable"
            )
        _vision_model = ChatGoogleGenerativeAI(
            model="gemini-flash-latest", google_api_key=GOOGLE_API_KEY
        )
    return _vision_model


def encode_image(path: str) -> tuple[str, str]:
    mime_type, _ = mimetypes.guess_type(path)
    if mime_type is None:
        mime_type = "image/jpeg"
    with open(path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("utf-8")
    return data, mime_type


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
  "search_phrase": ""
}

"search_phrase" should be a short, natural shopping-style query a person
would type into Google Shopping to find this item (e.g. "black cropped
knit cardigan silver zipper oversized sleeves")."""


def _extract_text(content) -> str:
    """LangChain chat models sometimes return .content as a plain string
    and sometimes as a list of content blocks (Gemini does this often).
    Normalize either shape into a single string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(block.get("text", ""))
        return "".join(parts)
    return str(content)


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


def analyze_clothing_image(image_path: str) -> dict:
    """Analyze a local clothing image and return structured attributes."""
    data, mime_type = encode_image(image_path)
    message = HumanMessage(
        content=[
            {"type": "text", "text": ANALYZE_PROMPT},
            {
                "type": "image_url",
                "image_url": f"data:{mime_type};base64,{data}",
            },
        ]
    )
    response = _get_vision_model().invoke([message])
    text = _extract_text(response.content).strip()
    # Model occasionally wraps in fences despite instructions — strip if present
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.lower().startswith("json"):
            text = text[4:]
    return json.loads(text)


def reverse_image_search(image_url: str) -> list:
    """Google Lens reverse image search on a public image URL."""
    if not SERPAPI_KEY:
        raise RuntimeError("SERPAPI_API_KEY not configured.")
    params = {"engine": "google_lens", "url": image_url, "api_key": SERPAPI_KEY}
    resp = requests.get("https://serpapi.com/search", params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    matches = data.get("visual_matches", [])[:8]
    return [
        {
            "title": m.get("title"),
            "source": m.get("source"),
            "link": m.get("link"),
            "price": m.get("price", {}).get("value") if m.get("price") else None,
        }
        for m in matches
    ]


def shopping_search(search_phrase: str, max_price: float = None) -> list:
    """Google Shopping search for purchasable items matching a phrase."""
    if not SERPAPI_KEY:
        raise RuntimeError("SERPAPI_API_KEY not configured.")
    params = {"engine": "google_shopping", "q": search_phrase, "api_key": SERPAPI_KEY}
    if max_price:
        params["max_price"] = int(max_price)
    resp = requests.get("https://serpapi.com/search", params=params, timeout=30)
    if not resp.ok:
        try:
            detail = resp.json().get("error", resp.text)
        except ValueError:
            detail = resp.text
        raise RuntimeError(f"SerpAPI error ({resp.status_code}): {detail}")
    data = resp.json()
    items = data.get("shopping_results", [])[:10]
    return [
        {
            "title": i.get("title"),
            "source": i.get("source"),
            "price": i.get("price"),
            "link": i.get("product_link") or i.get("link"),
            "thumbnail": i.get("thumbnail"),
        }
        for i in items
    ]


def amazon_search(search_phrase: str, max_price: float = None) -> list:
    """Search Amazon directly for purchasable items matching a phrase.
    Google Shopping and Amazon's are two seperate sources and are both searched"""
    if not SERPAPI_KEY:
        raise RuntimeError("SERPAPI_API_KEY not configured.")
    params = {
        "engine": "amazon",
        "k": search_phrase,
        "amazon_domain": "amazon.com",
        "api_key": SERPAPI_KEY,
    }
    resp = requests.get("https://serpapi.com/search", params=params, timeout=30)
    if not resp.ok:
        try:
            detail = resp.json().get("error", resp.text)
        except ValueError:
            detail = resp.text
        raise RuntimeError(f"SerpAPI error ({resp.status_code}): {detail}")
    data = resp.json()
    items = data.get("organic_results", [])[:10]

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
            }
        )
        if len(results) == 8:
            break
    return results
