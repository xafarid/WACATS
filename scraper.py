"""
╔══════════════════════════════════════════════════════════════════╗
║  WACAT Scrapper — WhatsApp Catalog Deep Image Scraper           ║
║  Playwright + Python · Persistent Session · Multi-Image Support ║
╚══════════════════════════════════════════════════════════════════╝

Usage:
    python scraper.py

First run  → A Chrome window opens. Scan the QR code to log in.
Next runs  → Session is remembered (no QR needed).

Once WhatsApp Web is loaded, navigate to a specific catalog page,
then press ENTER in the terminal to start scraping.
"""

import os
import sys
import time
import random
import hashlib
import base64
import logging
import requests
from pathlib import Path
from io import BytesIO

from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout
from PIL import Image

# ──────────────────────────────────────────────────────────────────
#  CONFIG
# ──────────────────────────────────────────────────────────────────
USER_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_session")
OUTPUT_DIR    = os.path.join(os.path.dirname(os.path.abspath(__file__)), "katalog_download")
VIEWPORT      = {"width": 1280, "height": 800}   # comfortable for 8 GB RAM
SLOW_MO       = 80                                # ms between Playwright actions
IMAGE_QUALITY = 92                                # JPG quality (1-100)

# Panel constraint — only interact with elements to the RIGHT of this X
# Prevents misclicking contacts in the left panel
RIGHT_PANEL_X_MIN = 500

# Minimum image dimensions — skip thumbnails smaller than this
MIN_IMAGE_WIDTH  = 200
MIN_IMAGE_HEIGHT = 200

# Delay ranges (seconds) — mimics human behaviour
DELAY_CLICK      = (0.6, 1.8)
DELAY_SCROLL     = (0.4, 1.0)
DELAY_NAVIGATION = (1.5, 3.0)

# Timeouts (ms)
TIMEOUT_ELEMENT = 8_000
TIMEOUT_IMAGE   = 10_000

# ──────────────────────────────────────────────────────────────────
#  LOGGING
# ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("wacat")

# ──────────────────────────────────────────────────────────────────
#  HELPERS
# ──────────────────────────────────────────────────────────────────

def human_delay(bounds: tuple[float, float] = DELAY_CLICK) -> None:
    """Sleep for a randomised duration to appear human."""
    time.sleep(random.uniform(*bounds))


def ensure_dir(path: str) -> None:
    """Create directory if it doesn't exist."""
    Path(path).mkdir(parents=True, exist_ok=True)


def save_image_as_jpg(src: bytes | str, dest_path: str) -> bool:
    """
    Download (if URL) and convert any image to RGB .jpg.
    Validates minimum dimensions before saving.
    Returns True on success.
    """
    try:
        if isinstance(src, str):
            resp = requests.get(src, timeout=15)
            resp.raise_for_status()
            data = resp.content
        else:
            data = src

        img = Image.open(BytesIO(data))

        # ── Validate image size — skip tiny thumbnails ──
        if img.width < MIN_IMAGE_WIDTH or img.height < MIN_IMAGE_HEIGHT:
            log.warning(
                "  ⏭ Skipped thumbnail (%d×%d) — below minimum %d×%d",
                img.width, img.height, MIN_IMAGE_WIDTH, MIN_IMAGE_HEIGHT,
            )
            return False

        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")

        img.save(dest_path, "JPEG", quality=IMAGE_QUALITY, optimize=True)
        log.info("  ✔ Saved %s (%d×%d)", os.path.basename(dest_path), img.width, img.height)
        return True
    except Exception as exc:
        log.warning("  ✘ Image save failed: %s", exc)
        return False


def is_in_right_panel(element) -> bool:
    """
    Check if an element's bounding box is in the right panel (X > RIGHT_PANEL_X_MIN).
    Prevents accidentally clicking contacts in the left panel.
    """
    try:
        box = element.bounding_box()
        if box and box["x"] >= RIGHT_PANEL_X_MIN:
            return True
        if box:
            log.debug("  Element at X=%.0f — skipped (left panel)", box["x"])
        return False
    except Exception:
        return False


def check_image_size_in_browser(page, img_element) -> tuple[int, int]:
    """
    Check the naturalWidth/naturalHeight of an <img> element in-browser.
    Returns (width, height) or (0, 0) on failure.
    """
    try:
        dims = img_element.evaluate("""
            el => ({
                w: el.naturalWidth || el.width || 0,
                h: el.naturalHeight || el.height || 0
            })
        """)
        return (dims["w"], dims["h"])
    except Exception:
        return (0, 0)


# ──────────────────────────────────────────────────────────────────
#  SCRAPER CORE
# ──────────────────────────────────────────────────────────────────

class CatalogScraper:
    """Scrapes every product image from a WA Business Catalog page."""

    def __init__(self, page):
        self.page = page
        self.seen_hashes: set[str] = set()   # deduplicate images
        self.counter = 0

    # ── Auto-scroll to trigger lazy-load ─────────────────────────
    def auto_scroll(self, container_selector: str | None = None) -> int:
        """
        Scroll down inside the catalog list to force lazy-loading.
        Returns the number of scroll steps performed.
        """
        log.info("⏬ Auto-scrolling to load all products …")

        # Try several possible scroll containers
        scroll_targets = [
            container_selector,
            'div[data-testid="catalog-product-list"]',
            'div[role="listbox"]',
            "#pane-side",
            'div[data-tab]',
        ]

        scroll_el = None
        for sel in scroll_targets:
            if sel is None:
                continue
            try:
                el = self.page.query_selector(sel)
                if el:
                    scroll_el = el
                    break
            except Exception:
                pass

        steps = 0
        prev_height = 0
        stable_count = 0

        while stable_count < 5:
            if scroll_el:
                scroll_el.evaluate("el => el.scrollTop = el.scrollHeight")
            else:
                self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

            human_delay(DELAY_SCROLL)
            steps += 1

            if scroll_el:
                cur_height = scroll_el.evaluate("el => el.scrollHeight")
            else:
                cur_height = self.page.evaluate("document.body.scrollHeight")

            if cur_height == prev_height:
                stable_count += 1
            else:
                stable_count = 0
                prev_height = cur_height

        log.info("  Scrolled %d times. Content height stabilised.", steps)
        return steps

    # ── Collect product card elements ────────────────────────────
    def get_product_cards(self) -> list:
        """
        Return a list of clickable product-card elements.
        Uses multiple selector strategies + bounding-box filtering
        to only pick elements in the RIGHT panel (X > RIGHT_PANEL_X_MIN).
        """
        # Strategy 1: data-testid selectors (most specific)
        selectors = [
            'div[data-testid="catalog-product-card"]',
            'div[data-testid="catalog-item"]',
            'div[data-testid*="catalog"] div[role="button"]',
        ]

        for sel in selectors:
            raw = self.page.query_selector_all(sel)
            cards = [c for c in raw if is_in_right_panel(c)]
            if cards:
                log.info("  Found %d product cards via [%s] (filtered to right panel)", len(cards), sel)
                return cards

        # Strategy 2: role-based selectors
        role_selectors = [
            'div[role="listitem"]',
            'div[role="row"]',
            'div[role="button"]',
        ]

        for sel in role_selectors:
            raw = self.page.query_selector_all(sel)
            cards = [c for c in raw if is_in_right_panel(c)]
            if cards:
                log.info("  Found %d product cards via [%s] (filtered to right panel)", len(cards), sel)
                return cards

        # Strategy 3: Bounding-box heuristic fallback
        # Find all clickable divs in the right panel that contain an image
        log.info("  Trying bounding-box heuristic fallback …")
        try:
            all_divs = self.page.query_selector_all('div[tabindex], div[role="button"], div[class*="catalog"]')
            cards = []
            for div in all_divs:
                if not is_in_right_panel(div):
                    continue
                # Must contain an image to be a product card
                inner_img = div.query_selector("img")
                if inner_img:
                    box = div.bounding_box()
                    # Product cards are typically 60-400px tall
                    if box and 50 < box["height"] < 500:
                        cards.append(div)
            if cards:
                log.info("  Found %d product cards via bounding-box heuristic", len(cards))
                return cards
        except Exception as exc:
            log.debug("  Bounding-box fallback failed: %s", exc)

        log.warning(
            "⚠  Could not auto-detect product cards. "
            "Please inspect the page and update selectors in scraper.py."
        )
        return []

    # ── Extract image(s) from the open detail view ───────────────
    def extract_detail_images(self) -> list[str]:
        """
        Once a product detail is open, grab ALL image URLs.
        Three strategies tried in order:
          1. Click each thumbnail in the detail view
          2. Click Next/chevron button to swipe through gallery
          3. Grab all visible images at once
        NO right-panel filter here — dialogs/overlays can be anywhere.
        """
        urls: list[str] = []
        seen_srcs: set[str] = set()  # URL-based dedup within this product

        # Wait for detail view to fully load
        human_delay(DELAY_NAVIGATION)
        # Extra wait for blob images to finish loading
        time.sleep(1.0)

        # ── Image selectors — NO right-panel filter (dialogs are fullscreen) ──
        img_selectors = [
            'img[data-testid="media-canvas-img"]',
            'img[data-testid="media-url-provider"]',
            'img[data-testid="image-preview"]',
            'img[data-testid="media-content"]',
            'div[data-testid="image-thumb"] img',
            'div[data-testid="conv-msg-media-cell"] img',
            'div[data-testid="lightbox"] img',
            'div[data-testid="media-viewer"] img',
            'div[data-testid="media-viewer-container"] img',
            'div[role="dialog"] img',
            "img[src^='blob:']",
            "img[src^='https']",
        ]

        def _grab_largest_img() -> str | None:
            """
            Find the largest visible image in the detail view.
            No right-panel filter — detail dialogs can be anywhere.
            Returns the src URL or None.
            """
            best_src = None
            best_area = 0

            for sel in img_selectors:
                try:
                    imgs = self.page.query_selector_all(sel)
                    for img in imgs:
                        src = img.get_attribute("src")
                        if not src:
                            continue
                        if "blob:" not in src and "http" not in src:
                            continue
                        # Skip already-seen URLs
                        if src in seen_srcs:
                            continue
                        # Get real dimensions
                        w, h = check_image_size_in_browser(self.page, img)
                        area = w * h
                        if area > best_area:
                            best_area = area
                            best_src = src
                except Exception:
                    pass

            if best_src:
                log.info("    🖼 Found image (%d px²)", best_area)
            return best_src

        def _add_image(src: str) -> bool:
            """Add image to list if not already seen. Returns True if new."""
            if src in seen_srcs:
                return False
            seen_srcs.add(src)
            urls.append(src)
            log.info("  📸 Image #%d captured.", len(urls))
            return True

        # ── STEP 1: Grab the main (currently visible) image ──────
        log.info("  [Step 1] Grabbing main visible image …")
        main_src = _grab_largest_img()
        if main_src:
            _add_image(main_src)
        else:
            log.warning("  ⚠ No main image found in detail view.")

        # ── STEP 2: Try thumbnail approach ───────────────────────
        # WhatsApp catalog detail often shows small thumbnail strip
        thumb_selectors = [
            'div[data-testid="media-thumb-list"] img',
            'div[data-testid="media-gallery"] img',
            'div[class*="thumbnail"] img',
            'div[class*="thumb"] img',
            'div[class*="gallery"] div img',
            'div[role="listbox"] img',
        ]

        thumbnails_found = False
        for tsel in thumb_selectors:
            try:
                thumbs = self.page.query_selector_all(tsel)
                if len(thumbs) > 1:
                    log.info("  [Step 2] Found %d thumbnails via [%s]", len(thumbs), tsel)
                    thumbnails_found = True
                    for tidx, thumb in enumerate(thumbs):
                        try:
                            # Click thumbnail
                            tbox = thumb.bounding_box()
                            if tbox:
                                self.page.mouse.click(
                                    tbox["x"] + tbox["width"] / 2,
                                    tbox["y"] + tbox["height"] / 2,
                                )
                            else:
                                thumb.click()

                            # Wait for full image to load (important for 8GB RAM)
                            human_delay((1.0, 2.5))

                            src = _grab_largest_img()
                            if src:
                                _add_image(src)
                        except Exception as exc:
                            log.debug("  Thumbnail %d click failed: %s", tidx, exc)
                    break  # Used one successful thumbnail selector
            except Exception:
                pass

        # ── STEP 3: Try Next button swipe approach ───────────────
        if not thumbnails_found:
            log.info("  [Step 3] No thumbnails — trying Next button swipe …")

            next_btn_selectors = [
                'span[data-icon="chevron-right"]',
                'span[data-icon="next"]',
                'span[data-icon="media-forward"]',
                'button[data-testid="next-btn"]',
                '[data-testid="media-viewer-next"]',
                'div[data-testid="forward-btn"]',
                'span[data-testid="next"]',
                'button[aria-label="Next"]',
                'button[aria-label="next"]',
                'button[aria-label="Berikutnya"]',
                'button[class*="next"]',
                'div[class*="next"]',
                'div[class*="forward"]',
            ]

            # Find a working Next button
            next_sel = None
            for sel in next_btn_selectors:
                try:
                    btn = self.page.query_selector(sel)
                    if btn and btn.is_visible():
                        next_sel = sel
                        log.info("    🔄 Found Next button via [%s]", sel)
                        break
                except Exception:
                    pass

            if next_sel:
                fails = 0
                # Unlimited loop — stops when no new image is found
                while True:
                    try:
                        btn = self.page.query_selector(next_sel)
                        if not btn or not btn.is_visible():
                            log.info("    Next button gone — end of gallery.")
                            break

                        # Click via bounding-box center
                        box = btn.bounding_box()
                        if box:
                            self.page.mouse.click(
                                box["x"] + box["width"] / 2,
                                box["y"] + box["height"] / 2,
                            )
                        else:
                            btn.click()

                        # Longer wait for blob loading on 8GB RAM
                        human_delay((1.2, 2.5))
                        time.sleep(0.5)  # extra wait for hi-res blob

                        src = _grab_largest_img()

                        if not src:
                            fails += 1
                            if fails >= 3:
                                log.info("    3 consecutive fails — stopping swipe.")
                                break
                            continue

                        fails = 0

                        if not _add_image(src):
                            # URL already seen — looped back to start
                            log.info("    🔁 Loop detected (same URL) — all images captured.")
                            break

                    except PwTimeout:
                        log.info("    Next button timeout — end of gallery.")
                        break
                    except Exception as exc:
                        fails += 1
                        log.debug("    Swipe error: %s", exc)
                        if fails >= 3:
                            break
            else:
                log.info("    No Next button found.")

        # ── STEP 4: Fallback — grab ALL visible images at once ───
        if len(urls) <= 1:
            log.info("  [Step 4] Fallback — scanning all visible images …")
            for sel in img_selectors:
                try:
                    imgs = self.page.query_selector_all(sel)
                    for img in imgs:
                        src = img.get_attribute("src")
                        if not src or ("blob:" not in src and "http" not in src):
                            continue
                        w, h = check_image_size_in_browser(self.page, img)
                        if w >= MIN_IMAGE_WIDTH and h >= MIN_IMAGE_HEIGHT:
                            _add_image(src)
                except Exception:
                    pass

        log.info("  ✅ Total images captured for this product: %d", len(urls))
        return urls

    # ── Download a single image (blob or http) ───────────────────
    def download_image(self, src: str) -> bool:
        """Download an image from src (blob: or http) and save as JPG."""
        # Deduplicate by hashing the URL
        url_hash = hashlib.md5(src.encode()).hexdigest()
        if url_hash in self.seen_hashes:
            log.info("  ⏭ Duplicate image, skipping.")
            return False
        self.seen_hashes.add(url_hash)

        self.counter += 1
        filename = f"img_{self.counter:04d}.jpg"
        dest = os.path.join(OUTPUT_DIR, filename)

        if src.startswith("blob:"):
            # Blob URLs → read via FileReader in-browser
            try:
                b64 = self.page.evaluate("""
                    async (blobUrl) => {
                        const resp = await fetch(blobUrl);
                        const blob = await resp.blob();
                        return new Promise((resolve, reject) => {
                            const reader = new FileReader();
                            reader.onloadend = () => resolve(reader.result.split(',')[1]);
                            reader.onerror = reject;
                            reader.readAsDataURL(blob);
                        });
                    }
                """, src)

                raw = base64.b64decode(b64)
                return save_image_as_jpg(raw, dest)
            except Exception as exc:
                log.warning("  ✘ Blob fetch failed: %s", exc)
                self.counter -= 1
                return False
        else:
            return save_image_as_jpg(src, dest)

    # ── Close the detail / lightbox view ─────────────────────────
    def close_detail(self) -> None:
        """Press Escape or click the close button to return to the list."""
        close_selectors = [
            'button[data-testid="btn-closer-drawer"]',
            'span[data-testid="x"]',
            'span[data-icon="x"]',
            'div[data-testid="popup-controls-close"]',
            'button[aria-label="Close"]',
            'button[aria-label="close"]',
        ]
        for sel in close_selectors:
            try:
                btn = self.page.query_selector(sel)
                if btn and btn.is_visible():
                    btn.click()
                    human_delay(DELAY_CLICK)
                    return
            except Exception:
                pass

        # Fallback: press Escape
        self.page.keyboard.press("Escape")
        human_delay(DELAY_CLICK)

    # ── Main scrape loop ─────────────────────────────────────────
    def scrape(self) -> int:
        """
        Full scrape cycle:
        1. Auto-scroll to load all products
        2. Click each product card
        3. Grab all images (including slider)
        4. Close detail, move to next
        Returns total images saved.
        """
        ensure_dir(OUTPUT_DIR)

        self.auto_scroll()
        cards = self.get_product_cards()

        if not cards:
            log.error("No product cards found. Aborting.")
            return 0

        total = len(cards)
        log.info("🚀 Starting deep scrape of %d products …", total)

        for idx in range(total):
            # Re-query cards each iteration (DOM may change after scroll/click)
            cards = self.get_product_cards()
            if idx >= len(cards):
                log.warning("  Card index %d out of range. Stopping.", idx)
                break

            card = cards[idx]
            log.info("━━━ Product %d / %d ━━━", idx + 1, total)

            try:
                # Verify card is still in right panel before clicking
                if not is_in_right_panel(card):
                    log.warning("  ⏭ Card %d is in left panel (X < %d), skipping.", idx + 1, RIGHT_PANEL_X_MIN)
                    continue

                # Scroll the card into view
                card.scroll_into_view_if_needed()
                human_delay(DELAY_CLICK)

                # Click using bounding box center for reliability
                box = card.bounding_box()
                if box:
                    cx = box["x"] + box["width"] / 2
                    cy = box["y"] + box["height"] / 2
                    self.page.mouse.click(cx, cy)
                else:
                    card.click()
                human_delay(DELAY_NAVIGATION)

                # Extract all images from detail view
                urls = self.extract_detail_images()
                log.info("  Found %d image(s) in detail view.", len(urls))

                for src in urls:
                    self.download_image(src)

                # Close detail and return to list
                self.close_detail()

            except Exception as exc:
                log.error("  ✘ Failed on product %d: %s", idx + 1, exc)
                # Try to recover by pressing Escape
                try:
                    self.page.keyboard.press("Escape")
                    human_delay(DELAY_CLICK)
                except Exception:
                    pass

        return self.counter


# ──────────────────────────────────────────────────────────────────
#  ENTRY POINT
# ──────────────────────────────────────────────────────────────────

def main():
    ensure_dir(USER_DATA_DIR)
    ensure_dir(OUTPUT_DIR)

    log.info("╔═══════════════════════════════════════════════╗")
    log.info("║   WACAT Scrapper — WhatsApp Catalog Scraper   ║")
    log.info("╚═══════════════════════════════════════════════╝")

    with sync_playwright() as pw:
        log.info("Launching browser (persistent session) …")

        context = pw.chromium.launch_persistent_context(
            user_data_dir=USER_DATA_DIR,
            headless=False,
            viewport=VIEWPORT,
            slow_mo=SLOW_MO,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--no-sandbox",
            ],
            ignore_default_args=["--enable-automation"],
            locale="en-US",
            timezone_id="Asia/Jakarta",
        )

        page = context.pages[0] if context.pages else context.new_page()

        # Navigate to WhatsApp Web
        log.info("Opening WhatsApp Web …")
        page.goto("https://web.whatsapp.com", wait_until="domcontentloaded")

        print()
        print("=" * 56)
        print("  1. Jika ini pertama kali, scan QR code-nya.")
        print("  2. Buka kontak Bisnis → klik Katalog yang ingin")
        print("     di-scrape.")
        print("  3. Setelah halaman katalog terlihat, kembali")
        print("     ke terminal dan tekan ENTER.")
        print("=" * 56)

        input("\n  ▶  Tekan ENTER ketika sudah di halaman katalog … ")

        scraper = CatalogScraper(page)
        saved = scraper.scrape()

        log.info("═" * 50)
        log.info("✅ Selesai! %d gambar tersimpan di: %s", saved, os.path.abspath(OUTPUT_DIR))
        log.info("═" * 50)

        input("\nTekan ENTER untuk menutup browser … ")
        context.close()


if __name__ == "__main__":
    main()
