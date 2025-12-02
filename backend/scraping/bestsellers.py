# backend/scraping/bestsellers.py

import json
import os
import time
from typing import List, Callable, Optional, Tuple

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from webdriver_manager.chrome import ChromeDriverManager

from .category_map import CATEGORY_URLS, BASE_BEST_SELLERS_URL

ProgressCB = Optional[Callable[[str, int, int, str], None]]
# signature: (stage, current, total, message)

COOKIES_FILE = os.path.join(os.path.dirname(__file__), "cookies.json")


# def _create_driver() -> webdriver.Chrome:
#     options = Options()
#     # options.add_argument("--headless=new")
#     options.add_argument("--no-sandbox")
#     options.add_argument("--disable-dev-shm-usage")
#     options.add_argument("--disable-gpu")
#     options.add_argument("--window-size=1280,800")
#     driver = webdriver.Chrome(
#         service=Service(ChromeDriverManager().install()),
#         options=options,
#     )
#     return driver


def _create_driver() -> webdriver.Chrome:
    options = Options()
    # options.add_argument("--headless=new")  # headless is more detectable, use only if needed
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1280,800")

    # --- Stealth-ish options ---
    # Removes "Chrome is being controlled by automated test software"
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    # Hide webdriver flag
    options.add_argument("--disable-blink-features=AutomationControlled")

    # Use a more realistic UA (you can rotate these)
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/121.0.0.0 Safari/537.36"
    )

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options,
    )

    # --- Extra JS-level stealth tweaks ---
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {
            "source": r"""
                // 1) navigator.webdriver -> undefined
                Object.defineProperty(navigator, 'webdriver', {
                  get: () => undefined,
                });

                // 2) window.chrome fake object
                window.chrome = {
                  runtime: {},
                  // you can add other expected props if needed
                };

                // 3) navigator.languages
                Object.defineProperty(navigator, 'languages', {
                  get: () => ['en-US', 'en'],
                });

                // 4) navigator.plugins (non-empty)
                Object.defineProperty(navigator, 'plugins', {
                  get: () => [1, 2, 3, 4, 5],
                });
            """
        },
    )

    return driver

def _save_cookies(driver: webdriver.Chrome) -> None:
    """
    Save Amazon cookies from the Selenium session into cookies.json.
    This file will be used later by requests in product_reviews.py.
    Each run overwrites the previous file.
    """
    try:
        cookies = driver.get_cookies()
    except Exception as e:
        print(f"[WARN] Could not get cookies from driver: {e}")
        return

    filtered = []
    for c in cookies:
        dom = c.get("domain", "")
        # Keep only amazon domains to avoid junk.
        if "amazon." not in dom:
            continue
        filtered.append(
            {
                "name": c.get("name"),
                "value": c.get("value"),
                "domain": dom,
                "path": c.get("path", "/"),
            }
        )

    try:
        with open(COOKIES_FILE, "w", encoding="utf-8") as f:
            json.dump(filtered, f)
        print(f"[INFO] Saved {len(filtered)} cookies to {COOKIES_FILE}")
    except Exception as e:
        print(f"[WARN] Could not save cookies: {e}")


def _load_cookies_into_driver(driver: webdriver.Chrome, url: str) -> None:
    """
    Load cookies from cookies.json into the Selenium driver so that we are
    effectively logged in when hitting Amazon.
    """
    if not os.path.exists(COOKIES_FILE):
        print(f"[INFO] No cookies file at {COOKIES_FILE}; continuing without login cookies.")
        return

    try:
        with open(COOKIES_FILE, "r", encoding="utf-8") as f:
            cookies = json.load(f)
    except Exception as e:
        print(f"[WARN] Could not read cookies file {COOKIES_FILE}: {e}")
        return

    try:
        # You must be on the correct domain before adding cookies
        driver.get(url)
        for c in cookies:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue

            cookie = {
                "name": name,
                "value": value,
            }
            dom = c.get("domain")
            if dom and "amazon." in dom:
                cookie["domain"] = dom
            path = c.get("path")
            if path:
                cookie["path"] = path

            try:
                driver.add_cookie(cookie)
            except Exception as e:
                # Some cookies might be incompatible with the current URL; skip them.
                print(f"[WARN] Failed to add cookie {name}: {e}")

        # Reload page so cookies are actually sent
        driver.get(url)
        print(f"[INFO] Loaded cookies from {COOKIES_FILE} into Selenium session.")
    except Exception as e:
        print(f"[WARN] Could not load cookies into driver: {e}")


def _scroll_page(
    driver: webdriver.Chrome,
    pause: float = 8.0,
    min_items: int = 50,
    max_iterations: int = 10,
) -> None:
    """
    Scroll the best-sellers page to trigger lazy-loading of items.

    - Prefer scrolling to the "Previous page" anchor if it exists.
    - Fallback to "Next page".
    - Final fallback to the old <li class="a-last">.
    - Only go to absolute bottom if nothing is found.
    """
    try:
        for _ in range(max_iterations):
            try:
                pager_anchor = None

                # 1) Prefer "Previous page" (page 2+ reliably has this)
                try:
                    pager_anchor = driver.find_element(
                        By.XPATH, '//a[contains(text(),"Previous page")]'
                    )
                except NoSuchElementException:
                    # 2) Fallback: "Next page"
                    try:
                        pager_anchor = driver.find_element(
                            By.XPATH, '//a[contains(text(),"Next page")]'
                        )
                    except NoSuchElementException:
                        # 3) Fallback: old "a-last" container
                        try:
                            pager_anchor = driver.find_element(
                                By.XPATH, '//li[@class="a-last"]'
                            )
                        except NoSuchElementException:
                            pager_anchor = None

                if pager_anchor is not None:
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});",
                        pager_anchor,
                    )
                    # small nudge up so lazy-load fires
                    driver.execute_script("window.scrollBy(0, -150);")
                else:
                    # Nothing to anchor to – just scroll to absolute bottom
                    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            except Exception:
                driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")

            time.sleep(pause)

            items = driver.find_elements(By.XPATH, '//div[@id="gridItemRoot"]')
            count = len(items)
            print(f"[DEBUG] Best-seller items loaded on page: {count}")

            if count >= min_items:
                break
    except Exception as e:
        print(f"[WARN] Failed to perform lazy-load scroll: {e}")


def collect_bestseller_product_links(
    category: str,
    max_listings: int,
    progress_callback: ProgressCB = None,
    start_url: Optional[str] = None,
) -> Tuple[List[str], str]:
    """
    Open the Amazon Best Sellers page (either from a category name or a
    direct subcategory URL) and return up to `max_listings` product URLs,
    along with the detected subcategory label (e.g. "Cell Phone Camera Mounts").
    """
    if start_url:
        current_page_url = start_url
    else:
        if category not in CATEGORY_URLS:
            raise ValueError(f"Unsupported category: {category}")
        current_page_url = BASE_BEST_SELLERS_URL + CATEGORY_URLS[category]

    driver = _create_driver()
    product_urls: List[str] = []
    category_label: Optional[str] = None

    try:
        # Load login cookies once before we start scraping pages
        # _load_cookies_into_driver(driver, current_page_url)

        while current_page_url and len(product_urls) < max_listings:
            driver.get(current_page_url)

            try:
                WebDriverWait(driver, 15).until(
                    EC.presence_of_all_elements_located(
                        (By.XPATH, '//div[@id="gridItemRoot"]')
                    )
                )
            except TimeoutException:
                break

            # Detect "Best Sellers in ..." header once
            if category_label is None:
                try:
                    header_el = driver.find_element(
                        By.XPATH, '//div[@class="_cDEzb_card-title_2sYgw"]/h1'
                    )
                    raw = (header_el.text or "").strip()
                    prefix = "Best Sellers in "
                    if raw.startswith(prefix):
                        category_label = raw[len(prefix):].strip()
                    else:
                        category_label = raw
                    print(f"[INFO] Detected subcategory label: {category_label}")
                except NoSuchElementException:
                    category_label = category if not start_url else "N/A"

            # Scroll so that lazy-loading has a chance to load all items
            _scroll_page(driver)

            items = driver.find_elements(By.XPATH, '//div[@id="gridItemRoot"]')

            for item in items:
                try:
                    link_el = item.find_element(
                        By.XPATH,
                        './/a[contains(@class,"a-link-normal") and contains(@class,"aok-block")]',
                    )
                    href = link_el.get_attribute("href")
                    if not href:
                        continue

                    href_clean = href.split("/ref=")[0]

                    if href_clean not in product_urls:
                        product_urls.append(href_clean)

                        if progress_callback:
                            current = len(product_urls)
                            # Show X/X so GUI doesn't say e.g. 100/500
                            progress_callback(
                                "collect_links",
                                current,
                                current,
                                f"Collected {current} listing URLs...",
                            )

                    if len(product_urls) >= max_listings:
                        break
                except NoSuchElementException:
                    continue

            if len(product_urls) >= max_listings:
                break

            # try to go to next page if exists
            try:
                next_link = driver.find_element(By.XPATH, '//li[@class="a-last"]/a')
                current_page_url = next_link.get_attribute("href")
            except NoSuchElementException:
                current_page_url = None  # no more pages

            time.sleep(6)

    finally:
        driver.quit()

    return product_urls, (category_label or category or "Custom")
