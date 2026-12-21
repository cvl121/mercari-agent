"""
Web scraper for agent to use when searching Mercari.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlencode, urljoin, urlparse

# Playwright: drives headless Chromium, because Mercari renders its listings with
# JavaScript and a plain HTTP request returns a page without items.
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import Page, Playwright, sync_playwright, Browser

# Constants
BASE_URL = "https://jp.mercari.com/search"
DEFAULT_TIMEOUT_MS = 10000
MAX_ITEMS_PER_SEARCH = 10
ITEM_CONDITIONS = {
    "新品、未使用": 1,
    "未使用に近い": 2,
    "目立った傷や汚れなし": 3,
    "やや傷や汚れあり": 4,
    "傷や汚れあり": 5,
    "全体的に状態が悪い": 6,
}
# Sort label -> (sort, order) URL param values, as used by the site's sort dropdown
SORT_OPTIONS = {
    "おすすめ順": ("score", "desc"),
    "新しい順": ("created_time", "desc"),
    "価格の安い順": ("price", "asc"),
    "価格の高い順": ("price", "desc"),
    "いいね！順": ("num_likes", "desc"),
}
SHIPPING_PAYERS = {
    "送料込み": 2,  # Seller pays, shipping included
    "着払い": 1,  # Buyer pays on delivery
}
# Search result markup. data-testid attributes are stable; class names are generated.
CELL_SELECTOR = 'li[data-testid="item-cell"]'
LINK_SELECTOR = 'a[data-testid="thumbnail-link"]'
NAME_SELECTOR = '[data-testid="thumbnail-item-name"]'
PRICE_SELECTOR = '[data-testid="item-tile-price"]'
# Per-field wait inside a cell. Short, so one malformed cell fails fast.
CELL_FIELD_TIMEOUT_MS = 1000
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
LOCALE = "ja-JP"
EMPTY_SELECTOR = '[data-testid="item-grid-empty-state"]'

# Item detail pages. Individual listings (/item/m...) and Mercari Shops listings
# (/shops/product/...) use different test ids for name, price and seller, so
# those selectors match either. The rest are shared.
ITEM_URL = "https://jp.mercari.com/item/{id}"
SHOPS_URL = "https://jp.mercari.com/shops/product/{id}"
DETAIL_NAME_SELECTOR = '[data-testid="name"], [data-testid="display-name"]'
DETAIL_PRICE_SELECTOR = '[data-testid="price"], [data-testid="product-price"]'
DETAIL_SELLER_SELECTOR = '[data-testid="seller-link"], [data-testid="shops-information"]'
DESCRIPTION_SELECTOR = '[data-testid="description"]'
CONDITION_SELECTOR = '[data-testid="商品の状態"]'
SHIPPING_PAYER_SELECTOR = '[data-testid="配送料の負担"]'
# Buy button. Auctions use a bid button, and Mercari Shops listings have no test id
# for it, so match those by text.
CHECKOUT_SELECTOR = (
    '[data-testid="checkout-button"], [data-testid="bid-button"], '
    'button:has-text("購入手続きへ")'
)
# Extra wait for the lower sections of a detail page after the name appears.
DETAIL_SECTION_TIMEOUT_MS = 5000
# Descriptions can run to thousands of characters; cap what goes back to the LLM.
MAX_DESCRIPTION_CHARS = 500


class ScraperError(Exception):
    """Raised when a page cannot be loaded or read. The message is shown to the model."""

@dataclass
class ItemDetail:
    """Fields that appear only on a listing's own page."""
    description: str
    condition: str | None = None
    shipping_payer: str | None = None
    seller_name: str | None = None
    seller_rating: float | None = None  # Out of 5
    seller_review_count: int | None = None
    availability: bool | None = None  # True if item can be bought, None if unknown

@dataclass
class Item:
    """One listing. item_details is set only by get_item()."""
    id: str
    name: str
    price: int
    url: str
    thumbnail: str | None = None
    item_details: ItemDetail | None = None
    is_auction: bool = False # True if price is the current bid

@dataclass
class SearchParams:
    """Search keyword and filters. Filters left as None not sent."""
    keyword: str
    status: str | None = "on_sale"  # Use on_sale or sold_out|trading
    price_min: int | None = None
    price_max: int | None = None
    item_condition: str | None = None  # Key of ITEM_CONDITIONS
    sort: str | None = None  # Key of SORT_OPTIONS
    shipping_payer: str | None = None # SHIPPING_PAYERS key
    exclude_keyword: str | None = None
    limit: int = MAX_ITEMS_PER_SEARCH  # Applied after extraction, not sent to the site

class MercariScraper:
    """Reads Mercari Japan pages in headless Chromium.

    Use it as a context manager, so the browser is always closed.
    """

    def __init__(
        self,
        headless: bool=True,
        timeout_ms: int=DEFAULT_TIMEOUT_MS,
    ):
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
    
    def search(self, params: SearchParams) -> list[Item]:
        """Return the first listings that match, or an empty list if none do."""
        if not self._browser:
            raise ScraperError("Browser not initialized.")
        
        search_url = self._build_search_url(params)
        
        page = self._browser.new_page(user_agent=USER_AGENT, locale=LOCALE)
        page.set_default_timeout(self.timeout_ms)
        try:
            response = page.goto(search_url)
            if response is not None and response.status >= 400:
                raise ScraperError(f"HTTP {response.status} loading search results: {search_url}")
            page.wait_for_selector(f"{CELL_SELECTOR} {LINK_SELECTOR}, {EMPTY_SELECTOR}")
            if page.locator(EMPTY_SELECTOR).count() > 0:
                return []
            items = self._extract_items(page)[:params.limit]
        except PlaywrightTimeoutError as pe:
            raise ScraperError(f"Timed out loading search results: {search_url}") from pe
        except PlaywrightError as pe:
            raise ScraperError(f"Browser loading error for {search_url}: {pe.message}") from pe
        finally:
            page.close()
    
        return items
    
    def get_item(self, item_url_or_id: str) -> Item:
        """Return one listing with its details. Raises ScraperError if it is gone."""
        if not self._browser:
            raise ScraperError("Browser not initialized.")

        item_url = self._build_item_url(item_url_or_id)

        page = self._browser.new_page(user_agent=USER_AGENT, locale=LOCALE)
        page.set_default_timeout(self.timeout_ms)
        try:
            response = page.goto(item_url)
            # Deleted or mistyped ids come back as HTTP 404 with an empty page.
            if response is not None and response.status == 404:
                raise ScraperError(f"Item not found: {item_url}")
            if response is not None and response.status >= 400:
                raise ScraperError(f"HTTP {response.status} loading item: {item_url}")
            page.wait_for_selector(DETAIL_NAME_SELECTOR)
            # The seller block sits lowest of the fields we read and renders
            # after the name. Wait for it so the sections above it are present
            # too, but do not fail the item if it never shows up.
            try:
                page.wait_for_selector(
                    DETAIL_SELLER_SELECTOR, timeout=DETAIL_SECTION_TIMEOUT_MS
                )
            except PlaywrightTimeoutError:
                pass
            item = self._extract_item_detail(page, item_url)
        except PlaywrightTimeoutError as pe:
            raise ScraperError(f"Timed out loading item: {item_url}") from pe
        except PlaywrightError as pe:
            raise ScraperError(f"Browser loading error for {item_url}: {pe.message}") from pe
        finally:
            page.close()

        return item

    def start(self):
        """Launch the browser. Does nothing if it is already running."""
        if self._browser:
            return

        self._playwright = sync_playwright().start()
        
        try:
            self._browser = self._playwright.chromium.launch(headless=self.headless)
        except Exception:
            self.close()
            raise ScraperError("Error launching browser. Run: playwright install chromium")
    
    def close(self):
        """Close the browser and stop Playwright."""
        if self._browser:
            self._browser.close()
            self._browser = None
        if self._playwright:
            self._playwright.stop()
            self._playwright = None
    
    def _is_auction(self, price_text: str) -> bool:
        """Checks whether the text is for an auction or direct sale.

        Args:
            price_text (str): text for the price

        Returns:
            bool: True if it is an auction, false if it is a final price
        """
        return "現在" in price_text
    
    def _build_search_url(self, search_params: SearchParams) -> str:
        p = search_params

        # Translate labels to the values the site expects; reject unknown labels
        condition_id = None
        if p.item_condition is not None:
            if p.item_condition not in ITEM_CONDITIONS:
                raise ScraperError(
                    f"Unknown item_condition {p.item_condition!r}. "
                    f"Valid: {list(ITEM_CONDITIONS)}"
                )
            condition_id = ITEM_CONDITIONS[p.item_condition]

        shipping_payer_id = None
        if p.shipping_payer is not None:
            if p.shipping_payer not in SHIPPING_PAYERS:
                raise ScraperError(
                    f"Unknown shipping_payer {p.shipping_payer}. "
                    f"Valid options: {list(SHIPPING_PAYERS)}"
                )
            else:
                shipping_payer_id = SHIPPING_PAYERS[p.shipping_payer]

        sort = None
        order = None
        if p.sort is not None:
            if p.sort not in SORT_OPTIONS:
                raise ScraperError(
                    f"Unknown sort {p.sort!r}. Valid: {list(SORT_OPTIONS)}"
                )
            sort, order = SORT_OPTIONS[p.sort]

        # Keys are the site's query param names.
        params = {
            "keyword": p.keyword,
            "status": p.status,
            "price_min": p.price_min,
            "price_max": p.price_max,
            "item_condition_id": condition_id,
            "sort": sort,
            "order": order,
            "shipping_payer_id": shipping_payer_id,
            "exclude_keyword": p.exclude_keyword,
        }
        # Drop unset filters so they are not sent as the text "None".
        params = {key: value for key, value in params.items() if value is not None}

        return f"{BASE_URL}?{urlencode(params)}"
    
    def _parse_price(self, text: str) -> int:
        # Price text varies ("¥ 11,000", "現在 ¥ 30,500"), so keep only the digits.
        digits = re.sub(r"\D", "", text)
        if not digits:
            raise ScraperError(f"No price found in text {text!r}")
        return int(digits)

    def _extract_items(self, page: Page) -> list[Item]:
        # The grid lazy-loads: cells without a link are empty placeholders,
        # so select only cells that contain one.
        cells = page.locator(f"{CELL_SELECTOR}:has({LINK_SELECTOR})").all()

        items = []
        for cell in cells:
            # One malformed cell must not fail the whole search; skip it.
            try:
                href = cell.locator(LINK_SELECTOR).get_attribute(
                    "href", timeout=CELL_FIELD_TIMEOUT_MS
                )
                name = cell.locator(NAME_SELECTOR).inner_text(
                    timeout=CELL_FIELD_TIMEOUT_MS
                )
                price_text = cell.locator(PRICE_SELECTOR).inner_text(
                    timeout=CELL_FIELD_TIMEOUT_MS
                )
                thumbnail = cell.locator("img").first.get_attribute(
                    "src", timeout=CELL_FIELD_TIMEOUT_MS
                )
                price = self._parse_price(price_text)
            except (PlaywrightError, ScraperError):
                continue
            if not href:
                continue

            # href is relative: "/item/m123..." or "/shops/product/2Jam...".
            # The last path segment is the item id.
            items.append(Item(
                id=urlparse(href).path.rstrip("/").split("/")[-1],
                name=name.strip(),
                price=price,
                url=urljoin(BASE_URL, href),
                thumbnail=thumbnail,
                is_auction=self._is_auction(price_text)
            ))

        # Cells exist but none parsed: the site's markup probably changed.
        if cells and not items:
            raise ScraperError(
                f"Found {len(cells)} result cells but could not parse any. "
                "Selectors may be out of date."
            )
        return items

    def _build_item_url(self, item_url_or_id: str) -> str:
        value = item_url_or_id.strip()

        if value.startswith(("http://", "https://")):
            # Only load Mercari pages, whatever URL the caller passes.
            if urlparse(value).netloc != urlparse(BASE_URL).netloc:
                raise ScraperError(f"Not a Mercari Japan URL: {value}")
            return value

        if not re.fullmatch(r"[A-Za-z0-9]+", value):
            raise ScraperError(f"Invalid item id: {item_url_or_id!r}")
        # Individual listings have ids like "m12345678901".
        # Anything else is a Mercari Shops product id.
        if re.fullmatch(r"m\d+", value):
            return ITEM_URL.format(id=value)
        return SHOPS_URL.format(id=value)

    def _optional_text(self, page: Page, selector: str) -> str | None:
        # For fields that not every listing has: None instead of a timeout.
        locator = page.locator(selector)
        if locator.count() == 0:
            return None
        return locator.first.inner_text().strip()

    def _parse_seller(
        self, text: str | None
    ) -> tuple[str | None, float | None, int | None]:
        # Seller block text looks like "Kaby_Lake\n\n5/5\n91\n\n本人確認済":
        # name, rating out of 5, review count, then badges.
        if not text:
            return None, None, None

        lines = [line.strip() for line in text.splitlines() if line.strip()]
        name = lines[0] if lines else None
        rating = review_count = None
        for index, line in enumerate(lines):
            match = re.fullmatch(r"(\d+(?:\.\d+)?)/5", line)
            if not match:
                continue
            rating = float(match.group(1))
            if index + 1 < len(lines):
                count_text = lines[index + 1].replace(",", "")
                if count_text.isdigit():
                    review_count = int(count_text)
            break
        return name, rating, review_count

    def _extract_item_detail(self, page: Page, item_url: str) -> Item:
        # Sold listings keep their page, but the buy button is disabled.
        checkout = page.locator(CHECKOUT_SELECTOR)
        availability = None  # Stays None if there is no buy button
        if checkout.count() > 0:
            if checkout.first.is_disabled():
                raise ScraperError(f"Item is sold out: {item_url}")
            availability = True

        name = page.locator(DETAIL_NAME_SELECTOR).first.inner_text().strip()

        description = self._optional_text(page, DESCRIPTION_SELECTOR) or ""
        if len(description) > MAX_DESCRIPTION_CHARS:
            description = description[:MAX_DESCRIPTION_CHARS].rstrip() + "…"

        # Condition text is a label followed by an explanation; keep the label.
        condition = self._optional_text(page, CONDITION_SELECTOR)
        if condition:
            condition = condition.splitlines()[0].strip()

        seller_name, seller_rating, seller_review_count = self._parse_seller(
            self._optional_text(page, DETAIL_SELLER_SELECTOR)
        )
        
        price_text = page.locator(DETAIL_PRICE_SELECTOR).first.inner_text()
        price = self._parse_price(price_text)

        return Item(
            id=urlparse(item_url).path.rstrip("/").split("/")[-1],
            name=name,
            price=price,
            url=item_url,
            is_auction=self._is_auction(price_text),
            item_details=ItemDetail(
                description=description,
                condition=condition,
                shipping_payer=self._optional_text(page, SHIPPING_PAYER_SELECTOR),
                seller_name=seller_name,
                seller_rating=seller_rating,
                seller_review_count=seller_review_count,
                availability=availability,
            ),
        )

    def __enter__(self):
        self.start()
        return self
    
    def __exit__(self, exc_type, exc, tb):
        self.close()
