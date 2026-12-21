"""
Available tools for ai agent.
"""

import dataclasses
import json

from scraper import (
    ITEM_CONDITIONS,
    SORT_OPTIONS,
    MercariScraper,
    ScraperError,
    SearchParams,
    SHIPPING_PAYERS,
)


# Tool and parameter descriptions. These are the model's only instructions for
# when and how to call each tool, so they carry search strategy as well as
# parameter meaning.
SEARCH_DESCRIPTION = """
    Search jp.mercari.com for items currently on sale.
    Returns up to 10 listings, each with id, name, price in yen, and url.
    Results do not include condition, description, or seller information;
    call get_item_details for those.
    Listings are written in Japanese so search with Japanese keywords
    even when the user writes in another language.
    Call this again with different keywords or filters when results do
    not match the product the user wants.
    When is_auction is True, price is the current bid and the final price could be higher.
"""

KEYWORD_DESCRIPTION = """
    Search keywords in Japanese. Be specific: product name plus details such as
    brand, type, size or color, for example 'ナイキ スニーカー 27cm' or
    '無印良品 木製 テーブル'.
    For products with many accessories, adding 本体 (main unit) helps exclude them.
"""

PRICE_MIN_DESCRIPTION = """
    Minimum price in yen. Setting a floor filters out accessories and
    unrelated cheap items.
"""

PRICE_MAX_DESCRIPTION = """
    Maximum price in yen, for example the user's budget.
"""

ITEM_CONDITION_DESCRIPTION = """
    Only return items in this condition. From best to worst:
    新品、未使用 (new, unused),
    未使用に近い (like new),
    目立った傷や汚れなし (no noticeable scratches or stains),
    やや傷や汚れあり (some scratches or stains),
    傷や汚れあり (scratches or stains),
    全体的に状態が悪い (poor overall).
    Omit for any condition.
"""

SORT_DESCRIPTION = """
    Result order:
    おすすめ順 (best match, the default),
    新しい順 (newest first),
    価格の安い順 (cheapest first),
    価格の高い順 (most expensive first),
    いいね！順 (most liked).
    Cheapest-first surfaces unrelated low-priced items that only share a
    keyword, so combine it with price_min or exclude_keyword.
"""

EXCLUDE_KEYWORD_DESCRIPTION = """
    Japanese keyword to exclude from results, for example '子供用' to drop
    children's items or 'ジャンク' to drop items sold as broken.
"""

GET_ITEM_DESCRIPTION = """
    Get full details for one Mercari Japan listing: condition,
    description (truncated to 500 characters), shipping payer, and the
    seller's name, rating out of 5, and review count.
    availability is true when the item can be bought, null when unknown.
    Each call loads a page and takes a few seconds, so call it for
    shortlisted candidates, not for every search result.
    Returns an error when the item has sold out or been removed;
    pick another candidate in that case.
"""

ITEM_ID_DESCRIPTION = """
    The id or url of a listing, exactly as returned by search_mercari.
"""

SHIPPING_PAYER_DESCRIPTION = """
    Who pays for shipping:
        送料込み (seller pays, shipping is included in the price)
        着払い (buyer pays on delivery, on top of the price)
    Set this only when the user mentions shipping cost. Omit otherwise.
"""


# Tool definitions sent to the LLM.
TOOLS = [
    {
        "name": "search_mercari",
        "description": SEARCH_DESCRIPTION,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": KEYWORD_DESCRIPTION},
                "price_min": {"type": "integer", "description": PRICE_MIN_DESCRIPTION},
                "price_max": {"type": "integer", "description": PRICE_MAX_DESCRIPTION},
                "item_condition": {
                    "type": "string",
                    "enum": list(ITEM_CONDITIONS),
                    "description": ITEM_CONDITION_DESCRIPTION,
                },
                "sort": {
                    "type": "string",
                    "enum": list(SORT_OPTIONS),
                    "description": SORT_DESCRIPTION,
                },
                "exclude_keyword": {
                    "type": "string",
                    "description": EXCLUDE_KEYWORD_DESCRIPTION,
                },
                "shipping_payer": {
                    "type": "string",
                    "enum": list(SHIPPING_PAYERS),
                    "description": SHIPPING_PAYER_DESCRIPTION,
                },
            },
            "required": ["keyword"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_item_details",
        "description": GET_ITEM_DESCRIPTION,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": ITEM_ID_DESCRIPTION},
            },
            "required": ["item_id"],
            "additionalProperties": False,
        },
    },
]

def _search(scraper, tool_input):
    """Handle search_mercari: return the matching listings as dictionaries."""
    params = SearchParams(**tool_input)
    result = scraper.search(params)
    
    items = []
    for item in result:
        d_item = dataclasses.asdict(item)
        # Drop fields the model cannot use: the image URL, and the details, which
        # are always empty in search results.
        del d_item["thumbnail"]
        del d_item["item_details"]
        items.append(d_item)
    
    return items

def _get_item(scraper, tool_input):
    """Handle get_item_details: return one listing with its details."""
    result = scraper.get_item(tool_input["item_id"])
    d_result = dataclasses.asdict(result)
    del d_result["thumbnail"]

    return d_result
    
    
# Tool name -> handler. Names must match those in TOOLS.
HANDLERS = {
    "search_mercari": _search,
    "get_item_details": _get_item
}

def execute_tool(scraper, name, tool_input) -> tuple[str, bool]:
    """Run one tool call and return result to the model as text.

    Errors are returned instead of raised so the model can read message
    and try something else.

    Parameters:
        scraper: started MercariScraper
        name: tool name chosen by the model
        tool_input: arguments chosen by the model

    Returns:
        The result text, and True if it is an error.
    """
    if name not in HANDLERS:
        return f"Unknown tool {name!r}. Valid: {list(HANDLERS)}", True
    
    try:
        handler_response = HANDLERS[name](scraper, tool_input)
        if not handler_response:
            return "No items found. Try broader keywords or fewer filters.", False
        
        # Keep Japanese text readable; escaped characters would use more tokens.
        result = json.dumps(handler_response, ensure_ascii=False)
    except ScraperError as err:
        return str(err), True
    except Exception as err:
        return f"Internal tool error: {type(err).__name__}: {err}", True
    
    return result, False
