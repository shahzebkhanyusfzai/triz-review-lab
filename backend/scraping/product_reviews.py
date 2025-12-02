# backend/scraping/product_reviews.py

import json
import os
import re
import time
from typing import Dict, Generator, List

import requests
from lxml import html
from requests.cookies import RequestsCookieJar

# Paths for cookies (from Selenium) and debug HTML
BASE_DIR = os.path.dirname(__file__)
COOKIES_FILE = os.path.join(BASE_DIR, "cookies.json")
DEBUG_HTML_DIR = os.path.join(BASE_DIR, "debug_html")

# Load .env from project root so we can get proxy creds, etc.
PROJECT_ROOT = os.path.dirname(os.path.dirname(BASE_DIR))
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")


def _load_dotenv(path: str = ENV_PATH) -> None:
    """Very small .env loader (KEY=VALUE per line)."""
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                # Don't override existing env vars
                if key and key not in os.environ:
                    os.environ[key] = value
    except Exception as e:
        print(f"[WARN] Failed to load .env file at {path}: {e}")


_load_dotenv()

# Optional DataImpulse proxy (leave env vars unset if you do not want proxy)
PROXY_USERNAME = os.getenv("DATAIMPULSE_USER")
PROXY_PASSWORD = os.getenv("DATAIMPULSE_PASS")
PROXY_HOST = os.getenv("DATAIMPULSE_HOST", "gw.dataimpulse.com")
PROXY_PORT = os.getenv("DATAIMPULSE_PORT", "823")

if PROXY_USERNAME and PROXY_PASSWORD:
    PROXY_URL = f"http://{PROXY_USERNAME}:{PROXY_PASSWORD}@{PROXY_HOST}:{PROXY_PORT}"
    PROXIES = {
        "http": PROXY_URL,
        "https": PROXY_URL,
    }
    print("[INFO] Using DataImpulse proxy")
else:
    PROXIES = None
    print("[INFO] No proxy configured, going direct")

# Headers: based on your devtools example, but WITHOUT hard-coded cookies
HEADERS = {
    "Accept": "*/*",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Origin": "https://www.amazon.com",
    "Referer": "https://www.amazon.com/",
    "sec-ch-ua": '"Google Chrome";v="141", "Not?A_Brand";v="8", "Chromium";v="141"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "same-site",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/141.0.0.0 Safari/537.36"
    ),
}

# Fetch / retry config
MAX_FETCH_ATTEMPTS = 4
RETRY_SLEEP_BASE = 2.0  # seconds

# Track which (label, status) HTML we already saved this run
_SAVED_HTML_KEYS = set()


def _clean_join(text_list: List[str]) -> str:
    """Strip each piece and join non-empty ones with spaces."""
    return " ".join(t.strip() for t in text_list if t and t.strip())


def _extract_asin(url: str) -> str:
    m = re.search(r"/dp/([A-Z0-9]{10})", url)
    if m:
        return m.group(1)
    m = re.search(r"/product-reviews/([A-Z0-9]{10})", url)
    if m:
        return m.group(1)
    return ""


def _ensure_debug_dir():
    try:
        os.makedirs(DEBUG_HTML_DIR, exist_ok=True)
    except Exception:
        pass


def _save_response_html(resp: requests.Response, label: str):
    """
    Save one HTML file per (label, status_code) per run, overwriting
    on each run. That way you get a clean snapshot for each status.
    """
    _ensure_debug_dir()
    key = (label, resp.status_code)
    if key in _SAVED_HTML_KEYS:
        return
    _SAVED_HTML_KEYS.add(key)

    fname = f"{label}_{resp.status_code}.html"
    path = os.path.join(DEBUG_HTML_DIR, fname)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(resp.text)
        print(f"[DEBUG] Saved HTML to {path}")
    except Exception as e:
        print(f"[WARN] Could not save HTML for {resp.url}: {e}")


def _load_cookies() -> RequestsCookieJar:
    """
    Load cookies exported from Selenium (bestsellers.py) and
    convert them into a RequestsCookieJar for the session.
    """
    jar = RequestsCookieJar()
    if not os.path.exists(COOKIES_FILE):
        print(f"[INFO] No cookies file at {COOKIES_FILE}; continuing without cookies.")
        return jar

    try:
        with open(COOKIES_FILE, "r", encoding="utf-8") as f:
            cookies = json.load(f)

        count = 0
        for c in cookies:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            domain = c.get("domain") or ".amazon.com"
            path = c.get("path") or "/"
            jar.set(name, value, domain=domain, path=path)
            count += 1

        print(f"[INFO] Loaded {count} cookies from {COOKIES_FILE}")
    except Exception as e:
        print(f"[WARN] Failed to load cookies from {COOKIES_FILE}: {e}")
    return jar


def _create_session() -> requests.Session:
    """
    Create a Session with:
    - realistic headers
    - cookies imported from Selenium
    - optional DataImpulse proxy
    """
    session = requests.Session()
    session.headers.update(HEADERS)

    # Attach cookies from Selenium
    session.cookies = _load_cookies()

    # Optional proxy
    if PROXIES:
        session.proxies.update(PROXIES)

    return session


def _fetch_tree(session: requests.Session, url: str, label: str) -> html.HtmlElement:
    """
    GET with manual retries plus sleep for non-200 statuses.
    Save one HTML snapshot per (label, status_code).
    """
    last_exc = None
    for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
        try:
            resp = session.get(url, timeout=20)
        except Exception as e:
            last_exc = e
            print(f"[WARN] Request error on {url} (attempt {attempt}): {e}")
            if attempt < MAX_FETCH_ATTEMPTS:
                sleep_for = RETRY_SLEEP_BASE * attempt
                print(f"[WARN] Sleeping {sleep_for}s before retry...")
                time.sleep(sleep_for)
                continue
            break

        print(resp.status_code, url)
        _save_response_html(resp, label)

        if resp.status_code == 200:
            return html.fromstring(resp.content)

        # For 403/404 we usually get bot-block or real 404, retry will not help much
        if resp.status_code in (403, 404):
            try:
                resp.raise_for_status()
            except Exception as e:
                last_exc = e
                print(
                    f"[ERROR] Non-retryable status {resp.status_code} for {url}: {e}"
                )
            break

        # Other non-200 statuses, retry with backoff
        if attempt < MAX_FETCH_ATTEMPTS:
            sleep_for = RETRY_SLEEP_BASE * attempt
            print(
                f"[WARN] Got status {resp.status_code} for {url}, "
                f"retrying in {sleep_for}s (attempt {attempt}/{MAX_FETCH_ATTEMPTS})"
            )
            time.sleep(sleep_for)
            continue

        try:
            resp.raise_for_status()
        except Exception as e:
            last_exc = e
            print(
                f"[ERROR] Failed to fetch {url} after {MAX_FETCH_ATTEMPTS} attempts: {e}"
            )
        break

    if last_exc:
        raise last_exc
    raise RuntimeError(f"Failed to fetch {url} after {MAX_FETCH_ATTEMPTS} attempts")


def scrape_product_page(
    product_url: str,
    category: str,
    max_review_pages: int = 1,
) -> Generator[Dict[str, str], None, None]:
    """
    Scrape a single product's basic info plus its reviews.
    Yields one dict per review.
    """

    session = _create_session()

    # Product page: title, ASIN
    try:
        product_tree = _fetch_tree(session, product_url, label="product")
    except Exception as e:
        print(f"[WARN] Failed to fetch product page {product_url}: {e}")
        return

    title_nodes = product_tree.xpath('//span[@id="productTitle"]/text()')
    product_title = _clean_join(title_nodes) or "N/A"

    asin = _extract_asin(product_url)
    if not asin:
        asin_nodes = product_tree.xpath('//input[@id="ASIN"]/@value')
        asin = asin_nodes[0] if asin_nodes else ""

    # Product description table (Brand, Material, etc.)
    desc_rows = product_tree.xpath('//table[@role="list"]//tr')
    details_pairs: List[str] = []

    for row in desc_rows:
        # Amazon uses two <td> per row: left = label, right = value
        tds = row.xpath(".//td")
        key = ""
        value = ""

        if len(tds) >= 2:
            key = _clean_join(tds[0].xpath(".//text()"))
            value = _clean_join(tds[1].xpath(".//text()"))
        else:
            # Fallback for any variant that still has <th>
            key = _clean_join(row.xpath(".//th//text()"))
            value = _clean_join(row.xpath(".//td//text()"))

        if key and value:
            details_pairs.append(f"{key}: {value}")

    product_description = "\n".join(details_pairs) if details_pairs else "N/A"


    # Feature bullets ("About this item")
    bullet_nodes = product_tree.xpath(
        '//div[@id="feature-bullets"]//span[@class="a-list-item"]//text()'
    )
    bullet_texts: List[str] = []
    for t in bullet_nodes:
        if t and t.strip():
            bullet_texts.append(t.strip())
    product_bullets = "\n".join(bullet_texts) if bullet_texts else "N/A"

    # If no ASIN at all, we still continue but reviews might fail.
    if asin:
        review_base = f"https://www.amazon.com/product-reviews/{asin}"
    else:
        review_base = product_url  # fallback

    # Reviews pages
    for page in range(1, max_review_pages + 1):
        review_url = f"{review_base}/?pageNumber={page}"
        try:
            review_tree = _fetch_tree(
                session, review_url, label=f"reviews_p{page}"
            )
        except Exception as e:
            print(f"[WARN] Failed to fetch reviews page {review_url}: {e}")
            break

        nodes = review_tree.xpath('//li[@data-hook="review"]')

        # Sometimes reviews are embedded on the main product page
        if not nodes and page == 1:
            nodes = product_tree.xpath('//li[@data-hook="review"]')

        print(f"[DEBUG] Found {len(nodes)} reviews on {review_url}")

        if not nodes:
            break

        for node in nodes:
            # reviewer name
            reviewer = (
                node.xpath('.//span[@class="a-profile-name"]/text()') or ["N/A"]
            )[0].strip()

            # rating like "5.0 out of 5 stars" becomes "5.0"
            rating_text = (
                node.xpath('.//span[@class="a-icon-alt"]/text()') or ["N/A"]
            )[0].strip()
            rating_value = (
                rating_text.split(" ")[0] if rating_text != "N/A" else "N/A"
            )

            # heading or title of review
            heading_nodes = node.xpath(
                './/span[@class="a-letter-space"]/following-sibling::span/text()'
            )
            if not heading_nodes:
                # fallback selector
                heading_nodes = node.xpath(
                    './/a[@data-hook="review-title"]/span/text()'
                )
            review_title = _clean_join(heading_nodes) or "N/A"

            # date plus country string
            review_date = (
                node.xpath('.//span[@data-hook="review-date"]/text()') or ["N/A"]
            )[0].strip()

            # model or variant text
            variant = (
                node.xpath('.//span[@data-hook="format-strip-linkless"]/text()')
                or ["N/A"]
            )[0].strip()

            # body text
            body_nodes = node.xpath(
                './/div[@data-hook="review-collapsed"]//text()'
            )
            review_body = _clean_join(body_nodes) or "N/A"

            yield {
                "category": category,
                "product_url": product_url,
                "asin": asin,
                "product_title": product_title,
                "product_description": product_description,
                "product_bullets": product_bullets,
                "reviewer_name": reviewer,
                "review_rating": rating_value,
                "review_title": review_title,
                "review_date": review_date,
                "review_variant": variant,
                "review_body": review_body,
            }

        # Simple heuristic, if we got fewer than 10 reviews it is probably the last page.
        if len(nodes) < 10:
            break

        time.sleep(1.5)
