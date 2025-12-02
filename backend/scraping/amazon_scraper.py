# backend/scraping/amazon_scraper.py

import csv
import os
import random
import time
from datetime import datetime
from typing import Callable, Optional, List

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


BLOCK_SLEEP_SECONDS = 600  # 5 minutes; set to 1200 for 20 minutes if you like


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
            time.sleep(random.uniform(1.5, 3.0))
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
    review_base_url = f"https://www.amazon.com/product-reviews/{asin}/"

    # Load first reviews page once
    try:
        driver.get(review_base_url)
    except Exception as e:
        print(f"[WARN] Could not load review page {review_base_url}: {e}")
        return reviews_done

    while reviews_done < max_reviews:
        # Wait for review nodes on the current page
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
                f"stopping for this product."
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

        # -------- scrape each review on this page --------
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
                # Most common pattern:
                # <i data-hook="review-star-rating"><span class="a-icon-alt">5.0 out of 5 stars</span></i>
                rating_el = item.find_element(
                    By.XPATH,
                    './/i[@data-hook="review-star-rating"]//span[@class="a-icon-alt"]',
                )
                rating_text = rating_el.text.strip()
                if rating_text:
                    rating_value = rating_text.split(" ")[0]
            except NoSuchElementException:
                # Fallbacks for weird variants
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
                ".//a[@data-hook='review-title']//span",      # most common now
                ".//span[@data-hook='review-title']",         # sometimes direct span
                ".//h5//a[@data-hook='review-title']//span",  # older pattern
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
                "rating": rating_value,         # new column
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

        # Hit cap for this job?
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
            print("[DEBUG] No 'Next page' link found; reached last reviews page.")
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
                "stopping pagination."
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
                "stopping pagination."
            )
            break

        # Random sleep between pages so we look less like a bot
        sleep_for = random.uniform(4.5, 8)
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
