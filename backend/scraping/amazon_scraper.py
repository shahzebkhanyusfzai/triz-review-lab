# backend/scraping/amazon_scraper.py

import csv
import os
import random
import time
from datetime import datetime
from typing import Callable, Optional, List
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains

from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from .bestsellers import (
    collect_bestseller_product_links,
    _create_driver,
    _load_cookies_into_driver,
    _save_cookies,
)


ProgressCB = Optional[Callable[[str, int, int, str], None]]


BLOCK_SLEEP_SECONDS = 1200  # 5 minutes; set to 1200 for 20 minutes if you like


def _human_scroll(driver, min_steps: int = 3, max_steps: int = 6) -> None:
    """
    Do a few small scrolls down + a tiny scroll up to simulate reading
    and give the page time to fully render.
    """
    try:
        steps = random.randint(min_steps, max_steps)
        for _ in range(steps):
            offset = random.randint(250, 700)
            driver.execute_script("window.scrollBy(0, arguments[0]);", offset)
            # was 0.7–1.6
            time.sleep(random.uniform(4, 7.0))
        # small scroll up so we're not always at absolute bottom
        driver.execute_script("window.scrollBy(0, -200);")
    except Exception as e:
        print(f"[DEBUG] Scroll simulation failed: {e}")


def _is_signin_page(driver) -> bool:
    """
    Return True if the current page looks like Amazon's sign-in page.
    """
    url = driver.current_url or ""
    if "amazon.com/ap/signin" in url:
        return True

    # Extra defensive check on the H1 heading
    try:
        heading = driver.find_element(By.TAG_NAME, "h1").text.lower()
        if "sign in" in heading:
            return True
    except NoSuchElementException:
        pass

    return False


def _extract_asin_from_url(url: str) -> str:
    """Extract the ASIN from a typical Amazon product URL."""
    import re

    m = re.search(r"/dp/([A-Z0-9]{10})", url)
    if m:
        return m.group(1)
    m = re.search(r"/product-reviews/([A-Z0-9]{10})", url)
    if m:
        return m.group(1)
    return ""

def _open_star_dropdown(driver, timeout: int = 10) -> bool:
    """
    Click the 'All stars' rating dropdown so that the popover with options appears.

    Returns True if the menu looks open (star options present), False otherwise.
    """
    try:
        # Button HTML looks like:
        # <span class="a-button-text a-declarative" data-action="a-dropdown-button" ...>
        #   <span class="a-dropdown-prompt">All stars</span>
        # </span>
        dropdown_btn = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable(
                (
                    By.XPATH,
                    '//span[@data-action="a-dropdown-button" and '
                    './/span[contains(@class,"a-dropdown-prompt") '
                    'and contains(normalize-space(),"star")]]',
                )
            )
        )

        try:
            dropdown_btn.click()
        except Exception:
            # Fallback to JS click in case normal click is intercepted
            driver.execute_script("arguments[0].click();", dropdown_btn)

        # Wait until the star filter popover shows up.
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located(
                (
                    By.XPATH,
                    '//li[contains(@class,"star-filter-option")]'
                    '//a[contains(@class,"a-dropdown-link")]',
                )
            )
        )
        return True

    except TimeoutException:
        print("[WARN] Could not find/open the star filter dropdown.")
        return False
    except Exception as e:
        print(f"[WARN] Error opening star dropdown: {e}")
        return False


def _apply_star_filter_click_menu(
    driver,
    star_label: str,
    timeout: int = 10,
) -> bool:
    """
    Strategy 1: open the dropdown and click the desired option with Selenium.

    star_label examples:
      '5 star only', '4 star only', '3 star only',
      '2 star only', '1 star only', 'Positive reviews', 'Critical reviews'
    """
    try:
        # Keep one review so we can detect reload via staleness
        try:
            first_review = driver.find_element(
                By.XPATH,
                '(//li[@data-hook="review"] | //div[@data-hook="review"])[1]',
            )
        except NoSuchElementException:
            first_review = None

        if not _open_star_dropdown(driver, timeout=timeout):
            return False

        # Now pick from the popover you pasted:
        # <li class="... star-filter-option">
        #   <a class="a-dropdown-link">5 star only</a>
        # </li>
        menu_item = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable(
                (
                    By.XPATH,
                    '//li[contains(@class,"star-filter-option")]'
                    f'//a[contains(@class,"a-dropdown-link") '
                    f'and normalize-space()="{star_label}"]',
                )
            )
        )

        try:
            menu_item.click()
        except Exception:
            driver.execute_script("arguments[0].click();", menu_item)

        # If Amazon reloads the whole review list, wait for old one to go stale.
        if first_review is not None:
            try:
                WebDriverWait(driver, timeout).until(EC.staleness_of(first_review))
            except TimeoutException:
                # Some variants use XHR only; no staleness event then.
                pass

        # Ensure reviews are still present after filter
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located(
                (
                    By.XPATH,
                    '//li[@data-hook="review"] | //div[@data-hook="review"]',
                )
            )
        )
        return True

    except TimeoutException:
        print(
            f"[WARN] Could not find star filter option '{star_label}' "
            f"via Selenium click."
        )
        return False
    except Exception as e:
        print(f"[WARN] Error when clicking star option '{star_label}': {e}")
        return False


STAR_VALUE_MAP = {
    "All stars": "all_stars",
    "5 star only": "five_star",
    "4 star only": "four_star",
    "3 star only": "three_star",
    "2 star only": "two_star",
    "1 star only": "one_star",
    "Positive reviews": "positive",
    "Critical reviews": "critical",
}


def _scrape_product_and_reviews(
    driver,
    product_url: str,
    category: str,
    writer: csv.DictWriter,
    max_reviews: int,
    reviews_done: int,
    progress_callback: ProgressCB,
    product_index: int,
    total_products: int,
) -> int:
    """
    Selenium-only flow:

    1) Open product page.
    2) Extract:
       - category
       - product_url
       - asin
       - product_title
       - product_description
       - product_bullets
    3) Build reviews URL from ASIN: https://www.amazon.com/product-reviews/{ASIN}/?pageNumber=N
    4) On the reviews pages:
       - Each review node is li[@data-hook="review"] or div[@data-hook="review"].
       - Extract reviewer_name, rating, review_title, review_date, review_variant, review_body.
       - Paginate using pageNumber++ as long as a "Next page" link exists.
    5) Stream rows to CSV as we go.

    Returns updated `reviews_done` count.
    """

    # If we've already reached the limit, skip
    if reviews_done >= max_reviews:
        return reviews_done

    # ----- Product page -----
    try:
        driver.get(product_url)
    except Exception as e:
        print(f"[WARN] Could not load product URL {product_url}: {e}")
        return reviews_done
    
    if _is_signin_page(driver):
        print(
            "[INFO] Hit Amazon sign-in wall on product page; "
            f"backing off for {BLOCK_SLEEP_SECONDS} seconds."
        )
        time.sleep(BLOCK_SLEEP_SECONDS)
        return reviews_done

    try:
        WebDriverWait(driver, 12).until(
            EC.presence_of_element_located((By.ID, "productTitle"))
        )
    except TimeoutException:
        print(f"[WARN] Timeout waiting for product page to load: {product_url}")

    _human_scroll(driver)


    # product_title
    try:
        product_title = driver.find_element(By.ID, "productTitle").text.strip()
    except NoSuchElementException:
        product_title = "N/A"

    # asin
    asin = _extract_asin_from_url(product_url)
    if not asin:
        try:
            asin_el = driver.find_element(By.XPATH, '//input[@id="ASIN"]')
            asin = (asin_el.get_attribute("value") or "").strip()
        except NoSuchElementException:
            asin = ""

    # product_description (table rows)
    details_pairs: List[str] = []
    try:
        desc_rows = driver.find_elements(By.XPATH, '//table[@role="list"]//tr')
        for row in desc_rows:
            tds = row.find_elements(By.XPATH, ".//td")
            key = ""
            value = ""
            if len(tds) >= 2:
                key = (tds[0].text or "").strip()
                value = (tds[1].text or "").strip()
            else:
                th_texts = row.find_elements(By.XPATH, ".//th")
                td_texts = row.find_elements(By.XPATH, ".//td")
                if th_texts and td_texts:
                    key = (th_texts[0].text or "").strip()
                    value = (td_texts[0].text or "").strip()
            if key and value:
                details_pairs.append(f"{key}: {value}")
    except Exception as e:
        print(f"[WARN] Error while parsing product description for {product_url}: {e}")

    product_description = "\n".join(details_pairs) if details_pairs else "N/A"

    # product_bullets ("About this item")
    bullet_lines: List[str] = []
    try:
        bullet_nodes = driver.find_elements(
            By.XPATH,
            '//div[@id="feature-bullets"]//span[@class="a-list-item"]',
        )
        for el in bullet_nodes:
            txt = (el.text or "").strip()
            if txt:
                bullet_lines.append(txt)
    except Exception as e:
        print(f"[WARN] Error while parsing bullets for {product_url}: {e}")

    product_bullets = "\n".join(bullet_lines) if bullet_lines else "N/A"

    # Without ASIN we can't reliably build reviews URL
    if not asin:
        print(f"[WARN] No ASIN found for {product_url}; skipping reviews.")
        return reviews_done

    # ----- Reviews pages (paginated via pageNumber) -----
    # ----- Reviews pages (clicking "Next page" each time) -----
    # ----- Reviews pages (paginated + star filters) -----
    review_base_url = f"https://www.amazon.com/product-reviews/{asin}/"

    # We’ll iterate rating filters via the dropdown:
    # All stars
    # 5 star only
    # 4 star only
    # 3 star only
    # 2 star only
    # 1 star only
    #
    # From "All stars", Down 1 => 5 star only, Down 2 => 4 star only, Down 3 => 3 star only.
    star_filters = [
        (1, "5 star only"),
        (2, "4 star only"),
        (3, "3 star only"),
        (4, "2 star only"),
        (5, "1 star only"),
    ]

    for down_presses, star_label in star_filters:
        if reviews_done >= max_reviews:
            break

        # Always restart from the first reviews page for each rating bucket
        try:
            driver.get(review_base_url)
        except Exception as e:
            print(f"[WARN] Could not load review page {review_base_url}: {e}")
            break

        if _is_signin_page(driver):
            print(
                "[INFO] Redirected to sign-in during reviews; "
                "stopping for this product."
            )
            break

        # Make sure the base reviews page has loaded
        try:
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located(
                    (
                        By.XPATH,
                        '//li[@data-hook="review"] | //div[@data-hook="review"]',
                    )
                )
            )
        except TimeoutException:
            print(
                f"[INFO] No review nodes found on initial reviews page "
                f"for ASIN {asin}; stopping for this product."
            )
            break

        # ---------- CHOOSE ONE STRATEGY HERE ----------

        # 1) Recommended: direct Selenium click on the popover menu:
        filter_ok = _apply_star_filter_click_menu(driver, star_label)

        # 2) OR: JS based on data-value (uncomment to try):
        # filter_ok = _apply_star_filter_js(driver, star_label)

        # 3) OR: keyboard navigation (Down + Enter) from 'All stars':
        # filter_ok = _apply_star_filter_keyboard(driver, down_presses)

        # ----------------------------------------------

        if not filter_ok:
            # If the dropdown itself is missing/broken, fall back to unfiltered once.
            if down_presses == 1:
                print(
                    "[WARN] Could not apply '5 star only' filter; "
                    "scraping unfiltered reviews for this product."
                )
            else:
                print(
                    f"[WARN] Could not apply star filter '{star_label}'; "
                    "skipping remaining rating filters for this product."
                )
                break

        print(
            f"[DEBUG] Scraping reviews for ASIN {asin} with filter '{star_label}' "
            f"(down presses = {down_presses})"
        )

        # (keep your existing pagination + scraping loop below this)

        if not filter_ok:
            # If the dropdown itself is missing/broken, fall back to unfiltered once.
            if down_presses == 1:
                print(
                    "[WARN] Could not apply '5 star only' filter; "
                    "scraping unfiltered reviews for this product."
                )
            else:
                print(
                    f"[WARN] Could not apply star filter '{star_label}'; "
                    "skipping remaining rating filters for this product."
                )
                break

        print(
            f"[DEBUG] Scraping reviews for ASIN {asin} with filter '{star_label}' "
            f"(down presses = {down_presses})"
        )

        # Standard pagination loop – same logic as before, just scoped per rating
        while reviews_done < max_reviews:
            if _is_signin_page(driver):
                print(
                    "[INFO] Redirected to sign-in during review pagination; "
                    "stopping for this product."
                )
                break

            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located(
                        (
                            By.XPATH,
                            '//li[@data-hook="review"] | //div[@data-hook="review"]',
                        )
                    )
                )
            except TimeoutException:
                print(
                    f"[INFO] No review nodes found on {driver.current_url}; "
                    f"stopping for current rating filter."
                )
                break

            # Try li[@data-hook="review"] first, then fallback to div[@data-hook="review"]
            review_items = driver.find_elements(
                By.XPATH, '//li[@data-hook="review"]'
            )
            if not review_items:
                review_items = driver.find_elements(
                    By.XPATH, '//div[@data-hook="review"]'
                )

            if not review_items:
                print(f"[INFO] No reviews found on current page for ASIN {asin}.")
                break

            _human_scroll(driver)

            print(
                f"[DEBUG] On reviews page, found {len(review_items)} "
                f"reviews at {driver.current_url}"
            )

            # -------- scrape each review on this page (UNCHANGED) --------
            for item in review_items:
                if reviews_done >= max_reviews:
                    break

                # reviewer_name
                try:
                    reviewer_name = item.find_element(
                        By.XPATH, './/span[@class="a-profile-name"]'
                    ).text.strip()
                except NoSuchElementException:
                    reviewer_name = "N/A"

                # rating text (e.g. "5.0 out of 5 stars")
                rating_value = "N/A"  # default so we never hit "unbound local"
                try:
                    rating_el = item.find_element(
                        By.XPATH,
                        './/i[@data-hook="review-star-rating"]//span[@class="a-icon-alt"]',
                    )
                    rating_text = rating_el.text.strip()
                    if rating_text:
                        rating_value = rating_text.split(" ")[0]
                except NoSuchElementException:
                    rating_xpaths = [
                        './/*[@data-hook="review-star-rating"]//span[contains(@class,"a-icon-alt")]',
                        './/span[@data-hook="review-star-rating"]//span',
                        './/span[@class="a-icon-alt"]',
                        './/i[contains(@class,"a-icon-star")]//span[contains(@class,"a-icon-alt")]',
                    ]
                    for rx in rating_xpaths:
                        try:
                            txt = item.find_element(By.XPATH, rx).text.strip()
                            if txt:
                                rating_value = txt.split(" ")[0]
                                break
                        except NoSuchElementException:
                            continue

                review_title = "N/A"
                title_xpaths = [
                    ".//a[@data-hook='review-title']//span",
                    ".//span[@data-hook='review-title']",
                    ".//h5//a[@data-hook='review-title']//span",
                ]
                for tx in title_xpaths:
                    try:
                        txt = item.find_element(By.XPATH, tx).text.strip()
                        if txt:
                            review_title = txt
                            break
                    except NoSuchElementException:
                        continue

                # review_date
                try:
                    review_date = item.find_element(
                        By.XPATH, './/span[@data-hook="review-date"]'
                    ).text.strip()
                except NoSuchElementException:
                    review_date = "N/A"

                # review_variant
                try:
                    review_variant = item.find_element(
                        By.XPATH, './/a[@data-hook="format-strip"]'
                    ).text.strip()
                except NoSuchElementException:
                    try:
                        review_variant = item.find_element(
                            By.XPATH, './/*[@data-hook="format-strip-linkless"]'
                        ).text.strip()
                    except NoSuchElementException:
                        review_variant = "N/A"

                # review_body
                review_body = "N/A"
                try:
                    body_spans = item.find_elements(
                        By.XPATH, './/span[@data-hook="review-body"]//span'
                    )
                    parts: List[str] = []
                    for b in body_spans:
                        t = (b.text or "").strip()
                        if t:
                            parts.append(t)
                    if parts:
                        review_body = " ".join(parts)
                    else:
                        body_el = item.find_element(
                            By.XPATH, './/span[@data-hook="review-body"]'
                        )
                        txt = (body_el.text or "").strip()
                        if txt:
                            review_body = txt
                except NoSuchElementException:
                    pass

                row = {
                    "category": category,
                    "product_url": product_url,
                    "asin": asin,
                    "product_title": product_title,
                    "product_description": product_description,
                    "product_bullets": product_bullets,
                    "reviewer_name": reviewer_name,
                    "rating": rating_value,         # existing column
                    "review_rating": rating_value,  # backward compatible
                    "review_title": review_title,
                    "review_date": review_date,
                    "review_variant": review_variant,
                    "review_body": review_body,
                }
                writer.writerow(row)
                reviews_done += 1

                if progress_callback:
                    progress_callback(
                        "scrape_reviews",
                        reviews_done,
                        max_reviews,
                        (
                            f"Scraped {reviews_done} / {max_reviews} reviews so far "
                            f"(product {product_index}/{total_products})..."
                        ),
                    )

            # Hit global cap?
            if reviews_done >= max_reviews:
                break

            # -------- click "Next page" if it exists --------
            try:
                pagination = driver.find_element(
                    By.XPATH, '//ul[@class="a-pagination"]'
                )
                next_link = pagination.find_element(
                    By.XPATH, './/a[contains(text(),"Next page")]'
                )
            except NoSuchElementException:
                print(
                    "[DEBUG] No 'Next page' link found; "
                    "reached last reviews page for this star filter."
                )
                break

            # Remember one element so we can wait for staleness (page actually changed)
            first_review_el = review_items[0]

            try:
                next_link.click()
            except Exception as e:
                print(f"[DEBUG] Failed to click 'Next page' link: {e}")
                break

            # Wait for old reviews to go stale = new page loaded
            try:
                WebDriverWait(driver, 10).until(EC.staleness_of(first_review_el))
            except TimeoutException:
                print(
                    "[DEBUG] Next page did not load (staleness timeout); "
                    "stopping pagination for this star filter."
                )
                break

            # Optional extra wait for new review nodes to appear
            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located(
                        (
                            By.XPATH,
                            '//li[@data-hook="review"] | //div[@data-hook="review"]',
                        )
                    )
                )
            except TimeoutException:
                print(
                    "[DEBUG] After clicking 'Next page', no reviews appeared; "
                    "stopping pagination for this star filter."
                )
                break

            # Random sleep between pages so we look less like a bot
            sleep_for = random.uniform(6, 9)
            print(
                f"[DEBUG] Sleeping {sleep_for:.1f}s before processing next reviews page..."
            )
            time.sleep(sleep_for)

    return reviews_done


def run_category_scrape(
    category: str,
    max_listings: int,  # interpreted as max_reviews
    exports_dir: str,
    progress_callback: ProgressCB = None,
    start_url: Optional[str] = None,
) -> str:
    """
    High-level Selenium-only pipeline.

    NOTE: max_listings from the old version is now interpreted as
    a global **max_reviews** cap. As soon as we scrape that many
    individual reviews (across all listings), we stop.

    Steps:
    1) Collect best-seller product links (up to max_reviews, just as a safe upper bound).
       Also detect the "Best Sellers in ..." subcategory label.
    2) Reuse a single Selenium driver:
         - Load Amazon cookies if cookies.json exists.
         - For each product URL:
             * scrape product info
             * scrape ALL review pages via pageNumber until no "Next page"
             * stream rows to CSV
    3) CSV is written incrementally under `exports_dir`.

    Returns the path to the CSV file.
    """
    

    max_reviews = max_listings

    print(f"[DEBUG] run_category_scrape max_listings={max_listings}")

    os.makedirs(exports_dir, exist_ok=True)

    # 1) Collect best-seller product URLs + subcategory label
    product_urls, category_label = collect_bestseller_product_links(
        category=category,
        max_listings=max_reviews,  # upper bound; we stop by reviews anyway
        progress_callback=progress_callback,
        start_url=start_url,
    )

    total_products = len(product_urls)
    if not category_label:
        category_label = category

    if progress_callback:
        progress_callback(
            "collect_links",
            0,
            max_reviews,
            f"Collected {total_products} product URLs. Starting product + review scrape...",
        )

    # 2) Prepare output CSV
    safe_category = category_label.replace(" ", "_").lower()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = os.path.join(
        exports_dir, f"reviews_{safe_category}_{timestamp}.csv"
    )

    fieldnames = [
        "category",
        "product_url",
        "asin",
        "product_title",
        "product_description",
        "product_bullets",
        "reviewer_name",
        "rating",
        "review_rating",
        "review_title",
        "review_date",
        "review_variant",
        "review_body",
    ]

    # No products at all -> just write header and bail
    if not product_urls:
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
        return output_path

    # 3) Single Selenium driver for all work
    driver = _create_driver()
    try:
        # Try to reuse cookies from previous Selenium login if available
        try:
            if product_urls:
                _load_cookies_into_driver(driver, product_urls[0])
        except Exception as e:
            print(f"[WARN] Could not load cookies into driver: {e}")

        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()

            reviews_done = 0

            for idx, product_url in enumerate(product_urls, start=1):
                if reviews_done >= max_reviews:
                    break

                if idx > 1:
                    pause = random.uniform(5.0, 11.0)
                    print(f"[DEBUG] Sleeping {pause:.1f}s before product {idx}...")
                    time.sleep(pause)

                if progress_callback:
                    progress_callback(
                        "scrape_products",
                        reviews_done,
                        max_reviews,
                        (
                            f"Processing product {idx}/{total_products} "
                            f"(reviews scraped so far: {reviews_done})..."
                        ),
                    )

                reviews_done = _scrape_product_and_reviews(
                    driver=driver,
                    product_url=product_url,
                    category=category_label,
                    writer=writer,
                    max_reviews=max_reviews,
                    reviews_done=reviews_done,
                    progress_callback=progress_callback,
                    product_index=idx,
                    total_products=total_products,
                )

                # flush to disk so we don't lose progress
                f.flush()

    finally:
        try:
            driver.quit()
        except Exception:
            pass

    return output_path
