"""
Clothing Finder Agent (CLI)
----------------------------
Takes a photo of a clothing item and tries to:
  1. Figure out what it actually is (structured attributes)
  2. Trace it back to its original source via reverse image search
  3. If no exact match is found, surface visually/descriptively similar
     items that are actually purchasable

Requires:
  - GOOGLE_API_KEY   (Gemini, via Google AI Studio — vision + reasoning model)
  - SERPAPI_API_KEY  (Google Lens + Google Shopping access)

Install:
  pip install -r requirements.txt

Run:
  python clothing_agent.py path/to/photo.jpg
"""

import sys
import json

from langchain_core.tools import tool
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_google_genai import ChatGoogleGenerativeAI

import core


@tool
def analyze_clothing_image(image_path: str) -> str:
    """Analyze a clothing image and return a JSON string of structured
    attributes: category, color, pattern, material, fit, sleeve, length,
    closure, distinctive_features, visible_brand/text, and a short
    plain-language search phrase suitable for a shopping search engine.
    Call this first, before any search tool."""
    return json.dumps(core.analyze_clothing_image(image_path))


@tool
def reverse_image_search(image_url: str) -> str:
    """Run a Google Lens reverse image search on a publicly reachable
    image URL to try to find the exact original product listing.
    Only works with a URL, not a local file path — if you only have a
    local file, skip this tool and rely on shopping_search with the
    search_phrase from analyze_clothing_image instead."""
    return json.dumps(core.reverse_image_search(image_url))


@tool
def shopping_search(search_phrase: str, max_price: float = None) -> str:
    """Search Google Shopping for items matching a text description.
    Use this to find purchasable similar items, optionally filtered by
    a maximum price in USD."""
    return json.dumps(core.shopping_search(search_phrase, max_price))


SYSTEM_PROMPT = """You are a clothing-finder assistant. Given a photo of a
clothing item, your job is to:

1. Call analyze_clothing_image to understand what the item actually is.
2. If the user gave you a public image URL, try reverse_image_search to
   see if you can trace it to its exact original listing.
3. Always also call shopping_search using the search_phrase from step 1
   (respecting any budget the user gave) to surface purchasable
   alternatives, even if step 2 succeeds.
4. Present results clearly to the user:
   - If you found a likely exact match, say so, but note it's your best
     guess, not a certainty, unless the source is clearly the same
     retailer/brand.
   - Then list 3-5 similar purchasable items with title, price, and link.
   - If nothing is found, say so plainly rather than inventing links.

Never fabricate a product link. Only report links that came back from a
tool call."""

prompt = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT),
        ("human", "{input}"),
        MessagesPlaceholder("agent_scratchpad"),
    ]
)

agent_model = ChatGoogleGenerativeAI(
    model="gemini-flash-latest", google_api_key=core.GOOGLE_API_KEY
)
tools = [analyze_clothing_image, reverse_image_search, shopping_search]
agent = create_tool_calling_agent(agent_model, tools, prompt)
executor = AgentExecutor(agent=agent, tools=tools, verbose=True)


def run(image_path: str, budget: float = None, image_url: str = None):
    user_msg = f"Here is a local image path: {image_path}."
    if image_url:
        user_msg += f" It is also publicly reachable at: {image_url}."
    if budget:
        user_msg += f" My budget is ${budget}."
    user_msg += (
        " Tell me where this is from if you can find it, and otherwise "
        "find similar items I can actually buy."
    )
    result = executor.invoke({"input": user_msg})
    return result["output"]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python clothing_agent.py <image_path> [budget] [public_image_url]")
        sys.exit(1)

    img_path = sys.argv[1]
    budget_arg = float(sys.argv[2]) if len(sys.argv) > 2 else None
    url_arg = sys.argv[3] if len(sys.argv) > 3 else None

    print(run(img_path, budget=budget_arg, image_url=url_arg))
