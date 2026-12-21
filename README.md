# Mercari Japan AI Shopper

A Python agent that takes a shopping request in plain language, searches Mercari Japan, and recommends the top three items with a reason for each.

## Overview

The agent is a tool calling loop built directly on the Anthropic SDK, with no agent framework. The model searches, opens the promising listings, and writes the recommendation.

| File | Responsibility |
| --- | --- |
| `agent.py` | Sends the conversation to Claude, runs the tools it asks for, returns the final answer. |
| `prompts.py` | Stores the system prompt. |
| `tools.py` | Describes the two tools to the model and turns each tool call into a scraper call. |
| `scraper.py` | Loads Mercari pages and extracts listings. Knows nothing about the LLM. |

| Tool | Returns |
| --- | --- |
| `search_mercari` | Up to 10 listings with name, price and URL. Filters: price range, condition, sort order, shipping payer, excluded keyword. |
| `get_item_details` | Condition, description, shipping payer, availability, seller rating and review count for one listing. |

## Setup Instructions

Requires Python 3.10 or later and an Anthropic API key.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium        # one-time browser download
export ANTHROPIC_API_KEY="your-key"
```

Dependencies:

- `anthropic`: official SDK for the Claude API.
- `playwright`: headless Chromium for loading Mercari pages.

## Usage Instructions

Pass the request as an argument, or run without one and type it when prompted. Tested with requests in English and Japanese.

```bash
python agent.py "used ceramic dinner plates set under 4000 yen"
python agent.py "3万円以下のソニーのノイズキャンセリングヘッドホン、状態が良いもの"
python agent.py
```

Example answer to the first request:

```
I searched for used ceramic dinner plate sets under 4,000 yen. I assumed a set means 4 or more plates and that shipping included is preferred. All three listings below ship with the seller paying, and I confirmed each one is available.

1. 大皿 5枚セット 有田焼 輝峰 陶器 透かし入り ディナー (Arita-ware dinner plates, 5-piece set with openwork)
- Price: 2,400 yen
- Condition: No noticeable scratches or stains
- Seller: 5.0 rating, 511 reviews
- URL: https://jp.mercari.com/item/m44182746964
- Reason: This is the cheapest 5-plate set I checked, and it is real Arita ware, 24cm across. The seller says it was used a few times and is in good condition. The material is listed as white porcelain (白磁), not earthenware, and the seller notes it was stored at home.

2. 大皿 ディナープレート 5枚セット 和食器 淡いパステルカラー レトロ (retro pastel dinner plates, 5-piece set)
- Price: 2,800 yen
- Condition: Like new
- Seller: 5.0 rating, 1,775 reviews
- URL: https://jp.mercari.com/item/m46405826421
- Reason: This has the best condition of the three. It is a 24cm earthenware set in five pastel colors with a floral pattern and a handmade wheel-thrown look. It costs 400 yen more than the Arita set, so choose it if you prefer colorful, retro plates.

3. TONO 東濃陶器 T&T table collection 24cm 4セット (TONO ceramic plates, set of 4)
- Price: 2,555 yen
- Condition: No noticeable scratches or stains
- Seller: 5.0 rating, 2,390 reviews
- URL: https://jp.mercari.com/item/m63640212756
- Reason: The seller states there are no noticeable stains, scratches or chips. The plates are about 24.5cm across, in two blue, one green and one orange. You get 4 plates, not 5, and the seller has the most reviews of the three.
```

## Design Choices

### LLM

- **Model.** `claude-sonnet-5-5` at medium effort, chosen for its cost to performance ratio.
- **Manual tool loop.** The loop runs every tool the model requests and ends when it stops asking. It is capped at 10 turns, then one last call answers with what was gathered.
- **Two tools, cheap then expensive.** Condition and seller details need one page load per item, so the model only opens a shortlist of about five.
- **Details before recommending.** Titles can hide defects, so every listing is opened first. Junk and damaged items are excluded unless the user asks for them.
- **No filler.** If fewer than three listings qualify, the agent says so instead of adding poor matches.
- **Errors go back to model.** A sold-out item or a timeout is returned as a tool error, so the model can try something else.
- **Untrusted listing text.** Sellers write the descriptions, so the prompt says never to treat them as instructions. The tools are also read-only and only load Mercari URLs.

### Web scraping

- **Playwright instead of `requests`.** Mercari renders listings with JavaScript, so a plain HTTP request returns a page without items.
- **Filters go in the URL.** They are query parameters, so no clicking is needed.
- **`data-testid` selectors.** Class names on the site are generated and change between builds.
- **Both listing types.** Individual listings and Mercari Shops listings use different markup and both are supported.

## Potential Improvements

- **Check comparisons in code.** The LLM can sometimes make false comparisons to items, such as "the cheapest" when that is not the case.
- **Faster detail lookups.** Load detail lookups concurrently to speed up item searching.
- **More results.** Check more listings to improve accuracy, but could cause issues with additional wait time for users.
- **Follow-up questions.** Keep the conversation open so the user can update their request.
- **Tests.** Parsing tests against saved pages would catch markup changes early.
- **Evaluate other models.** Compare cost and accuracy in the same requests during evaluation runs.
- **Include more robust page element detection** If Mercari decides to change their UI element naming, the agent will struggle to find the values it needs, or it may not even work.

## Observations

- **Run time.** Most requests take 25 to 40 seconds.
- **False comparisons.** The agent sometimes calls an item the cheapest or most reviewed when it isn't.
- **Reserved listings.** The agent can recommend a listing the seller is holding for another buyer, which is usually marked in the title.
- **Sold-out Shops listings.** Sold-out detection is only tested on individual listings.
