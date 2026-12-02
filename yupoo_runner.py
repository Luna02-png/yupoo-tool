#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import io
from itertools import count
import re
import os
import time
import json
import shutil
import hashlib
import threading
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests
from flask import Flask, request, jsonify
from PIL import Image, UnidentifiedImageError

try:
    from ai_selector import (
        score_product_image_bytes,
        calculate_ai_score_adjustment,
    )
    AI_SELECTOR_IMPORT_OK = True
    AI_SELECTOR_IMPORT_ERROR = ""
except Exception as _ai_import_error:
    AI_SELECTOR_IMPORT_OK = False
    AI_SELECTOR_IMPORT_ERROR = str(_ai_import_error)
    print(f"[AI SELECTOR IMPORT WARN] {_ai_import_error}; rule-based fallback remains active")

    def score_product_image_bytes(content: bytes):
        return None

    def calculate_ai_score_adjustment(confidence):
        return 0.0

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

# Excel export with real embedded images
from openpyxl import load_workbook
from openpyxl.drawing.image import Image as XLImage

# ================= CONFIG =================
RUNNER_TOKEN = "DOPE_TOKEN_123"
PORT = 8787

GOOGLE_SHEET_ID = "1aK_8dlQtf2DsJFNDDyBS_OsDJr03PsAYBYRN9t4k9sM"
GOOGLE_SHEET_NAME = ""   # để trống = đọc sheet mặc định
DRIVE_FOLDER_ID = "1T0zMEoni8-IS-zBnR2ADq0suONuRTsoQ"

CLIENT_SECRET_FILE = "client_secret.json"
TOKEN_FILE = "token.json"

TEMP_DIR = Path("temp_images")
TEMP_DIR.mkdir(exist_ok=True)

YUPOO_PROFILE_DIR = Path("yupoo_profile")
YUPOO_PROFILE_DIR.mkdir(exist_ok=True)

YUPOO_PROFILE_META = Path("yupoo_profile_meta.json")
YUPOO_DOMAIN_CACHE_FILE = Path("yupoo_domain_unlock_cache.json")
IMAGE_CACHE_FILE = Path("image_cache_map.json")
YUPOO_AI_CACHE_FILE = Path("yupoo_ai_classification_cache.json")
YUPOO_AI_CACHE_MAX_ENTRIES = 8000
STORE_DOMAIN_CACHE_FILE = Path("store_domain_unlock_cache.json")
PROFILE_MAX_DAYS = 7

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://yupoo.com/",
}

REQUEST_TIMEOUT = 30

# ── Blob size limits (Google Sheets: max 2 MB / 1 000 000 pixels) ──────────
# We keep hard margins below those limits so Drive → Sheets insert never fails.
BLOB_MAX_BYTES      = 1_700_000   # 1.7 MB  (safe margin below 2 MB)
BLOB_MAX_PIXELS     = 950_000     # 950 k px (safe margin below 1 M)
MAX_EDGE            = 900         # longest side cap before pixel check
JPEG_QUALITY_START  = 65          # starting quality
JPEG_QUALITY_MIN    = 35          # absolute floor
# ────────────────────────────────────────────────────────────────────────────

MIN_GOOD_WIDTH  = 220
MIN_GOOD_HEIGHT = 220
YUPOO_MIN_WIDTH = 100
YUPOO_MIN_HEIGHT = 100

DEBUG_SCREENSHOT = True
MANUAL_LOGIN_TIMEOUT_SEC = 600

# ================= SNEAKERNEWS SAFE PATCH =================
SNEAKERNEWS_DOMAIN = "sneakernews.com"

flask_app = Flask(__name__)
RUNNER_BUSY_LOCK = threading.Lock()

# ================= GOOGLE AUTH =================
def get_google_creds() -> Credentials:
    creds = None

    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())

    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())

    return creds


def get_drive():
    return build("drive", "v3", credentials=get_google_creds(), cache_discovery=False)


def get_sheets():
    return build("sheets", "v4", credentials=get_google_creds(), cache_discovery=False)


# ================= HELPERS =================
def is_yupoo(url: str) -> bool:
    return "yupoo.com" in (url or "").lower()


def is_store_product_page(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        path = parsed.path.lower()
        return (
            ("streetwearcrib.com" in host or "dopekicksworld.com" in host)
            and "/product/" in path
        )
    except Exception:
        return False


def is_article_page(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
        return (
            "houseofheat.co" in host
            or "sneakernews.com" in host
            or "sneakerbardetroit.com" in host
            or "nicekicks.com" in host
            or "complex.com" in host
        )
    except Exception:
        return False


def md5_text(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def parse_yupoo_key(url: str) -> str:
    m = re.search(r"/albums/(\d+)", url, re.I)
    if m:
        return m.group(1)

    path = urlparse(url).path.rstrip("/")
    last = path.split("/")[-1]
    last = re.sub(r"\.(jpg|jpeg|png|webp)$", "", last, flags=re.I)
    return last or md5_text(url)


def parse_store_key(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    slug = path.split("/")[-1] if path else ""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", slug).strip("-")
    return slug or md5_text(url)


def is_bad_image_src(src: str) -> bool:
    low = src.lower()
    bad_terms = [
        "logo", "icon", "sprite", "favicon", "emoji", "avatar",
        "placeholder", "loading", "spinner", "captcha"
    ]
    return any(t in low for t in bad_terms)


def _safe_int(val) -> int:
    try:
        return int(float(str(val).replace("%", "").strip()))
    except Exception:
        return 0


def abs_url(base_url: str, src: str) -> str:
    if not src:
        return ""
    src = src.strip()
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return urljoin(base_url, src)
    if src.startswith("http"):
        return src
    return urljoin(base_url, src)


# ================= DIRECT IMAGE / SNEAKERNEWS HELPERS =================
def clean_image_url(url: str) -> str:
    if not url:
        return url

    low = url.lower()

    if "/wp-content/uploads/" in low and re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", low):
        return url.split("?")[0]

    return url


def is_direct_image_url(url: str) -> bool:
    try:
        clean = clean_image_url(url)
        path = urlparse(clean).path.lower()
        return path.endswith((".jpg", ".jpeg", ".png", ".webp"))
    except Exception:
        return False


def is_sneakernews_url(url: str) -> bool:
    return SNEAKERNEWS_DOMAIN in (url or "").lower()


def make_headers_for_url(url: str):
    headers = dict(HEADERS)
    try:
        domain = urlparse(url).netloc.lower()
        if domain:
            headers["Referer"] = f"https://{domain}/"
            headers["Origin"] = f"https://{domain}"
    except Exception:
        pass

    headers["Accept"] = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
    headers["Accept-Language"] = "en-US,en;q=0.9"
    headers["Cache-Control"] = "no-cache"
    headers["Pragma"] = "no-cache"
    return headers


# ================= HTML METADATA IMAGE FALLBACK =================
def _clean_meta_image_url(u: str) -> str:
    if not u:
        return ""
    u = u.strip().strip('"').strip("'")
    u = u.replace("\\/", "/")
    u = u.replace("&amp;", "&")
    return u


def extract_metadata_image_urls_from_html(html: str, base_url: str = ""):
    """
    Generic metadata image extractor for pages like StockX, Nike, KicksOnFire,
    SneakerBarDetroit, article pages, and other product pages.
    Added as fallback only; it does not change existing Yupoo/store/article flow.
    """
    if not html:
        return []

    candidates = []

    def add(u, score=0, source=""):
        u = _clean_meta_image_url(u)
        if not u:
            return
        u = abs_url(base_url, u)
        if not u.startswith("http"):
            return
        low = u.lower()
        if is_bad_image_src(u):
            return
        if any(t in low for t in ["logo", "favicon", "sprite", "icon", "avatar", "placeholder", "loading", "spinner", "captcha"]):
            return
        # Prefer actual image/CDN URLs. Keep CDN URLs even if no file extension.
        if not (
            any(ext in low for ext in [".jpg", ".jpeg", ".png", ".webp", ".avif"])
            or "images.stockx.com" in low
            or "stockx-assets" in low
            or "static.nike.com" in low
            or "sneakernews.com/wp-content/uploads" in low
            or "wp-content/uploads" in low
            or "cdn" in low
            or "images" in low
            or "image" in low
        ):
            return
        candidates.append({"src": u, "score": score, "source": source})

    # OpenGraph / Twitter / itemprop meta image
    meta_patterns = [
        (r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']', 1000, "og:image"),
        (r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']', 1000, "og:image"),
        (r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']', 950, "twitter:image"),
        (r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']', 950, "twitter:image"),
        (r'<meta[^>]+itemprop=["\']image["\'][^>]+content=["\']([^"\']+)["\']', 900, "itemprop:image"),
        (r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+itemprop=["\']image["\']', 900, "itemprop:image"),
        (r'<link[^>]+rel=["\']image_src["\'][^>]+href=["\']([^"\']+)["\']', 880, "image_src"),
    ]

    for pat, score, source in meta_patterns:
        for m in re.findall(pat, html, flags=re.I | re.S):
            add(m, score, source)

    # JSON-LD image fields
    try:
        for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, flags=re.I | re.S):
            block = block.strip()
            if not block:
                continue
            try:
                data = json.loads(block)
            except Exception:
                # fallback regex inside JSON-LD
                for m in re.findall(r'"image"\s*:\s*"([^"]+)"', block, flags=re.I):
                    add(m, 850, "jsonld:image")
                for m in re.findall(r'"image"\s*:\s*\[\s*"([^"]+)"', block, flags=re.I):
                    add(m, 850, "jsonld:image[]")
                continue

            def walk(obj):
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        lk = str(k).lower()
                        if lk in ("image", "thumbnailurl", "thumbnail", "contenturl"):
                            if isinstance(v, str):
                                add(v, 850, f"jsonld:{lk}")
                            elif isinstance(v, list):
                                for x in v:
                                    if isinstance(x, str):
                                        add(x, 850, f"jsonld:{lk}[]")
                                    elif isinstance(x, dict):
                                        walk(x)
                            elif isinstance(v, dict):
                                walk(v)
                        else:
                            walk(v)
                elif isinstance(obj, list):
                    for x in obj:
                        walk(x)

            walk(data)
    except Exception as e:
        print(f"[META JSONLD WARN] {e}")

    # Common embedded image URLs (StockX/Nike/article fallback)
    raw_patterns = [
        r'https?://images\.stockx\.com/[^"\'<>\s\\]+',
        r'https?://stockx-assets\.imgix\.net/[^"\'<>\s\\]+',
        r'https?://static\.nike\.com/[^"\'<>\s\\]+',
        r'https?://[^"\'<>\s\\]+?/wp-content/uploads/[^"\'<>\s\\]+?\.(?:jpg|jpeg|png|webp|avif)(?:\?[^"\'<>\s\\]*)?',
        r'https?://[^"\'<>\s\\]+?\.(?:jpg|jpeg|png|webp|avif)(?:\?[^"\'<>\s\\]*)?',
    ]
    for pat in raw_patterns:
        for m in re.findall(pat, html, flags=re.I):
            add(m, 600, "raw-image-url")

    # De-dupe and score
    seen = set()
    out = []
    for c in candidates:
        u = c["src"]
        if u in seen:
            continue
        seen.add(u)
        low = u.lower()
        score = c["score"]
        if "images.stockx.com" in low:
            score += 500
        if "static.nike.com" in low:
            score += 450
        if "wp-content/uploads" in low:
            score += 350
        if any(k in low for k in ["jordan", "nike", "air-", "air_", "dunk", "shoe", "sneaker", "new-balance"]):
            score += 150
        if any(t in low for t in ["logo", "banner", "hero", "avatar", "placeholder"]):
            score -= 400
        out.append({"src": u, "score": score, "source": c["source"]})

    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def download_metadata_image_from_html(url: str, filename: str) -> bool:
    """
    Request HTML then download og:image/twitter:image/json-ld image.
    This is a safe fallback before browser screenshot.
    """
    try:
        print(f"[META HTML] {url}")
        headers = make_headers_for_url(url)
        headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"

        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        print(f"[META HTML DEBUG] status={r.status_code} ctype={ctype} size={len(r.content)} final_url={r.url}")

        if r.status_code != 200 or "text/html" not in ctype:
            return False

        candidates = extract_metadata_image_urls_from_html(r.text, r.url)
        print(f"[META IMAGE CANDIDATES] {len(candidates)}")
        for c in candidates[:20]:
            img_url = c["src"]
            print(f"[META TRY IMAGE] score={int(c['score'])} source={c['source']} url={img_url[:180]}")
            if download_image_url(img_url, r.url, filename):
                print(f"[META IMAGE OK] {filename}")
                return True

    except Exception as e:
        print(f"[META IMAGE ERROR] {url} -> {e}")

    return False


def download_metadata_image_with_browser(url: str, filename: str) -> bool:
    """
    Browser metadata fallback for pages that block requests but still expose meta tags
    after Chromium loads. Used before screenshot fallback.
    """
    p = None
    context = None
    try:
        print(f"[META BROWSER OPEN] {url}")
        p, context = open_persistent_context(headless=True)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)

        html = page.content()
        candidates = extract_metadata_image_urls_from_html(html, url)
        print(f"[META BROWSER CANDIDATES] {len(candidates)}")

        for c in candidates[:20]:
            img_url = c["src"]
            print(f"[META BROWSER TRY IMAGE] score={int(c['score'])} source={c['source']} url={img_url[:180]}")
            if download_image_url(img_url, url, filename):
                context.close(); p.stop()
                print(f"[META BROWSER IMAGE OK] {filename}")
                return True

        context.close(); p.stop()
    except Exception as e:
        print(f"[META BROWSER ERROR] {url} -> {e}")
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass

    return False


def extract_sneakernews_images_from_html(html: str):
    if not html:
        return []

    candidates = []

    patterns = [
        r'https://sneakernews\.com/wp-content/uploads/[^"\'<>\s]+?\.(?:jpg|jpeg|png|webp)(?:\?[^"\'<>\s]*)?',
        r'https:\\/\\/sneakernews\.com\\/wp-content\\/uploads\\/[^"\'<>\s]+?\.(?:jpg|jpeg|png|webp)(?:\\?[^"\'<>\s]*)?',
    ]

    for pat in patterns:
        for m in re.findall(pat, html, flags=re.I):
            u = m.replace("\\/", "/")
            u = clean_image_url(u)
            if u and u.startswith("http") and u not in candidates:
                candidates.append(u)

    def score_url(u: str) -> int:
        low = u.lower()
        score = 0
        if "/wp-content/uploads/" in low:
            score += 100
        if any(x in low for x in ["logo", "icon", "avatar", "placeholder"]):
            score -= 100
        nums = re.findall(r'-(\d+)\.(jpg|jpeg|png|webp)$', low)
        if nums:
            try:
                score += min(int(nums[-1][0]), 20)
            except Exception:
                pass
        if any(k in low for k in ["jordan", "nike", "air-", "air_"]):
            score += 20
        return score

    candidates.sort(key=score_url, reverse=True)
    return candidates


def download_sneakernews_article_image(url: str, filename: str) -> bool:
    try:
        print(f"[SNEAKERNEWS HTML] {url}")
        headers = make_headers_for_url(url)
        headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"

        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        print(f"[SNEAKERNEWS HTML DEBUG] status={r.status_code} ctype={ctype} size={len(r.content)}")

        if r.status_code != 200:
            print(f"[SNEAKERNEWS HTML FAIL] HTTP {r.status_code}")
            return False

        html = r.text
        image_urls = extract_sneakernews_images_from_html(html)
        print(f"[SNEAKERNEWS IMAGES FOUND] {len(image_urls)}")

        for img_url in image_urls[:20]:
            print(f"[SNEAKERNEWS TRY IMAGE] {img_url}")
            if download_requests(img_url, filename):
                return True

        print("[SNEAKERNEWS HTML IMAGE FAIL] no valid image downloaded")
        return False

    except Exception as e:
        print(f"[SNEAKERNEWS HTML ERROR] {url} -> {e}")
        return False



def is_lock_placeholder_image(content: bytes) -> bool:
    """
    Detect obvious lock/placeholder images without rejecting normal white-background
    product thumbnails. A white background is valid when a meaningful foreground
    object occupies part of the image.
    """
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        w, h = img.size
        if w < 80 or h < 80:
            return True

        sample = img.copy()
        sample.thumbnail((128, 128), Image.LANCZOS)
        pixels = list(sample.getdata())
        if not pixels:
            return True

        sw, sh = sample.size
        px = sample.load()
        border = []
        for x in range(sw):
            border.append(px[x, 0])
            border.append(px[x, sh - 1])
        for y in range(sh):
            border.append(px[0, y])
            border.append(px[sw - 1, y])

        bg = tuple(
            sorted(c[channel] for c in border)[len(border) // 2]
            for channel in range(3)
        )

        foreground = 0
        white = 0
        for r, g, b in pixels:
            if r >= 246 and g >= 246 and b >= 246:
                white += 1
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) >= 55:
                foreground += 1

        total = max(1, len(pixels))
        foreground_ratio = foreground / total
        white_ratio = white / total
        unique = len(set(pixels))

        if white_ratio >= 0.975 and foreground_ratio < 0.012:
            return True
        if unique < 18 and foreground_ratio < 0.018:
            return True

        return False
    except Exception:
        return True

def normalize_and_save_img(content: bytes, path: Path) -> bool:
    """
    Resize + recompress image so it always fits Google Sheets blob limits:
      - File size  ≤ BLOB_MAX_BYTES  (1.7 MB, hard margin below 2 MB cap)
      - Pixel count ≤ BLOB_MAX_PIXELS (950 k, hard margin below 1 M cap)
      - Longest side ≤ MAX_EDGE      (900 px)

    Strategy:
      1. Open & convert to RGB.
      2. Reject if too small (< MIN_GOOD_WIDTH / MIN_GOOD_HEIGHT).
      3. Cap longest edge to MAX_EDGE.
      4. Cap total pixels to BLOB_MAX_PIXELS.
      5. Iteratively compress from JPEG_QUALITY_START down to JPEG_QUALITY_MIN
         until both pixel AND byte constraints are met.
      6. If still over limits after quality loop, do one final emergency resize.
    """
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        w, h = img.size

        # ── 1. Reject tiny images ──────────────────────────────────────────
        if w < MIN_GOOD_WIDTH or h < MIN_GOOD_HEIGHT:
            print(f"[IMG TOO SMALL] {path.name}: {w}x{h}")
            return False

        # ── 2. Cap longest edge ────────────────────────────────────────────
        if max(w, h) > MAX_EDGE:
            ratio = MAX_EDGE / float(max(w, h))
            img = img.resize(
                (max(1, int(w * ratio)), max(1, int(h * ratio))),
                Image.LANCZOS
            )
            w, h = img.size

        # ── 3. Cap total pixels ────────────────────────────────────────────
        if w * h > BLOB_MAX_PIXELS:
            ratio = (BLOB_MAX_PIXELS / float(w * h)) ** 0.5
            img = img.resize(
                (max(1, int(w * ratio)), max(1, int(h * ratio))),
                Image.LANCZOS
            )
            w, h = img.size

        # ── 4. Quality loop: shrink until both byte & pixel caps pass ──────
        quality = JPEG_QUALITY_START
        saved = False

        while quality >= JPEG_QUALITY_MIN:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality, optimize=False, progressive=False, subsampling=0)
            size_bytes = buf.tell()
            pixels = w * h

            if size_bytes <= BLOB_MAX_BYTES and pixels <= BLOB_MAX_PIXELS:
                with open(path, "wb") as f:
                    f.write(buf.getvalue())
                print(
                    f"[IMG SAVED] {path.name}: {w}x{h} "
                    f"({pixels} px), {size_bytes} bytes, q={quality}"
                )
                saved = True
                break

            quality -= 5

        # ── 5. Emergency resize if quality loop exhausted ──────────────────
        if not saved:
            # Force pixel count down aggressively then save at floor quality.
            emergency_pixels = min(BLOB_MAX_PIXELS, w * h)
            ratio = (emergency_pixels / float(w * h)) ** 0.5 * 0.80  # extra 20% cut
            img = img.resize(
                (max(1, int(w * ratio)), max(1, int(h * ratio))),
                Image.LANCZOS
            )
            w, h = img.size

            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=JPEG_QUALITY_MIN, optimize=False, progressive=False, subsampling=0)
            size_bytes = buf.tell()

            with open(path, "wb") as f:
                f.write(buf.getvalue())

            print(
                f"[IMG SAVED EMERGENCY] {path.name}: {w}x{h} "
                f"({w*h} px), {size_bytes} bytes, q={JPEG_QUALITY_MIN}"
            )

        # ── 6. Final byte sanity check (should never trigger, but just in case) ──
        actual_size = path.stat().st_size
        if actual_size > BLOB_MAX_BYTES:
            print(f"[IMG WARN] {path.name} still {actual_size} bytes after all passes – uploading anyway")

        return True

    except (UnidentifiedImageError, OSError) as e:
        print(f"[normalize_and_save_img ERROR] {path.name}: {e}")
        return False


def normalize_and_save_yupoo_img(content: bytes, path: Path) -> bool:
    """
    Normalize Yupoo images while accepting thumbnails from 100x100.
    Small valid thumbnails are upscaled before the existing blob-safe normalizer.
    """
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        w, h = img.size
        if w < YUPOO_MIN_WIDTH or h < YUPOO_MIN_HEIGHT:
            print(f"[YUPOO IMG TOO SMALL] {path.name}: {w}x{h}")
            return False

        if w < MIN_GOOD_WIDTH or h < MIN_GOOD_HEIGHT:
            scale = max(
                MIN_GOOD_WIDTH / float(max(1, w)),
                MIN_GOOD_HEIGHT / float(max(1, h))
            )
            img = img.resize(
                (max(MIN_GOOD_WIDTH, int(round(w * scale))),
                 max(MIN_GOOD_HEIGHT, int(round(h * scale)))),
                Image.LANCZOS
            )
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=88, optimize=False, progressive=False, subsampling=0)
            content = buf.getvalue()
            print(f"[YUPOO THUMBNAIL UPSCALE] {path.name}: {w}x{h} -> {img.width}x{img.height}")

        return normalize_and_save_img(content, path)
    except Exception as e:
        print(f"[YUPOO NORMALIZE ERROR] {path.name}: {e}")
        return False


# ================= DRIVE =================
def find_drive_file(service, filename: str):
    safe_name = filename.replace("'", "\\'")
    query = f"'{DRIVE_FOLDER_ID}' in parents and name = '{safe_name}' and trashed=false"
    res = service.files().list(
        q=query,
        fields="files(id,name)",
        pageSize=10,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    files = res.get("files", [])
    return files[0]["id"] if files else None


def upload_drive(local_path: Path, filename: str) -> bool:
    """
    Upload to Drive.
    Safety guard: always re-run normalize_and_save_img on the file right before
    uploading so screenshots / any other source are guaranteed blob-safe.
    """
    try:
        # ── Pre-upload blob-safety guard ──────────────────────────────────
        if local_path.exists():
            try:
                with open(local_path, "rb") as f:
                    content = f.read()

                img_check = Image.open(io.BytesIO(content)).convert("RGB")
                w, h = img_check.size
                file_size = len(content)

                needs_reprocess = (
                    w * h > BLOB_MAX_PIXELS
                    or max(w, h) > MAX_EDGE
                    or file_size > BLOB_MAX_BYTES
                )

                if needs_reprocess:
                    print(
                        f"[UPLOAD GUARD] {filename}: {w}x{h} ({w*h} px), "
                        f"{file_size} bytes → reprocessing before upload"
                    )
                    if not normalize_and_save_img(content, local_path):
                        print(f"[UPLOAD GUARD FAIL] Could not reprocess {filename}")
                        return False
                else:
                    print(
                        f"[UPLOAD GUARD OK] {filename}: {w}x{h} ({w*h} px), "
                        f"{file_size} bytes – within limits"
                    )

            except Exception as guard_err:
                print(f"[UPLOAD GUARD WARN] {filename}: {guard_err}")
        # ─────────────────────────────────────────────────────────────────

        service = get_drive()
        file_id = find_drive_file(service, filename)
        media = MediaFileUpload(str(local_path), mimetype="image/jpeg", resumable=False)

        if file_id:
            # Replace = permanent delete + create. In-place update keeps old revisions
            # (uses storage) and makes Apps Script getBlob() fail with "INTERNAL".
            # files.delete skips the trash.
            try:
                service.files().delete(fileId=file_id, supportsAllDrives=True).execute()
                print(f"[Drive Deleted old permanently] {filename}")
                file_id = None
            except Exception as del_err:
                print(f"[Drive delete WARN] {filename}: {del_err} -> in-place update")
        if file_id:
            service.files().update(
                fileId=file_id,
                media_body=media,
                supportsAllDrives=True
            ).execute()
            print(f"[Drive Updated] {filename}")
        else:
            service.files().create(
                body={"name": filename, "parents": [DRIVE_FOLDER_ID]},
                media_body=media,
                fields="id,name",
                supportsAllDrives=True,
            ).execute()
            print(f"[Drive Created] {filename}")
        return True

    except Exception as e:
        print(f"[Drive Upload ERROR] {filename}: {e}")
        return False



# ================= IMAGE CACHE MAP =================
def normalize_cache_url(url: str) -> str:
    """Normalize URL key so cached manual images can be reused on retry."""
    try:
        url = (url or "").strip().strip('"').strip("'")
        parsed = urlparse(url)
        scheme = (parsed.scheme or "https").lower()
        host = parsed.netloc.lower()
        path = parsed.path.rstrip("/")
        query = parsed.query
        # Keep query because Yupoo / some CDNs use ids in query, but normalize trailing slash.
        return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")
    except Exception:
        return (url or "").strip()


def load_image_cache() -> dict:
    try:
        if not IMAGE_CACHE_FILE.exists():
            return {}
        data = json.loads(IMAGE_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception as e:
        print(f"[IMAGE CACHE READ ERROR] {e}")
    return {}


def save_image_cache(cache: dict):
    try:
        IMAGE_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[IMAGE CACHE WRITE ERROR] {e}")


# ================= AI CLASSIFICATION CACHE (SPEED OPTIMIZATION) =================
# Composition analysis (pixel scan) and the OpenCLIP AI score are both pure
# functions of the raw image bytes. The same photo is frequently re-seen
# (retries, overlapping probes, reruns of a failed row), so we cache the
# result keyed by a content hash. This never changes what gets picked -
# only avoids recomputing the same classification twice.
_YUPOO_AI_CACHE_MEM: dict = {}
_YUPOO_AI_CACHE_LOADED = False
_YUPOO_AI_CACHE_LOCK = threading.Lock()
_YUPOO_AI_CACHE_DIRTY = False


def _yupoo_content_hash(content: bytes) -> str:
    try:
        return hashlib.sha1(content).hexdigest()
    except Exception:
        return ""


def _load_yupoo_ai_cache_from_disk():
    global _YUPOO_AI_CACHE_MEM, _YUPOO_AI_CACHE_LOADED
    if _YUPOO_AI_CACHE_LOADED:
        return
    try:
        if YUPOO_AI_CACHE_FILE.exists():
            data = json.loads(YUPOO_AI_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _YUPOO_AI_CACHE_MEM = data
    except Exception as e:
        print(f"[YUPOO AI CACHE LOAD ERROR] {e}")
        _YUPOO_AI_CACHE_MEM = {}
    _YUPOO_AI_CACHE_LOADED = True
    print(f"[YUPOO AI CACHE] loaded {len(_YUPOO_AI_CACHE_MEM)} cached classifications")


def _flush_yupoo_ai_cache_to_disk():
    global _YUPOO_AI_CACHE_DIRTY
    if not _YUPOO_AI_CACHE_DIRTY:
        return
    try:
        # Evict oldest entries once the cache grows too large.
        if len(_YUPOO_AI_CACHE_MEM) > YUPOO_AI_CACHE_MAX_ENTRIES:
            items = sorted(
                _YUPOO_AI_CACHE_MEM.items(),
                key=lambda kv: kv[1].get("ts", 0) if isinstance(kv[1], dict) else 0,
            )
            overflow = len(items) - YUPOO_AI_CACHE_MAX_ENTRIES
            for k, _ in items[:overflow]:
                _YUPOO_AI_CACHE_MEM.pop(k, None)

        YUPOO_AI_CACHE_FILE.write_text(
            json.dumps(_YUPOO_AI_CACHE_MEM, ensure_ascii=False), encoding="utf-8"
        )
        _YUPOO_AI_CACHE_DIRTY = False
    except Exception as e:
        print(f"[YUPOO AI CACHE SAVE ERROR] {e}")


def get_yupoo_image_analysis(content: bytes) -> dict:
    """
    Cached wrapper around composition analysis + the OpenCLIP AI score.
    Returns {"composition": dict, "ai_result": dict|None,
             "ai_confidence": float|None, "ai_adjustment": float}.

    Same image bytes -> same result, computed once and reused for the rest
    of the run and future runs (persisted to disk).
    """
    _load_yupoo_ai_cache_from_disk()

    key = _yupoo_content_hash(content)
    if key:
        with _YUPOO_AI_CACHE_LOCK:
            cached = _YUPOO_AI_CACHE_MEM.get(key)
        if isinstance(cached, dict) and "composition" in cached:
            return cached

    composition = analyze_yupoo_product_composition(content)

    ai_result = None
    ai_confidence = None
    ai_adjustment = 0.0
    try:
        ai_result = score_product_image_bytes(content)
        if ai_result:
            ai_confidence = float(ai_result.get("confidence", 0.0))
            ai_adjustment = calculate_ai_score_adjustment(ai_confidence)
    except Exception as ai_error:
        print(f"[YUPOO AI ERROR] {ai_error}; using rule score only")
        ai_result = None
        ai_confidence = None
        ai_adjustment = 0.0

    entry = {
        "composition": composition,
        "ai_result": ai_result,
        "ai_confidence": ai_confidence,
        "ai_adjustment": ai_adjustment,
        "ts": time.time(),
    }

    if key:
        with _YUPOO_AI_CACHE_LOCK:
            _YUPOO_AI_CACHE_MEM[key] = entry
            global _YUPOO_AI_CACHE_DIRTY
            _YUPOO_AI_CACHE_DIRTY = True
        _flush_yupoo_ai_cache_to_disk()

    return entry


def get_standard_filenames_for_url(url: str):
    """Return all standard filenames this URL may use."""
    filenames = []
    try:
        if is_yupoo(url):
            filenames.append(f"{parse_yupoo_key(url)}.jpg")
        elif is_store_product_page(url):
            filenames.append(f"{parse_store_key(url)}.jpg")
            filenames.append(f"{md5_text(url)}.jpg")
        else:
            filenames.append(f"{md5_text(url)}.jpg")
    except Exception:
        filenames.append(f"{md5_text(url)}.jpg")

    # De-dupe preserving order
    out = []
    for f in filenames:
        if f and f not in out:
            out.append(f)
    return out


def remember_image_cache(url: str, filename: str):
    """Remember that a URL already has a good image in Drive."""
    try:
        key = normalize_cache_url(url)
        if not key or not filename:
            return
        cache = load_image_cache()
        entry = cache.get(key, {}) if isinstance(cache.get(key), dict) else {}
        filenames = entry.get("filenames", []) if isinstance(entry.get("filenames"), list) else []
        if filename not in filenames:
            filenames.insert(0, filename)
        # Also remember all standard names for this URL, because manual store saves md5 + slug.
        for f in get_standard_filenames_for_url(url):
            if f not in filenames:
                filenames.append(f)
        # Keep extra fields (e.g. "policy" of the group-image flow); a cache hit
        # calls this too and must not erase them.
        new_entry = dict(entry)
        new_entry.update({
            "url": url,
            "filenames": filenames,
            "primary": filenames[0] if filenames else filename,
            "updated_at": time.time(),
        })
        cache[key] = new_entry
        save_image_cache(cache)
        print(f"[IMAGE CACHE SAVE] {key} -> {filenames}")
    except Exception as e:
        print(f"[IMAGE CACHE SAVE ERROR] {url} -> {e}")


def get_cached_filenames_for_url(url: str):
    filenames = []
    try:
        key = normalize_cache_url(url)
        cache = load_image_cache()
        entry = cache.get(key)
        if isinstance(entry, dict):
            for f in entry.get("filenames", []):
                if f and f not in filenames:
                    filenames.append(f)
            primary = entry.get("primary")
            if primary and primary not in filenames:
                filenames.insert(0, primary)
        elif isinstance(entry, str):
            filenames.append(entry)
    except Exception as e:
        print(f"[IMAGE CACHE GET ERROR] {url} -> {e}")

    for f in get_standard_filenames_for_url(url):
        if f not in filenames:
            filenames.append(f)
    return filenames


def check_drive_cached_image(url: str) -> bool:
    """If image already exists in Drive under cached/standard filename, skip re-download."""
    try:
        filenames = get_cached_filenames_for_url(url)
        if not filenames:
            return False
        service = get_drive()
        for filename in filenames:
            try:
                if find_drive_file(service, filename):
                    remember_image_cache(url, filename)
                    print(f"[IMAGE CACHE HIT] {url} -> {filename}")
                    return True
            except Exception as inner:
                print(f"[IMAGE CACHE CHECK WARN] {filename}: {inner}")
    except Exception as e:
        print(f"[IMAGE CACHE CHECK ERROR] {url} -> {e}")
    return False

# ================= PROFILE =================
def mark_profile_saved():
    data = {"saved_at": time.time()}
    YUPOO_PROFILE_META.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def profile_age_days():
    try:
        if not YUPOO_PROFILE_META.exists():
            return None
        data = json.loads(YUPOO_PROFILE_META.read_text(encoding="utf-8"))
        saved_at = data.get("saved_at", 0)
        return (time.time() - saved_at) / 86400
    except Exception:
        return None


def profile_is_fresh():
    age = profile_age_days()
    return age is not None and age <= PROFILE_MAX_DAYS


def get_yupoo_domain(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().strip()
    except Exception:
        return ""


def load_unlocked_domains() -> set:
    try:
        if not YUPOO_DOMAIN_CACHE_FILE.exists():
            return set()
        data = json.loads(YUPOO_DOMAIN_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return set(str(x).lower().strip() for x in data if x)
        if isinstance(data, dict):
            return set(str(x).lower().strip() for x in data.get("domains", []) if x)
    except Exception as e:
        print(f"[DOMAIN CACHE READ ERROR] {e}")
    return set()


def save_unlocked_domains(domains: set):
    try:
        data = {"domains": sorted(domains), "updated_at": time.time()}
        YUPOO_DOMAIN_CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[DOMAIN CACHE WRITE ERROR] {e}")


def mark_domain_unlocked(url: str):
    domain = get_yupoo_domain(url)
    if not domain:
        return
    domains = load_unlocked_domains()
    if domain not in domains:
        domains.add(domain)
        save_unlocked_domains(domains)
    print(f"[DOMAIN UNLOCKED] {domain}")


def is_domain_unlocked(url: str) -> bool:
    domain = get_yupoo_domain(url)
    if not domain:
        return False
    return domain in load_unlocked_domains()


# ================= STORE / WEB DOMAIN UNLOCK CACHE =================
def get_store_web_domain(url: str) -> str:
    """Domain key for non-Yupoo store/web verification cache."""
    try:
        return urlparse(url).netloc.lower().strip()
    except Exception:
        return ""


def is_store_web_url(url: str) -> bool:
    """Cache only normal store/web URLs, not Yupoo and not blank."""
    try:
        return bool(url and str(url).startswith("http") and not is_yupoo(url))
    except Exception:
        return False


def load_store_unlocked_domains() -> set:
    """Read store/web domain unlock cache from store_domain_unlock_cache.json."""
    try:
        if not STORE_DOMAIN_CACHE_FILE.exists():
            return set()
        data = json.loads(STORE_DOMAIN_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return set(str(x).lower().strip() for x in data if x)
        if isinstance(data, dict):
            return set(str(x).lower().strip() for x in data.get("domains", []) if x)
    except Exception as e:
        print(f"[STORE DOMAIN CACHE READ ERROR] {e}")
    return set()


def save_store_unlocked_domains(domains: set):
    """Save store/web domain unlock cache."""
    try:
        data = {"domains": sorted(domains), "updated_at": time.time()}
        STORE_DOMAIN_CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[STORE DOMAIN CACHE WRITE ERROR] {e}")


def mark_store_domain_unlocked(url: str):
    """
    Mark non-Yupoo domain as verified/unlocked.
    Used after manual store verify or successful browser-profile image capture.
    """
    if not is_store_web_url(url):
        return
    domain = get_store_web_domain(url)
    if not domain:
        return
    domains = load_store_unlocked_domains()
    if domain not in domains:
        domains.add(domain)
        save_store_unlocked_domains(domains)
    print(f"[STORE DOMAIN UNLOCKED] {domain}")


def is_store_domain_unlocked(url: str) -> bool:
    """Return True if a non-Yupoo domain has already been manually/profile verified."""
    if not is_store_web_url(url):
        return False
    domain = get_store_web_domain(url)
    if not domain:
        return False
    return domain in load_store_unlocked_domains()


def clear_store_domain_cache():
    try:
        if STORE_DOMAIN_CACHE_FILE.exists():
            STORE_DOMAIN_CACHE_FILE.unlink()
        print("[STORE DOMAIN CACHE] Cleared")
    except Exception as e:
        print(f"[STORE DOMAIN CACHE CLEAR ERROR] {e}")


def reorder_jobs_for_yupoo_unlock(jobs):
    def job_key(job):
        url = job.get("url", "")
        row = int(job.get("row", 999999))
        if is_yupoo(url):
            domain = get_yupoo_domain(url)
            has_pass = bool((job.get("password") or "").strip())
            return (0 if has_pass else 1, domain, row)
        return (2, "", row)

    ordered = sorted(jobs, key=job_key)
    if ordered:
        print("[JOB ORDER] Auto reorder: Yupoo password rows first, then other Yupoo, then non-Yupoo")
    return ordered


def clear_profile():
    try:
        if YUPOO_PROFILE_DIR.exists():
            shutil.rmtree(YUPOO_PROFILE_DIR, ignore_errors=True)
        YUPOO_PROFILE_DIR.mkdir(exist_ok=True)

        if YUPOO_PROFILE_META.exists():
            YUPOO_PROFILE_META.unlink()

        if YUPOO_DOMAIN_CACHE_FILE.exists():
            YUPOO_DOMAIN_CACHE_FILE.unlink()

        if STORE_DOMAIN_CACHE_FILE.exists():
            STORE_DOMAIN_CACHE_FILE.unlink()

        print("[PROFILE] Cleared")
    except Exception as e:
        print(f"[PROFILE CLEAR ERROR] {e}")


# ================= PLAYWRIGHT =================
def open_persistent_context(headless: bool):
    from playwright.sync_api import sync_playwright
    p = sync_playwright().start()
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(YUPOO_PROFILE_DIR),
        headless=headless,
        viewport={"width": 1440, "height": 900},
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
        ],
    )
    return p, context


def save_debug_page(page, name: str):
    if not DEBUG_SCREENSHOT:
        return
    try:
        path = TEMP_DIR / name
        page.screenshot(path=str(path), full_page=True)
        print(f"[DEBUG SHOT] {path}")
    except Exception:
        pass


def lazy_scroll(page):
    try:
        for _ in range(6):
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(700)
        page.mouse.wheel(0, -99999)
        page.wait_for_timeout(1200)
    except Exception:
        pass


def is_page_locked(page) -> bool:
    """
    Yupoo lock detector.
    Conservative: only used for Yupoo/password pages, not store pages.
    Prevents uploading password/lock screens as product images.
    """
    try:
        # Real password input is the strongest signal.
        try:
            if page.locator('input[type="password"]').count() > 0:
                return True
        except Exception:
            pass

        html = page.content().lower()
        lock_terms = [
            "please enter password",
            "album password",
            "access password",
            "password protected",
            "remember for 7 days",
            "请输入密码",
            "请输入访问密码",
            "访问密码",
            "本页面需要密码",
        ]
        return any(t in html for t in lock_terms)
    except Exception:
        return False


def is_yupoo_restricted_page(page) -> bool:
    """Detect Yupoo access-block pages such as Restricted Access / error 567."""
    try:
        html = page.content().lower()
        restricted_terms = [
            "restricted access",
            "access restricted",
            "error 567",
            ">567<",
            "code 567",
            "temporarily blocked",
            "request blocked",
            "you don't have permission to access",
        ]
        if any(term in html for term in restricted_terms):
            return True

        # Extra visible-text check for pages where the HTML is heavily scripted.
        try:
            body_text = page.locator("body").inner_text(timeout=2000).lower()
            if "restricted access" in body_text and "567" in body_text:
                return True
        except Exception:
            pass

        return False
    except Exception:
        return False


def is_yupoo_blocked(page) -> bool:
    """Unified Yupoo block check: password lock OR restricted-access page."""
    return is_page_locked(page) or is_yupoo_restricted_page(page)


_COLLECT_YUPOO_VISUAL_ELEMENTS_JS = """
(selectors) => {
  const attrs = [
    'src', 'data-src', 'data-original', 'data-lazy', 'data-large_image',
    'data-zoom-image', 'data-o_src', 'srcset', 'data-srcset'
  ];
  const badTerms = [
    'logo', 'icon', 'sprite', 'favicon', 'avatar', 'placeholder',
    'loading', 'spinner', 'captcha', 'restricted', 'qr'
  ];
  const out = [];
  const seen = new Set();

  selectors.forEach((sel, selectorRank) => {
    let els = [];
    try { els = Array.from(document.querySelectorAll(sel)).slice(0, 80); } catch (e) { els = []; }

    els.forEach((el, i) => {
      const r = el.getBoundingClientRect();
      const w = r.width || 0;
      const h = r.height || 0;
      if (w < 60 || h < 60) return;

      let src = '';
      for (const a of attrs) {
        const v = el.getAttribute(a);
        if (!v) continue;
        if (a === 'srcset' || a === 'data-srcset') {
          const parts = v.split(',').map(x => x.trim().split(' ')[0]).filter(Boolean);
          if (parts.length) { src = parts[parts.length - 1]; break; }
        } else {
          src = v;
          break;
        }
      }

      const alt = (el.getAttribute('alt') || '').toLowerCase();
      const cls = (el.getAttribute('class') || '').toLowerCase();
      const joined = `${src.toLowerCase()} ${alt} ${cls}`;
      if (badTerms.some(t => joined.includes(t))) return;

      const key = `${Math.round(w)}:${Math.round(h)}:${src.slice(0, 180)}`;
      if (seen.has(key)) return;
      seen.add(key);

      out.push({ selectorRank, index: i, sel, w, h, src });
    });
  });

  return out;
}
"""


def collect_yupoo_visual_elements(page):
    """
    Collect visible Yupoo product images only, ordered by likely usefulness.

    Optimized: gathers bounding boxes + attributes for every candidate in a
    single page.evaluate() round-trip instead of one bounding_box()/
    get_attribute() Playwright round-trip per element (which was the
    dominant cost on large albums). Locators for the final ranked elements
    are constructed lazily (no DOM access) and only resolved when the
    caller actually screenshots them.
    """
    selectors = [
        '.showalbum__children img',
        '.showalbum__children-item img',
        '.showalbum__children-image img',
        '.album__main img',
        '.image__img',
        '.showalbum img',
        'main img',
    ]

    try:
        raw = page.evaluate(_COLLECT_YUPOO_VISUAL_ELEMENTS_JS, selectors)
    except Exception as e:
        print(f"[YUPOO VISUAL ELEMENTS COLLECT ERROR] {e}")
        raw = []

    found = []
    for item in raw or []:
        try:
            w = float(item.get("w") or 0)
            h = float(item.get("h") or 0)
            src = str(item.get("src") or "")
            sel = item.get("sel")
            idx = int(item.get("index") or 0)
            selector_rank = int(item.get("selectorRank") or 0)

            low_src = src.lower()
            area = w * h
            score = area + max(0, 100000 - selector_rank * 10000)
            if "/photo/" in low_src or "/photos/" in low_src:
                score += 120000
            if any(ext in low_src for ext in [".jpg", ".jpeg", ".png", ".webp"]):
                score += 30000
            found.append((score, sel, idx))
        except Exception:
            continue

    found.sort(key=lambda x: x[0], reverse=True)
    # Locators are lazy descriptors - building them does not touch the DOM.
    return [page.locator(sel).nth(idx) for _, sel, idx in found]





def _inspect_yupoo_images(page) -> dict:
    """
    Inspect rendered Yupoo images without JavaScript regex literals.
    This avoids Chromium SyntaxError issues and accepts rendered thumbnails.
    """
    js = """
    () => {
      const badTerms = [
        'logo', 'icon', 'sprite', 'favicon', 'avatar', 'placeholder',
        'loading', 'spinner', 'captcha', 'qrcode', 'qr-code',
        'restricted access', 'error 567'
      ];
      const nodes = Array.from(document.querySelectorAll('img'));
      let withSrc = 0;
      let complete = 0;
      let natural = 0;
      let valid = 0;
      const examples = [];

      for (const img of nodes) {
        const sources = [
          img.currentSrc || '',
          img.getAttribute('data-origin') || '',
          img.getAttribute('data-original') || '',
          img.getAttribute('data-large') || '',
          img.getAttribute('data-zoom-image') || '',
          img.getAttribute('data-src') || '',
          img.getAttribute('src') || ''
        ].filter(Boolean);

        let src = '';
        for (const candidate of sources) {
          const s = String(candidate).trim();
          const low = s.toLowerCase();
          if (!s || low.startsWith('data:') || low.startsWith('blob:')) continue;
          if (
            low.startsWith('http://') ||
            low.startsWith('https://') ||
            low.startsWith('//') ||
            low.startsWith('/')
          ) {
            src = s;
            break;
          }
        }

        if (!src) continue;
        withSrc++;

        if (!img.complete) continue;
        complete++;

        const nw = Number(img.naturalWidth || 0);
        const nh = Number(img.naturalHeight || 0);
        if (nw < 100 || nh < 100) continue;
        natural++;

        const joined = (
          src + ' ' +
          (img.getAttribute('alt') || '') + ' ' +
          (img.getAttribute('class') || '')
        ).toLowerCase();

        if (badTerms.some(term => joined.includes(term))) continue;

        const ratio = nw / Math.max(1, nh);
        if (ratio > 10 || ratio < 0.10) continue;

        valid++;
        if (examples.length < 5) {
          examples.push({src, nw, nh});
        }
      }

      return {total: nodes.length, withSrc, complete, natural, valid, examples};
    }
    """
    try:
        result = page.evaluate(js)
        return result if isinstance(result, dict) else {}
    except Exception as e:
        print(f"[YUPOO IMAGE INSPECT JS WARN] {e}")

    # Python/locator fallback: do not let one JS error block the screenshot flow.
    stats = {"total": 0, "withSrc": 0, "complete": 0, "natural": 0, "valid": 0, "examples": []}
    try:
        loc = page.locator("img")
        count = min(loc.count(), 300)
        stats["total"] = count
        for i in range(count):
            try:
                el = loc.nth(i)
                info = el.evaluate("""
                el => ({
                  src: el.currentSrc || el.getAttribute('data-origin') ||
                       el.getAttribute('data-original') || el.getAttribute('data-large') ||
                       el.getAttribute('data-zoom-image') || el.getAttribute('data-src') ||
                       el.getAttribute('src') || '',
                  complete: !!el.complete,
                  nw: Number(el.naturalWidth || 0),
                  nh: Number(el.naturalHeight || 0),
                  alt: el.getAttribute('alt') || '',
                  cls: el.getAttribute('class') || ''
                })
                """)
                src = str(info.get("src") or "").strip()
                low = f"{src} {info.get('alt','')} {info.get('cls','')}".lower()
                if not src or src.lower().startswith(("data:", "blob:")):
                    continue
                stats["withSrc"] += 1
                if not info.get("complete"):
                    continue
                stats["complete"] += 1
                nw = _safe_int(info.get("nw"))
                nh = _safe_int(info.get("nh"))
                if nw < YUPOO_MIN_WIDTH or nh < YUPOO_MIN_HEIGHT:
                    continue
                stats["natural"] += 1
                if any(term in low for term in [
                    "logo", "icon", "sprite", "favicon", "avatar", "placeholder",
                    "loading", "spinner", "captcha", "qrcode", "qr-code",
                    "restricted access", "error 567"
                ]):
                    continue
                ratio = nw / max(1, nh)
                if ratio > 10 or ratio < 0.10:
                    continue
                stats["valid"] += 1
                if len(stats["examples"]) < 5:
                    stats["examples"].append({"src": src, "nw": nw, "nh": nh})
            except Exception:
                continue
    except Exception as e:
        print(f"[YUPOO IMAGE INSPECT LOCATOR WARN] {e}")
    return stats


def wait_yupoo_gallery_ready(page, timeout_ms: int = 30000) -> bool:
    """
    Accept a Yupoo gallery as soon as at least one usable thumbnail is rendered.
    Required: source + complete + naturalWidth/naturalHeight >= 100.
    Display size and original/big image availability are not required.
    """
    deadline = time.time() + max(5, timeout_ms / 1000)
    last_log = 0.0
    scroll_steps = [0.0, 0.30, 0.65, 1.0, 0.0]
    scroll_index = 0

    while time.time() < deadline:
        if is_yupoo_blocked(page):
            print("[YUPOO GALLERY WAIT] page became blocked")
            return False

        stats = _inspect_yupoo_images(page)
        now = time.time()
        if now - last_log >= 3:
            print(
                "[YUPOO GALLERY WAIT] "
                f"total={stats.get('total', 0)} "
                f"src={stats.get('withSrc', 0)} "
                f"complete={stats.get('complete', 0)} "
                f"natural={stats.get('natural', 0)} "
                f"valid={stats.get('valid', 0)}"
            )
            last_log = now

        if int(stats.get("valid", 0)) >= 1:
            page.wait_for_timeout(700)
            confirm = _inspect_yupoo_images(page)
            if int(confirm.get("valid", 0)) >= 1:
                print(
                    "[YUPOO GALLERY READY] "
                    f"valid_images={confirm.get('valid', 0)} "
                    f"examples={confirm.get('examples', [])}"
                )
                return True

        try:
            fraction = scroll_steps[scroll_index % len(scroll_steps)]
            page.evaluate(
                "(fraction) => window.scrollTo(0, Math.max(0, "
                "(document.documentElement.scrollHeight - window.innerHeight) * fraction))",
                fraction
            )
            scroll_index += 1
        except Exception:
            try:
                page.mouse.wheel(0, 900)
            except Exception:
                pass

        page.wait_for_timeout(800)

    stats = _inspect_yupoo_images(page)
    print(
        "[YUPOO GALLERY TIMEOUT] "
        f"total={stats.get('total', 0)} "
        f"src={stats.get('withSrc', 0)} "
        f"complete={stats.get('complete', 0)} "
        f"natural={stats.get('natural', 0)} "
        f"valid={stats.get('valid', 0)} "
        f"examples={stats.get('examples', [])}"
    )
    return False


def validate_product_image_bytes(content: bytes, label: str = "image") -> bool:
    """
    Validate product images while allowing legitimate white-background thumbnails.

    Reject only when the image is tiny, unreadable, almost completely empty, or
    near-uniform without a meaningful foreground object.
    """
    try:
        if not content or len(content) < 1500:
            print(f"[IMAGE VALIDATE FAIL] {label}: empty/too few bytes")
            return False

        img = Image.open(io.BytesIO(content)).convert("RGB")
        w, h = img.size
        if w < YUPOO_MIN_WIDTH or h < YUPOO_MIN_HEIGHT:
            print(f"[IMAGE VALIDATE FAIL] {label}: too small {w}x{h}")
            return False

        sample = img.copy()
        sample.thumbnail((128, 128), Image.LANCZOS)
        sw, sh = sample.size
        pixels = list(sample.getdata())
        if not pixels:
            print(f"[IMAGE VALIDATE FAIL] {label}: no pixels")
            return False

        px = sample.load()
        border = []
        for x in range(sw):
            border.extend((px[x, 0], px[x, sh - 1]))
        for y in range(sh):
            border.extend((px[0, y], px[sw - 1, y]))

        bg = tuple(
            sorted(c[channel] for c in border)[len(border) // 2]
            for channel in range(3)
        )

        foreground = 0
        strong_foreground = 0
        white = 0
        dark = 0
        luminances = []

        for r, g, b in pixels:
            lum = (r * 299 + g * 587 + b * 114) // 1000
            luminances.append(lum)
            if r >= 246 and g >= 246 and b >= 246:
                white += 1
            if r <= 10 and g <= 10 and b <= 10:
                dark += 1

            distance = abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2])
            if distance >= 45:
                foreground += 1
            if distance >= 90:
                strong_foreground += 1

        total = max(1, len(pixels))
        white_ratio = white / total
        dark_ratio = dark / total
        foreground_ratio = foreground / total
        strong_foreground_ratio = strong_foreground / total
        unique = len(set(pixels))
        spread = max(luminances) - min(luminances)

        almost_empty_white = (
            white_ratio >= 0.975
            and foreground_ratio < 0.012
            and strong_foreground_ratio < 0.006
        )
        almost_empty_dark = dark_ratio >= 0.975 and foreground_ratio < 0.012
        near_uniform = unique < 18 and spread < 14 and foreground_ratio < 0.018

        if almost_empty_white:
            print(
                f"[IMAGE VALIDATE FAIL] {label}: empty white image "
                f"white={white_ratio:.3f} foreground={foreground_ratio:.3f}"
            )
            return False
        if almost_empty_dark:
            print(
                f"[IMAGE VALIDATE FAIL] {label}: empty dark image "
                f"dark={dark_ratio:.3f} foreground={foreground_ratio:.3f}"
            )
            return False
        if near_uniform:
            print(
                f"[IMAGE VALIDATE FAIL] {label}: near-uniform "
                f"unique={unique} spread={spread} foreground={foreground_ratio:.3f}"
            )
            return False

        print(
            f"[IMAGE VALIDATE OK] {label}: {w}x{h} "
            f"white={white_ratio:.3f} foreground={foreground_ratio:.3f} "
            f"unique={unique} spread={spread}"
        )
        return True

    except Exception as e:
        print(f"[IMAGE VALIDATE FAIL] {label}: {e}")
        return False

def collect_yupoo_gallery_records(page, base_url: str):
    """
    Collect rendered Yupoo album images in DOM/gallery order.
    Each record keeps its img index so we can screenshot exactly that element later.
    """
    try:
        raw = page.evaluate("""
        () => {
          const imgs = Array.from(document.querySelectorAll('img'));
          const out = [];
          imgs.forEach((img, index) => {
            const r = img.getBoundingClientRect();
            const parentText = ((img.closest('.showalbum__children-item, .showalbum__children, li, article, figure, div') || img.parentElement)?.innerText || '').slice(0, 240);
            const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
            const srcsetUrls = srcset.split(',').map(x => x.trim().split(' ')[0]).filter(Boolean);
            const urls = [
              img.getAttribute('data-origin'),
              img.getAttribute('data-original'),
              img.getAttribute('data-large'),
              img.getAttribute('data-zoom-image'),
              img.getAttribute('data-src'),
              img.currentSrc,
              img.getAttribute('src'),
              ...srcsetUrls.reverse()
            ].filter(Boolean);
            out.push({
              index,
              urls,
              naturalWidth: img.naturalWidth || 0,
              naturalHeight: img.naturalHeight || 0,
              displayWidth: r.width || 0,
              displayHeight: r.height || 0,
              x: r.x || 0,
              y: r.y || 0,
              alt: img.getAttribute('alt') || '',
              cls: img.getAttribute('class') || '',
              parentText
            });
          });
          return out;
        }
        """)
    except Exception as e:
        print(f"[YUPOO GALLERY COLLECT ERROR] {e}")
        return []

    records, seen = [], set()
    for item in raw:
        urls = []
        for u in item.get("urls") or []:
            u = abs_url(base_url, u)
            if u and u.startswith("http") and u not in urls:
                urls.append(u)
        if not urls:
            continue

        nw = _safe_int(item.get("naturalWidth"))
        nh = _safe_int(item.get("naturalHeight"))
        dw = float(item.get("displayWidth") or 0)
        dh = float(item.get("displayHeight") or 0)
        joined = (" ".join(urls) + " " + str(item.get("alt") or "") + " " +
                  str(item.get("cls") or "") + " " + str(item.get("parentText") or "")).lower()

        if nw < YUPOO_MIN_WIDTH or nh < YUPOO_MIN_HEIGHT:
            continue
        if any(t in joined for t in [
            "logo", "icon", "sprite", "favicon", "avatar", "placeholder", "loading",
            "spinner", "captcha", "restricted access", "qr code", "qrcode"
        ]):
            continue

        key = urls[0]
        if key in seen:
            continue
        seen.add(key)

        # Gallery/full-product base score. Keep DOM order as a strong tie-breaker.
        order = len(records)
        score = 200 - min(order, 100)
        score += min(nw * nh / 10000, 300)
        ratio = nw / max(1, nh)
        if 0.55 <= ratio <= 1.65:
            score += 55
        if any(k in joined for k in ["detail", "close", "zipper", "logo", "size", "measure"]):
            score -= 80

        records.append({
            "dom_index": int(item.get("index") or 0),
            "urls": urls,
            "src": urls[0],
            "natural_width": nw,
            "natural_height": nh,
            "display_width": dw,
            "display_height": dh,
            "x": float(item.get("x") or 0),
            "y": float(item.get("y") or 0),
            "order": order,
            "text": joined,
            "base_score": score,
        })

    print(f"[YUPOO GALLERY RECORDS] {len(records)}")
    return records


def _yupoo_image_url_variants(img_url: str):
    """Return the same Yupoo asset from highest to lowest quality when possible."""
    url = str(img_url or "").strip()
    if not url:
        return []

    variants = []
    def add(u):
        if u and u not in variants:
            variants.append(u)

    # Yupoo commonly exposes /big.*, /medium.* and /small.* for one asset.
    # Prefer the highest-quality representation first, but always retain the
    # exact DOM URL because some sellers expose only one size/extension.
    m = re.search(r"/(big|medium|small)\.(jpe?g|png|webp)(?:\?.*)?$", url, re.I)
    if m:
        suffix = m.group(2)
        query = ""
        if "?" in url:
            query = "?" + url.split("?", 1)[1]
        base = re.sub(r"/(big|medium|small)\.(jpe?g|png|webp)(?:\?.*)?$", "", url, flags=re.I)
        for size in ("big", "medium", "small"):
            add(f"{base}/{size}.{suffix}{query}")
    else:
        add(url)

    add(url)
    return variants


def fetch_image_bytes_with_browser_context(context, img_url: str, referer_url: str):
    """
    Fetch Yupoo image bytes with browser cookies.

    V6.8 resilience:
    - tries big/medium/small variants;
    - retries transient CDN/DNS failures;
    - falls back to requests.get when Playwright APIRequestContext fails;
    - keeps image validation before the selector sees the bytes.

    If every network fetch fails, select_and_save_yupoo_hero() can still use
    the already-rendered DOM image through a full-element screenshot fallback.
    """
    headers = {
        "Referer": referer_url,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }

    variants = _yupoo_image_url_variants(img_url)
    last_error = None

    for candidate_url in variants:
        for attempt in range(1, 3):
            try:
                resp = context.request.get(
                    candidate_url,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT * 1000,
                )
                body = resp.body()
                ctype = (resp.headers.get("content-type") or "").lower()

                if resp.status == 200 and "text/html" not in ctype and len(body) >= 1200:
                    if not is_lock_placeholder_image(body) and validate_product_image_bytes(
                        body, "yupoo-candidate"
                    ):
                        if candidate_url != img_url:
                            print(f"[YUPOO FETCH VARIANT OK] {candidate_url[:160]}")
                        return body

                print(
                    f"[YUPOO FETCH HTTP MISS] attempt={attempt} status={resp.status} "
                    f"ctype={ctype} bytes={len(body)} url={candidate_url[:150]}"
                )
            except Exception as e:
                last_error = e
                print(
                    f"[YUPOO FETCH WARN] attempt={attempt} "
                    f"{candidate_url[:160]} -> {e}"
                )

            if attempt == 1:
                time.sleep(0.35)

        # Plain requests is useful when APIRequestContext has a transient resolver
        # failure but the OS resolver still works. It is intentionally secondary.
        try:
            r = requests.get(
                candidate_url,
                headers={**HEADERS, **headers},
                timeout=REQUEST_TIMEOUT,
            )
            ctype = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200 and "text/html" not in ctype and len(r.content) >= 1200:
                if not is_lock_placeholder_image(r.content) and validate_product_image_bytes(
                    r.content, "yupoo-requests-candidate"
                ):
                    print(f"[YUPOO REQUESTS FALLBACK OK] {candidate_url[:160]}")
                    return r.content
        except Exception as e:
            last_error = e
            print(f"[YUPOO REQUESTS FALLBACK WARN] {candidate_url[:160]} -> {e}")

    if last_error:
        print(f"[YUPOO FETCH ALL NETWORK METHODS FAILED] {img_url[:160]} -> {last_error}")
    return None

def _image_gray_signature(content: bytes, size=(24, 24)):
    try:
        img = Image.open(io.BytesIO(content)).convert("L")
        img.thumbnail((256, 256))
        # Fit onto white canvas to preserve silhouette/aspect ratio.
        canvas = Image.new("L", (256, 256), 255)
        x = (256 - img.width) // 2
        y = (256 - img.height) // 2
        canvas.paste(img, (x, y))
        small = canvas.resize(size, Image.LANCZOS)
        vals = list(small.getdata())
        mean = sum(vals) / len(vals)
        return tuple(1 if v < mean else 0 for v in vals)
    except Exception:
        return None


def _signature_similarity(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    same = sum(1 for x, y in zip(a, b) if x == y)
    return same / len(a)


def analyze_yupoo_product_composition(content: bytes) -> dict:
    """
    Analyze whether an image shows a complete product or only a close-up/detail.

    Important: this function NEVER crops the image. It only ranks candidates.
    A useful supplier-check image normally has a visible background margin around
    the product. Detail shots usually fill almost the entire frame or touch many edges.
    """
    result = {
        "ok": False,
        "foreground_ratio": 0.0,
        "bbox_ratio": 1.0,
        "bbox_width_ratio": 1.0,
        "bbox_height_ratio": 1.0,
        "edge_touch_count": 4,
        "centered": False,
        "likely_full_product": False,
        "likely_detail": True,
        "large_regions": 0,
    }
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img.thumbnail((160, 160), Image.LANCZOS)
        w, h = img.size
        if w < 40 or h < 40:
            return result

        pix = img.load()
        border = []
        for x in range(w):
            border.extend((pix[x, 0], pix[x, h - 1]))
        for y in range(h):
            border.extend((pix[0, y], pix[w - 1, y]))

        bg = tuple(
            sorted(c[channel] for c in border)[len(border) // 2]
            for channel in range(3)
        )

        mask = [[False] * w for _ in range(h)]
        fg_points = []
        for y in range(h):
            for x in range(w):
                r, g, b = pix[x, y]
                distance = abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2])
                # Slightly tolerant so white-background products remain visible.
                if distance >= 48:
                    mask[y][x] = True
                    fg_points.append((x, y))

        total = max(1, w * h)
        fg_ratio = len(fg_points) / total
        if not fg_points or fg_ratio < 0.008:
            result.update({"ok": True, "foreground_ratio": fg_ratio})
            return result

        minx = min(x for x, _ in fg_points)
        maxx = max(x for x, _ in fg_points)
        miny = min(y for _, y in fg_points)
        maxy = max(y for _, y in fg_points)
        bw = maxx - minx + 1
        bh = maxy - miny + 1
        bbox_ratio = (bw * bh) / total
        bw_ratio = bw / max(1, w)
        bh_ratio = bh / max(1, h)

        margin_x = max(2, int(w * 0.035))
        margin_y = max(2, int(h * 0.035))
        touches = sum([
            minx <= margin_x,
            maxx >= w - 1 - margin_x,
            miny <= margin_y,
            maxy >= h - 1 - margin_y,
        ])

        cx = (minx + maxx) / 2
        cy = (miny + maxy) / 2
        centered = abs(cx - w / 2) <= w * 0.22 and abs(cy - h / 2) <= h * 0.22

        # Count only substantial separated regions. Tiny texture, water droplets,
        # stitching and logos must not be interpreted as multiple products.
        seen = [[False] * w for _ in range(h)]
        large_regions = 0
        min_component_area = max(40, int(total * 0.028))
        for y in range(h):
            for x in range(w):
                if not mask[y][x] or seen[y][x]:
                    continue
                stack = [(x, y)]
                seen[y][x] = True
                area = 0
                cminx = cmaxx = x
                cminy = cmaxy = y
                while stack:
                    px_, py_ = stack.pop()
                    area += 1
                    cminx = min(cminx, px_); cmaxx = max(cmaxx, px_)
                    cminy = min(cminy, py_); cmaxy = max(cmaxy, py_)
                    for nx, ny in ((px_-1, py_), (px_+1, py_), (px_, py_-1), (px_, py_+1)):
                        if 0 <= nx < w and 0 <= ny < h and mask[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = True
                            stack.append((nx, ny))
                cbw = cmaxx - cminx + 1
                cbh = cmaxy - cminy + 1
                if area >= min_component_area and cbw >= w * 0.10 and cbh >= h * 0.10:
                    large_regions += 1

                # Complete-product images usually leave margin and do not fill every edge.
        # Require multiple strong signals before classifying an image as a detail shot.
        likely_detail = (
            (
                touches >= 3
                and bbox_ratio >= 0.92
            )
            or (
                fg_ratio >= 0.90
                and bbox_ratio >= 0.92
            )
            or (
                bw_ratio >= 0.98
                and bh_ratio >= 0.88
            )
            or (
                bh_ratio >= 0.98
                and bw_ratio >= 0.88
            )
        )

        # Determine full-product independently so one false detail detection
        # does not eliminate every candidate.
        likely_full = (
            0.03 <= fg_ratio <= 0.90
            and 0.12 <= bbox_ratio <= 0.92
            and touches <= 2
            and (centered or large_regions >= 1)
        )

        result.update({
            "ok": True,
            "foreground_ratio": fg_ratio,
            "bbox_ratio": bbox_ratio,
            "bbox_width_ratio": bw_ratio,
            "bbox_height_ratio": bh_ratio,
            "edge_touch_count": int(touches),
            "centered": bool(centered),
            "likely_full_product": bool(likely_full),
            "likely_detail": bool(likely_detail),
            "large_regions": int(min(large_regions, 12)),
        })
        return result
    except Exception as e:
        print(f"[YUPOO COMPOSITION WARN] {e}")
        return result


def compose_variant_grid(contents, output_path: Path) -> bool:
    """Create a clean 2–6 image product grid with white background."""
    try:
        imgs = []
        for content in contents[:6]:
            img = Image.open(io.BytesIO(content)).convert("RGB")
            imgs.append(img)
        if len(imgs) < 2:
            return False

        n = len(imgs)
        cols = 2 if n <= 4 else 3
        rows = (n + cols - 1) // cols
        cell = 420
        margin = 18
        canvas = Image.new("RGB", (cols*cell + (cols+1)*margin, rows*cell + (rows+1)*margin), "white")

        for i, img in enumerate(imgs):
            img.thumbnail((cell-30, cell-30), Image.LANCZOS)
            col, row = i % cols, i // cols
            x0 = margin + col*cell + (cell-img.width)//2
            y0 = margin + row*cell + (cell-img.height)//2
            canvas.paste(img, (x0, y0))

        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=88, optimize=False, progressive=False, subsampling=0)
        raw = buf.getvalue()
        if not validate_product_image_bytes(raw, "yupoo-variant-grid"):
            return False
        return normalize_and_save_yupoo_img(raw, output_path)
    except Exception as e:
        print(f"[YUPOO GRID ERROR] {e}")
        return False


def save_yupoo_image_from_open_page(page, context, url: str, filename: str) -> bool:
    """Select an intact supplier-check image from the CURRENT verified Yupoo page."""
    try:
        if is_yupoo_blocked(page):
            print("[YUPOO CURRENT PAGE BLOCKED] refuse image/screenshot")
            return False
        gallery_ready = wait_yupoo_gallery_ready(page, 30000)
        if not gallery_ready:
            print("[YUPOO CURRENT PAGE] gallery not confirmed; trying thumbnail element fallback")
            if save_yupoo_element_screenshot(page, filename):
                print("[YUPOO CURRENT PAGE RESULT] ok=True reason=thumbnail_element_fallback")
                return True
            print("[YUPOO CURRENT PAGE] no usable thumbnail element found")
            return False
        lazy_scroll(page)
        page.wait_for_timeout(900)
        ok, reason = select_and_save_yupoo_hero(page, context, url, filename)
        print(f"[YUPOO CURRENT PAGE RESULT] ok={ok} reason={reason}")
        return ok
    except Exception as e:
        print(f"[YUPOO CURRENT PAGE SAVE ERROR] {url} -> {e}")
        return False

def try_fill_password(page, password: str) -> bool:
    print(f"[PASSWORD DEBUG] password={password!r}")
    if not password:
        return False

    try:
        pw = page.locator('input[type="password"]').first

        count = pw.count()
        print(f"[PASSWORD DEBUG] password input count={count}")
        if count == 0:
                return False
        
        pw.fill(password)
        print("[PASSWORD DEBUG] filled")
        page.wait_for_timeout(300)
        pw.press("Enter")
        print("[PASSWORD DEBUG] pressed Enter")

        page.wait_for_timeout(2500)

        if not is_page_locked(page):
            print("[PASSWORD OK] auto-fill success")
            return True

        buttons = [
            'button:has-text("Enter")',
            'button:has-text("Submit")',
            'button:has-text("确认")',
            'button:has-text("确定")',
            'button',
            'input[type="submit"]',
        ]

        for sel in buttons:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=1500)
                    page.wait_for_timeout(2500)
                    if not is_page_locked(page):
                        print(f"[PASSWORD OK] clicked {sel}")
                        return True
            except Exception:
                continue

    except Exception as e:
        print(f"[PASSWORD FILL ERROR] {e}")

    return False


# ================= SHEET READERS =================
def get_sheet_rows(range_a1="A:I"):
    service = get_sheets()
    range_name = f"'{GOOGLE_SHEET_NAME}'!{range_a1}" if GOOGLE_SHEET_NAME else range_a1
    res = service.spreadsheets().values().get(
        spreadsheetId=GOOGLE_SHEET_ID,
        range=range_name
    ).execute()
    return res.get("values", [])


def get_link_jobs():
    rows = get_sheet_rows("A:I")
    jobs = []
    seen = set()

    for i, row in enumerate(rows, start=1):
        link1 = row[1].strip() if len(row) > 1 and row[1] else ""
        password = row[3].strip() if len(row) > 3 and row[3] else ""
        link2 = row[6].strip() if len(row) > 6 and row[6] else ""

        if link1.startswith("http"):
            key = ("B", link1)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link1,
                    "password": password,
                    "row": i,
                    "source": "B"
                })

        if link2.startswith("http"):
            key = ("G", link2)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link2,
                    "password": password,
                    "row": i,
                    "source": "G"
                })

    print(f"[JOBS FOUND] {len(jobs)}")
    return jobs


def get_first_yupoo_job():
    jobs = get_link_jobs()
    for job in jobs:
        if is_yupoo(job["url"]):
            return job
    return None


def get_failed_jobs():
    rows = get_sheet_rows("A:I")
    jobs = []
    seen = set()

    for i, row in enumerate(rows, start=1):
        link1 = row[1].strip() if len(row) > 1 and row[1] else ""
        password = row[3].strip() if len(row) > 3 and row[3] else ""
        status_b = row[5].strip() if len(row) > 5 and row[5] else ""  # F
        link2 = row[6].strip() if len(row) > 6 and row[6] else ""
        status_g = row[8].strip() if len(row) > 8 and row[8] else ""  # I

        is_fail_b = "thiếu ảnh" in status_b.lower()
        is_fail_g = "thiếu ảnh" in status_g.lower()

        if link1.startswith("http") and is_fail_b:
            key = ("B", link1, i)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link1,
                    "password": password,
                    "row": i,
                    "source": "B"
                })

        if link2.startswith("http") and is_fail_g:
            key = ("G", link2, i)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link2,
                    "password": password,
                    "row": i,
                    "source": "G"
                })

    print(f"[FAILED JOBS FOUND] {len(jobs)}")
    return jobs


def get_link_jobs_by_rows(target_rows):
    rows = get_sheet_rows("A:I")
    jobs = []
    seen = set()
    target_rows = set(int(x) for x in target_rows)

    for i, row in enumerate(rows, start=1):
        if i not in target_rows:
            continue

        link1 = row[1].strip() if len(row) > 1 and row[1] else ""
        password = row[3].strip() if len(row) > 3 and row[3] else ""
        link2 = row[6].strip() if len(row) > 6 and row[6] else ""

        if link1.startswith("http"):
            key = ("B", link1, i)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link1,
                    "password": password,
                    "row": i,
                    "source": "B"
                })

        if link2.startswith("http"):
            key = ("G", link2, i)
            if key not in seen:
                seen.add(key)
                jobs.append({
                    "url": link2,
                    "password": password,
                    "row": i,
                    "source": "G"
                })

    print(f"[JOBS BY ROWS FOUND] {len(jobs)} | rows={sorted(target_rows)}")
    return jobs


# ================= MANUAL LOGIN =================
def manual_login_first_sheet_link() -> bool:
    try:
        job = get_first_yupoo_job()
        if not job:
            print("[MANUAL LOGIN] Không tìm thấy link Yupoo nào trong sheet")
            return False

        test_url = job["url"]
        backup_password = (job.get("password") or "").strip()
        filename = f"{parse_yupoo_key(test_url)}.jpg"

        print("\n" + "=" * 60)
        print("MANUAL LOGIN MODE")
        print(f"Opening first sheet link: {test_url}")
        print(f"Backup password: {backup_password or '(blank)'}")
        print("Nếu chưa unlock được, hãy nhập tay trên browser.")
        print("Sau khi ảnh hiện, chương trình sẽ lấy ảnh ngay trong cửa sổ này.")
        print("=" * 60 + "\n")

        p, context = open_persistent_context(headless=False)
        page = context.new_page()
        page.set_default_timeout(15000)

        page.goto(test_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)

        if is_page_locked(page) and backup_password:
            print("[MANUAL LOGIN] Trying backup password from column D...")
            try_fill_password(page, backup_password)
            page.wait_for_timeout(2500)

        start = time.time()
        while is_yupoo_blocked(page):
            elapsed = int(time.time() - start)
            state = "restricted 567" if is_yupoo_restricted_page(page) else "password locked"
            print(f"[MANUAL LOGIN] Page still blocked ({state})... ({elapsed}s)")
            ans = input("Verify/nhập password trên browser. Khi ảnh hiện rồi nhấn ENTER, hoặc gõ q để thoát: ").strip().lower()
            if ans == "q":
                context.close(); p.stop()
                return False

            page.wait_for_timeout(1200)
            if time.time() - start > MANUAL_LOGIN_TIMEOUT_SEC:
                print("[MANUAL LOGIN] Timeout")
                context.close(); p.stop()
                return False

        save_debug_page(page, "manual_login_after.png")
        ok = save_yupoo_image_from_open_page(page, context, test_url, filename)

        if ok:
            mark_profile_saved()
            mark_domain_unlocked(test_url)
            remember_image_cache(test_url, filename)
            print("[MANUAL LOGIN] Album unlock + image saved successfully.")
        else:
            print("[MANUAL LOGIN] Page opened but no valid product image was saved; domain is NOT marked unlocked.")

        context.close(); p.stop()
        return ok

    except Exception as e:
        print(f"[MANUAL LOGIN ERROR] {e}")
        return False


def manual_login_row(row_number: int) -> bool:
    """Manual verify one Yupoo row and save its image in the same verified browser."""
    try:
        jobs = get_link_jobs_by_rows([row_number])
        yupoo_jobs = [j for j in jobs if is_yupoo(j.get("url", ""))]

        if not yupoo_jobs:
            print(f"[MANUAL LOGIN ROW] No Yupoo link found at row {row_number}")
            return False

        yupoo_jobs.sort(key=lambda j: 0 if (j.get("password") or "").strip() else 1)
        job = yupoo_jobs[0]

        test_url = job["url"]
        backup_password = (job.get("password") or "").strip()
        domain = get_yupoo_domain(test_url)
        filename = f"{parse_yupoo_key(test_url)}.jpg"

        print("\n" + "=" * 60)
        print("MANUAL LOGIN ROW MODE")
        print(f"Row: {row_number}")
        print(f"Opening link: {test_url}")
        print(f"Domain: {domain}")
        print(f"Backup password: {backup_password or '(blank)'}")
        print("Verify/password trên browser. Khi ảnh hiện, quay lại nhấn ENTER.")
        print("Ảnh sẽ được lấy ngay trong cửa sổ đã verify, không mở lại headless.")
        print("=" * 60 + "\n")

        p, context = open_persistent_context(headless=False)
        page = context.new_page()
        page.set_default_timeout(15000)

        page.goto(test_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)

        if is_page_locked(page) and backup_password:
            print("[MANUAL LOGIN ROW] Trying password from column D...")
            try_fill_password(page, backup_password)
            page.wait_for_timeout(2500)

        start = time.time()
        while is_yupoo_blocked(page):
            elapsed = int(time.time() - start)
            state = "restricted 567" if is_yupoo_restricted_page(page) else "password locked"
            print(f"[MANUAL LOGIN ROW] Page still blocked ({state})... ({elapsed}s) | row={row_number}")
            ans = input("Verify/nhập password trên browser. Khi ảnh hiện rồi nhấn ENTER, hoặc gõ q để thoát: ").strip().lower()
            if ans == "q":
                context.close(); p.stop()
                return False
            page.wait_for_timeout(1200)
            if time.time() - start > MANUAL_LOGIN_TIMEOUT_SEC:
                print("[MANUAL LOGIN ROW] Timeout")
                context.close(); p.stop()
                return False

        save_debug_page(page, f"manual_login_row_{row_number}.png")
        ok = save_yupoo_image_from_open_page(page, context, test_url, filename)

        if ok:
            mark_profile_saved()
            mark_domain_unlocked(test_url)
            remember_image_cache(test_url, filename)
            print(f"[MANUAL LOGIN ROW] Image saved. Profile/domain unlocked: {domain}")
        else:
            print(f"[MANUAL LOGIN ROW] No valid product image saved. Domain NOT marked unlocked: {domain}")

        context.close(); p.stop()
        return ok

    except Exception as e:
        print(f"[MANUAL LOGIN ROW ERROR] row={row_number} -> {e}")
        return False


def manual_login_rows(row_numbers) -> dict:
    """Manual verify nhiều dòng Yupoo, chạy tuần tự để tránh crash browser."""
    results = []

    normalized_rows = []
    for r in row_numbers:
        try:
            r = int(r)
            if r >= 2 and r not in normalized_rows:
                normalized_rows.append(r)
        except Exception:
            continue

    # Ưu tiên dòng Yupoo có password trước để unlock domain trước.
    try:
        jobs = get_link_jobs_by_rows(normalized_rows)
        row_has_password = {}
        for job in jobs:
            if is_yupoo(job.get("url", "")):
                row = int(job.get("row", 0))
                if (job.get("password") or "").strip():
                    row_has_password[row] = True
                else:
                    row_has_password.setdefault(row, False)
        normalized_rows.sort(key=lambda r: (0 if row_has_password.get(r) else 1, r))
    except Exception as e:
        print(f"[MANUAL LOGIN ROWS ORDER WARN] {e}")

    for row in normalized_rows:
        try:
            # Nếu dòng có Yupoo cùng domain đã unlock, vẫn mở khi user gọi manual để user có thể kiểm tra,
            # nhưng function sẽ tự thoát nhanh nếu page không locked.
            ok = manual_login_row(row)
            results.append({"row": row, "ok": ok})
        except Exception as e:
            print(f"[MANUAL LOGIN ROWS ERROR] row={row} -> {e}")
            results.append({"row": row, "ok": False, "error": str(e)})

    return {
        "ok": all(item.get("ok") for item in results) if results else False,
        "total": len(results),
        "results": results,
    }


# ================= IMAGE EXTRACTION =================
def collect_img_elements(page):
    selectors = [
        'img[src*="/photo/"]',
        'img[data-src*="/photo/"]',
        '.showalbum__children img',
        '.album__main img',
        '.image__img',
        'img'
    ]
    els = []
    seen = set()

    for sel in selectors:
        try:
            loc = page.locator(sel)
            count = min(loc.count(), 20)
            for i in range(count):
                try:
                    el = loc.nth(i)
                    box = el.bounding_box()
                    if not box:
                        continue
                    area = box["width"] * box["height"]
                    if area < 30000:
                        continue
                    src = el.get_attribute("src") or el.get_attribute("data-src") or ""
                    key = (round(box["width"]), round(box["height"]), src[:120])
                    if key in seen:
                        continue
                    seen.add(key)
                    els.append((area, el))
                except Exception:
                    continue
        except Exception:
            continue

    els.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in els]


def download_image_url(img_url: str, referer_url: str, filename: str) -> bool:
    try:
        print(f"[TRY DOWNLOAD] {img_url}")
        r = requests.get(
            img_url,
            headers={**HEADERS, "Referer": referer_url},
            timeout=REQUEST_TIMEOUT
        )
        ctype = (r.headers.get("Content-Type") or "").lower()

        if r.status_code != 200:
            print(f"[DOWNLOAD FAIL] HTTP {r.status_code}")
            return False
        if "text/html" in ctype:
            print("[DOWNLOAD FAIL] got html")
            return False
        if is_lock_placeholder_image(r.content):
            print("[DOWNLOAD FAIL] placeholder/locked")
            return False

        path = TEMP_DIR / filename
        if not normalize_and_save_img(r.content, path):
            return False

        return upload_drive(path, filename)

    except Exception as e:
        print(f"[download_image_url ERROR] {e}")
        return False


def screenshot_best_element(page, filename: str) -> bool:
    try:
        if is_yupoo_blocked(page):
            print("[ELEMENT SCREENSHOT SKIP] Yupoo page is locked/restricted")
            return False

        elements = collect_img_elements(page)
        for idx, el in enumerate(elements[:8], start=1):
            try:
                path = TEMP_DIR / filename
                el.screenshot(path=str(path))
                if not path.exists() or path.stat().st_size <= 15000:
                    continue

                with open(path, "rb") as f:
                    content = f.read()

                if not normalize_and_save_img(content, path):
                    continue

                print(f"[ELEMENT SCREENSHOT OK] #{idx} -> {filename}")
                return upload_drive(path, filename)
            except Exception:
                continue
    except Exception as e:
        print(f"[ELEMENT SCREENSHOT ERROR] {e}")
    return False


def screenshot_page_fallback(page, filename: str) -> bool:
    try:
        if is_yupoo_blocked(page):
            print("[PAGE SCREENSHOT SKIP] Yupoo page is locked/restricted")
            return False

        path = TEMP_DIR / filename
        page.screenshot(path=str(path), full_page=False)

        with open(path, "rb") as f:
            content = f.read()

        if not normalize_and_save_img(content, path):
            return False

        print(f"[PAGE SCREENSHOT OK] {filename}")
        return upload_drive(path, filename)
    except Exception as e:
        print(f"[PAGE SCREENSHOT FAIL] {e}")
        return False


# ================= STORE / PAGE THUMBNAIL (IMAGE-FIRST + MANUAL SAFE) =================
def store_page_blocked_strict(page) -> bool:
    """
    Strict block detector.
    IMPORTANT: Do NOT treat normal header words like Login / Sign in as blocked.
    Only return True for actual verification/captcha/access-denied pages.
    """
    try:
        html = page.content().lower()
        blocked_terms = [
            "checking your browser",
            "verify you are human",
            "verify that you are human",
            "cf-challenge",
            "cloudflare ray id",
            "attention required",
            "access denied",
            "captcha",
            "hcaptcha",
            "recaptcha",
            "are you a human",
            "bot detection",
            "unusual traffic",
        ]
        return any(t in html for t in blocked_terms)
    except Exception:
        return False


def _image_src_from_element(el) -> str:
    attrs = [
        "src", "data-src", "data-original", "data-lazy", "data-large_image",
        "data-zoom-image", "data-o_src", "srcset", "data-srcset"
    ]
    for a in attrs:
        try:
            v = el.get_attribute(a)
            if v:
                if a in ("srcset", "data-srcset"):
                    parts = [x.strip().split(" ")[0] for x in v.split(",") if x.strip()]
                    if parts:
                        return parts[-1]
                return v
        except Exception:
            continue
    return ""



def find_best_visual_element(page, mode: str = "store"):
    """
    Find the best visible image element.
    STORE mode is intentionally strict: only product gallery / product image selectors,
    never broad page images. This prevents capturing hero/banner sections like NEW HEAT.
    ARTICLE/PAGE mode is broader for editorial pages and manual fallback.
    """
    if mode == "store":
        selectors = [
            ".woocommerce-product-gallery__image:first-child img",
            ".woocommerce-product-gallery__wrapper .woocommerce-product-gallery__image:first-child img",
            ".woocommerce-product-gallery img.wp-post-image",
            ".woocommerce-product-gallery .wp-post-image",
            ".woocommerce-product-gallery__wrapper img",
            ".woocommerce-product-gallery__image img",
            ".woocommerce-product-gallery img",
            ".flex-control-thumbs img",
            ".product .wp-post-image",
            ".product img.wp-post-image",
            "img.wp-post-image",
            ".product-gallery img",
            ".product-images img",
            ".product__media img",
            ".product-media img",
            ".ProductImages img",
            ".product-image img",
            "img.zoomImg",
        ]
    else:
        selectors = [
            "article img",
            ".entry-content img",
            ".post-content img",
            ".article-content img",
            ".wp-block-image img",
            ".featured-image img",
            ".post-thumbnail img",
            "main img",
            "img",
        ]

    best = None
    best_score = 0

    for sel in selectors:
        try:
            loc = page.locator(sel)
            try:
                count = min(loc.count(), 80)
            except Exception:
                count = 0
            if count <= 0:
                continue

            for i in range(count):
                try:
                    el = loc.nth(i)
                    box = el.bounding_box()
                    if not box:
                        continue

                    w = float(box.get("width") or 0)
                    h = float(box.get("height") or 0)
                    if w < 180 or h < 160:
                        continue

                    src = _image_src_from_element(el) or ""
                    low_src = src.lower()
                    if src and is_bad_image_src(src):
                        continue

                    alt = ""
                    cls = ""
                    try:
                        alt = (el.get_attribute("alt") or "").lower()
                        cls = (el.get_attribute("class") or "").lower()
                    except Exception:
                        pass
                    joined = f"{low_src} {alt} {cls}"

                    hard_bad_terms = [
                        "logo", "favicon", "sprite", "icon", "avatar", "placeholder",
                        "loading", "spinner", "payment", "paypal", "visa", "mastercard",
                        "reviews", "star", "trust", "badge", "captcha"
                    ]
                    if any(t in joined for t in hard_bad_terms):
                        continue

                    # In store mode, never accept hero/banner/slider images.
                    if mode == "store" and any(t in joined for t in ["banner", "hero", "slider", "carousel", "new-heat", "new heat"]):
                        continue

                    area = w * h
                    score = area

                    if mode == "store":
                        if any(t in sel for t in [
                            "woocommerce-product-gallery", "wp-post-image", "flex-control-thumbs",
                            "product-gallery", "product-images", "product__media", "product-media",
                            "product-image", "zoomImg"
                        ]):
                            score += 300000
                    else:
                        if sel != "img":
                            score += 80000

                    if any(k in joined for k in ["product", "upload", "wp-content", "cdn", "nike", "jordan", "shoe", "sneaker", "dunk", "air-"]):
                        score += 60000
                    if w >= 300 and h >= 250:
                        score += 30000

                    y = float(box.get("y") or 0)
                    if y < 1200:
                        score += 10000

                    if score > best_score:
                        best_score = score
                        best = el
                except Exception:
                    continue
        except Exception:
            continue

    return best

def screenshot_element_blob_safe(el, filename: str, label: str) -> bool:
    try:
        path = TEMP_DIR / filename
        el.screenshot(path=str(path))

        with open(path, "rb") as f:
            content = f.read()

        if not normalize_and_save_img(content, path):
            return False

        print(f"[{label} SCREENSHOT OK] {filename}")
        return upload_drive(path, filename)
    except Exception as e:
        print(f"[{label} SCREENSHOT ERROR] {e}")
        return False



def collect_store_product_image_urls(page, base_url: str):
    """
    Collect real WooCommerce/store product gallery image URLs.
    This avoids screenshotting hero/banner sections.
    """
    try:
        js = """
        () => {
          const selectors = [
            '.woocommerce-product-gallery__image a',
            '.woocommerce-product-gallery__image img',
            '.woocommerce-product-gallery__wrapper a',
            '.woocommerce-product-gallery__wrapper img',
            '.flex-control-thumbs img',
            '.product .wp-post-image',
            '.product img.wp-post-image',
            'img.wp-post-image'
          ];
          const out = [];
          const add = (value, score, source, w, h) => {
            if (!value) return;
            out.push({src: value, score: score, source: source, width: w || 0, height: h || 0});
          };
          for (const sel of selectors) {
            const nodes = Array.from(document.querySelectorAll(sel));
            for (const el of nodes) {
              const w = el.naturalWidth || el.width || el.clientWidth || 0;
              const h = el.naturalHeight || el.height || el.clientHeight || 0;
              add(el.getAttribute('data-large_image'), 1200, sel + ':data-large_image', w, h);
              add(el.getAttribute('data-o_src'), 1100, sel + ':data-o_src', w, h);
              add(el.getAttribute('data-zoom-image'), 1050, sel + ':data-zoom-image', w, h);
              add(el.getAttribute('href'), 1000, sel + ':href', w, h);
              add(el.getAttribute('data-src'), 900, sel + ':data-src', w, h);
              add(el.getAttribute('data-original'), 850, sel + ':data-original', w, h);
              add(el.currentSrc, 780, sel + ':currentSrc', w, h);
              add(el.getAttribute('src'), 760, sel + ':src', w, h);
              const srcset = el.getAttribute('srcset') || el.getAttribute('data-srcset') || '';
              if (srcset) {
                const parts = srcset.split(',').map(x => x.trim()).filter(Boolean);
                if (parts.length) {
                  const lastParts = parts[parts.length - 1].trim().split(' ').filter(Boolean);
                  const last = lastParts.length ? lastParts[0] : '';
                  add(last, 950, sel + ':srcset-last', w, h);
                }
              }
            }
          }
          return out;
        }
        """
        raw = page.evaluate(js)
    except Exception as e:
        print(f"[STORE URL COLLECT ERROR] {e}")
        raw = []

    seen = set()
    candidates = []
    for item in raw:
        src = abs_url(base_url, item.get("src") or "")
        if not src or not src.startswith("http"):
            continue
        low = src.lower()
        if is_bad_image_src(src):
            continue
        bad_terms = [
            "logo", "favicon", "sprite", "icon", "avatar", "placeholder",
            "loading", "spinner", "payment", "paypal", "visa", "mastercard",
            "reviews", "star", "banner", "hero", "slider", "captcha", "new-heat", "new%20heat"
        ]
        if any(t in low for t in bad_terms):
            continue
        if not (
            any(ext in low for ext in [".jpg", ".jpeg", ".png", ".webp", ".avif"])
            or "wp-content/uploads" in low
            or "cdn" in low
            or "uploads" in low
            or "image" in low
        ):
            continue
        if src in seen:
            continue
        seen.add(src)
        score = int(float(item.get("score") or 0))
        w = _safe_int(item.get("width") or 0)
        h = _safe_int(item.get("height") or 0)
        source = item.get("source") or ""
        score += min(w, 1600) * min(h, 1600) / 1000
        if "data-large_image" in source:
            score += 700
        if "woocommerce-product-gallery" in source:
            score += 400
        if "wp-post-image" in source:
            score += 250
        if "flex-control-thumbs" in source:
            score += 100
        candidates.append({"src": src, "score": score, "source": source, "width": w, "height": h})

    candidates.sort(key=lambda x: x["score"], reverse=True)
    print(f"[STORE IMAGE URL CANDIDATES] {len(candidates)}")
    for c in candidates[:5]:
        print(f"[STORE IMAGE URL] score={int(c['score'])} source={c['source']} url={c['src'][:160]}")
    return candidates


def download_store_product_image_from_page(page, page_url: str, filename: str) -> bool:
    try:
        candidates = collect_store_product_image_urls(page, page_url)
        for c in candidates[:20]:
            src = c["src"]
            print(f"[STORE TRY DIRECT IMAGE] {src}")
            if download_image_url(src, page_url, filename):
                print(f"[STORE DIRECT IMAGE OK] {filename}")
                return True
    except Exception as e:
        print(f"[STORE DIRECT IMAGE ERROR] {e}")
    return False


def screenshot_store_thumbnail(url: str, filename: str, headless: bool = True, manual_wait: bool = False) -> bool:
    """
    Product/page image fallback.
    - WooCommerce store pages: download real product gallery image URL first; do not capture banners.
    - Article/other pages: metadata first, then visible article image.
    - Manual mode: if no image found, keep browser open and wait for user once before failing.
    """
    p = None
    context = None
    try:
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(15000)

        print(f"[STORE OPEN] {url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"[STORE GOTO WARN] {e}")

        page.wait_for_timeout(2500)

        try:
            for y in [450, 900, 1350, 0]:
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(650)
        except Exception:
            pass

        is_store_page = is_store_product_page(url)

        # 1) Store product pages: direct gallery/product URL first.
        if is_store_page:
            if download_store_product_image_from_page(page, url, filename):
                context.close(); p.stop()
                return True
        else:
            # Generic/article pages: try metadata from rendered HTML before screenshot.
            try:
                html = page.content()
                candidates = extract_metadata_image_urls_from_html(html, url)
                print(f"[PAGE META CANDIDATES] {len(candidates)}")
                for c in candidates[:20]:
                    img_url = c["src"]
                    print(f"[PAGE META TRY IMAGE] score={int(c['score'])} source={c['source']} url={img_url[:180]}")
                    if download_image_url(img_url, url, filename):
                        context.close(); p.stop()
                        print(f"[PAGE META IMAGE OK] {filename}")
                        return True
            except Exception as e:
                print(f"[PAGE META WARN] {e}")

        # 2) Visible element fallback. Store mode remains strict to product selectors only.
        best = find_best_visual_element(page, mode="store" if is_store_page else "article")
        if best:
            ok = screenshot_element_blob_safe(best, filename, "STORE THUMB" if is_store_page else "PAGE THUMB")
            context.close(); p.stop()
            return ok

        # 3) If blocked, manual can resolve. If not blocked but manual requested, still wait once.
        blocked = store_page_blocked_strict(page)
        if blocked:
            print(f"[STORE BLOCKED] strict block detected: {url}")

        if manual_wait and not headless:
            ans = input("Verify/login/captcha or wait for images in browser. When image is visible press ENTER, or type q to quit: ").strip().lower()
            if ans == "q":
                context.close(); p.stop()
                return False

            page.wait_for_timeout(1500)
            try:
                for y in [450, 900, 1350, 0]:
                    page.evaluate(f"window.scrollTo(0, {y})")
                    page.wait_for_timeout(650)
            except Exception:
                pass

            if is_store_page:
                if download_store_product_image_from_page(page, url, filename):
                    mark_profile_saved()
                    context.close(); p.stop()
                    return True
            else:
                try:
                    html = page.content()
                    candidates = extract_metadata_image_urls_from_html(html, url)
                    print(f"[MANUAL PAGE META CANDIDATES] {len(candidates)}")
                    for c in candidates[:20]:
                        img_url = c["src"]
                        print(f"[MANUAL PAGE META TRY IMAGE] score={int(c['score'])} source={c['source']} url={img_url[:180]}")
                        if download_image_url(img_url, url, filename):
                            mark_profile_saved()
                            context.close(); p.stop()
                            return True
                except Exception as e:
                    print(f"[MANUAL PAGE META WARN] {e}")

            best = find_best_visual_element(page, mode="store" if is_store_page else "article")
            if best:
                mark_profile_saved()
                ok = screenshot_element_blob_safe(best, filename, "STORE MANUAL THUMB" if is_store_page else "PAGE MANUAL THUMB")
                context.close(); p.stop()
                return ok

            save_debug_page(page, f"manual_store_fail_{filename}.png")
            print("[MANUAL STORE FAIL] no valid image after verification/wait")
            context.close(); p.stop()
            return False

        if blocked:
            save_debug_page(page, f"store_blocked_{filename}.png")
            context.close(); p.stop()
            return False

        save_debug_page(page, f"store_no_image_{filename}.png")
        print(f"[STORE THUMB FAIL] no valid product image: {url}")
        context.close(); p.stop()
        return False

    except Exception as e:
        print(f"[STORE THUMB ERROR] {url} -> {e}")
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass
        return False

def manual_store_row(row_number: int) -> bool:
    """Open one selected store/article/direct row visibly, allow manual verify, then save screenshot."""
    try:
        jobs = get_link_jobs_by_rows([row_number])
        non_yupoo_jobs = [j for j in jobs if not is_yupoo(j.get("url", ""))]

        if not non_yupoo_jobs:
            print(f"[MANUAL STORE ROW] No non-Yupoo link found at row {row_number}")
            return False

        job = non_yupoo_jobs[0]
        url = job["url"]
        filename = f"{md5_text(url)}.jpg"

        print("\n" + "=" * 60)
        print("MANUAL STORE VERIFY MODE")
        print(f"Row: {row_number}")
        print(f"Opening link: {url}")
        print("Verify/login/captcha in the browser if needed.")
        print("When the product/article image is visible, return here and press ENTER.")
        print("=" * 60 + "\n")

        ok = screenshot_store_thumbnail(url, filename, headless=False, manual_wait=True)
        if not ok:
            print("[MANUAL STORE ROW] trying hybrid profile fallback after normal manual flow...")
            ok = download_with_hybrid_profile_fallback(url, filename, headless=False, manual_wait=True)
        if ok:
            remember_image_cache(url, filename)
            mark_store_domain_unlocked(url)
            try:
                if is_store_product_page(url):
                    slug_filename = f"{parse_store_key(url)}.jpg"
                    src_path = TEMP_DIR / filename
                    slug_path = TEMP_DIR / slug_filename
                    if src_path.exists():
                        shutil.copyfile(src_path, slug_path)
                        if upload_drive(slug_path, slug_filename):
                            remember_image_cache(url, slug_filename)
            except Exception as e:
                print(f"[MANUAL STORE COPY_SLUG ERROR] {e}")

            mark_profile_saved()
            print("[MANUAL STORE ROW] Profile saved. Run Update selected rows / Retry again.")
            return True

        print("[MANUAL STORE ROW] Failed. Check browser/page and retry.")
        return False

    except Exception as e:
        print(f"[MANUAL STORE ROW ERROR] {e}")
        return False


def manual_store_rows(row_numbers) -> dict:
    results = []
    normalized_rows = []
    for r in row_numbers:
        try:
            r = int(r)
            if r >= 2 and r not in normalized_rows:
                normalized_rows.append(r)
        except Exception:
            continue

    for row in normalized_rows:
        ok = manual_store_row(row)
        results.append({"row": row, "ok": ok})

    return {
        "ok": all(item.get("ok") for item in results) if results else False,
        "total": len(results),
        "results": results,
    }

# ================= ARTICLE / MAGAZINE MAIN IMAGE =================
def screenshot_article_main_image(url: str, filename: str) -> bool:
    try:
        p, context = open_persistent_context(headless=True)
        page = context.new_page()
        page.set_default_timeout(12000)

        print(f"[ARTICLE OPEN] {url}")
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)

        try:
            page.evaluate("window.scrollTo(0, 900)")
            page.wait_for_timeout(1200)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(1000)
        except Exception:
            pass

        selectors = [
            "article img",
            ".entry-content img",
            ".post-content img",
            ".article-content img",
            ".wp-block-image img",
            ".featured-image img",
            ".post-thumbnail img",
            "main img",
            "img"
        ]

        best = None
        best_area = 0

        for sel in selectors:
            try:
                loc = page.locator(sel)
                try:
                    count = loc.count()
                except Exception:
                    count = 0

                for i in range(min(count, 40)):
                    try:
                        el = loc.nth(i)
                        box = el.bounding_box()
                        if not box:
                            continue

                        w = box["width"]
                        h = box["height"]
                        area = w * h

                        if w < 260 or h < 180:
                            continue

                        src = el.get_attribute("src") or el.get_attribute("data-src") or ""
                        if src and is_bad_image_src(src):
                            continue

                        if area > best_area:
                            best_area = area
                            best = el

                    except Exception:
                        continue
            except Exception:
                continue

        if best:
            path = TEMP_DIR / filename
            best.screenshot(path=str(path))
            print(f"[ARTICLE IMAGE SCREENSHOT OK] {filename}")

            with open(path, "rb") as f:
                content = f.read()

            if not normalize_and_save_img(content, path):
                context.close()
                p.stop()
                return False

            context.close()
            p.stop()
            return upload_drive(path, filename)

        context.close()
        p.stop()
        print(f"[ARTICLE IMAGE FAIL] no valid image: {url}")
        return False

    except Exception as e:
        print(f"[ARTICLE IMAGE ERROR] {url} -> {e}")
        return False


# ================= HYBRID PROFILE FALLBACK (APPENDED SAFE PATCH) =================
def is_profile_heavy_domain(url: str) -> bool:
    """Domains where requests often fails but browser profile may already be verified."""
    try:
        host = urlparse(url).netloc.lower()
        return any(d in host for d in [
            "stockx.com",
            "sneakernews.com",
            "nike.com",
            "kicksonfire.com",
            "sneakerbardetroit.com",
        ])
    except Exception:
        return False


def _score_browser_image_url(u: str, source: str = "", width: int = 0, height: int = 0) -> int:
    low = (u or "").lower()
    score = 0

    if not u or not u.startswith("http"):
        return -999999

    if is_bad_image_src(u):
        return -999999

    hard_bad = [
        "logo", "favicon", "sprite", "icon", "avatar", "placeholder",
        "loading", "spinner", "captcha", "payment", "paypal", "visa",
        "mastercard", "badge", "trust", "star", "reviews"
    ]
    if any(t in low for t in hard_bad):
        return -999999

    if "images.stockx.com" in low:
        score += 900
    if "static.nike.com" in low:
        score += 850
    if "sneakernews.com/wp-content/uploads" in low:
        score += 800
    if "wp-content/uploads" in low:
        score += 650
    if "cdn" in low or "image" in low or "images" in low:
        score += 350

    if any(ext in low for ext in [".jpg", ".jpeg", ".png", ".webp", ".avif"]):
        score += 300

    if any(k in low for k in [
        "jordan", "nike", "air-", "air_", "dunk", "shoe", "sneaker",
        "new-balance", "yeezy", "adidas", "balance", "retro", "force"
    ]):
        score += 250

    if "w=900" in low or "w=1200" in low or "w=1600" in low:
        score += 90
    if "q=90" in low or "q=80" in low:
        score += 50

    try:
        score += min(int(width or 0), 1600) * min(int(height or 0), 1600) // 1500
    except Exception:
        pass

    if "meta" in source:
        score += 80
    if "dom" in source:
        score += 120
    if "json" in source:
        score += 100

    if any(t in low for t in ["banner", "hero", "carousel", "slider", "background"]):
        score -= 450

    return score


def collect_browser_profile_image_candidates(page, base_url: str):
    """
    Collect image URLs from a loaded browser page using profile/session.
    This is used after requests/metadata fails, so protected sites like StockX
    can reuse the saved browser profile/cookies.
    """
    candidates = []

    def add(u, source="", width=0, height=0):
        try:
            u = _clean_meta_image_url(u)
            if not u:
                return
            u = abs_url(base_url, u)
            if not u.startswith("http"):
                return
            score = _score_browser_image_url(u, source, width, height)
            if score <= -999000:
                return
            candidates.append({
                "src": u,
                "score": score,
                "source": source,
                "width": _safe_int(width),
                "height": _safe_int(height),
            })
        except Exception:
            pass

    # 1) Meta / JSON-LD from rendered HTML
    try:
        html = page.content()
        for c in extract_metadata_image_urls_from_html(html, base_url):
            add(c.get("src"), "meta:" + str(c.get("source") or ""), 0, 0)

        # Common JS embedded URLs after render
        raw_patterns = [
            r'https?://images\.stockx\.com/[^"\'<>\s\\]+',
            r'https?://stockx-assets\.imgix\.net/[^"\'<>\s\\]+',
            r'https?://static\.nike\.com/[^"\'<>\s\\]+',
            r'https?://[^"\'<>\s\\]+?/wp-content/uploads/[^"\'<>\s\\]+?\.(?:jpg|jpeg|png|webp|avif)(?:\?[^"\'<>\s\\]*)?',
        ]
        for pat in raw_patterns:
            for m in re.findall(pat, html, flags=re.I):
                add(m.replace("\\/", "/"), "json/raw", 0, 0)
    except Exception as e:
        print(f"[HYBRID COLLECT META WARN] {e}")

    # 2) DOM images / sources
    try:
        js = """
        () => {
          const out = [];
          const nodes = Array.from(document.querySelectorAll('img, source, picture source, [style]'));
          const add = (src, source, w, h) => {
            if (!src) return;
            out.push({src, source, width: w || 0, height: h || 0});
          };
          for (const el of nodes) {
            const w = el.naturalWidth || el.width || el.clientWidth || 0;
            const h = el.naturalHeight || el.height || el.clientHeight || 0;
            const attrs = [
              ['src', el.getAttribute && el.getAttribute('src')],
              ['currentSrc', el.currentSrc],
              ['data-src', el.getAttribute && el.getAttribute('data-src')],
              ['data-original', el.getAttribute && el.getAttribute('data-original')],
              ['data-large_image', el.getAttribute && el.getAttribute('data-large_image')],
              ['data-zoom-image', el.getAttribute && el.getAttribute('data-zoom-image')],
              ['content', el.getAttribute && el.getAttribute('content')],
            ];
            for (const [name, value] of attrs) add(value, 'dom:' + name, w, h);

            const srcset = (el.getAttribute && (el.getAttribute('srcset') || el.getAttribute('data-srcset'))) || '';
            if (srcset) {
              const parts = srcset.split(',').map(x => x.trim()).filter(Boolean);
              for (const part of parts) {
                const u = part.split(/\\s+/)[0];
                add(u, 'dom:srcset', w, h);
              }
            }

            const style = (el.getAttribute && el.getAttribute('style')) || '';
            const m = style.match(/url\\(([^)]+)\\)/i);
            if (m) add(m[1].replace(/["']/g, ''), 'dom:style-url', w, h);
          }
          return out;
        }
        """
        raw = page.evaluate(js)
        for item in raw:
            add(item.get("src"), item.get("source") or "dom", item.get("width") or 0, item.get("height") or 0)
    except Exception as e:
        print(f"[HYBRID COLLECT DOM WARN] {e}")

    # De-dupe
    seen = set()
    out = []
    for c in candidates:
        u = c["src"]
        if u in seen:
            continue
        seen.add(u)
        out.append(c)

    out.sort(key=lambda x: x["score"], reverse=True)
    print(f"[HYBRID PROFILE CANDIDATES] {len(out)}")
    for c in out[:8]:
        print(f"[HYBRID CANDIDATE] score={int(c['score'])} source={c['source']} size={c['width']}x{c['height']} url={c['src'][:180]}")
    return out


def download_image_url_with_browser_context(context, img_url: str, referer_url: str, filename: str) -> bool:
    """
    Download image using Playwright browser context request.
    This reuses the same browser profile/session cookies, unlike requests.get().
    """
    try:
        print(f"[BROWSER CTX DOWNLOAD] {img_url}")
        headers = {
            "Referer": referer_url,
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }
        resp = context.request.get(img_url, headers=headers, timeout=REQUEST_TIMEOUT * 1000)
        status = resp.status
        ctype = (resp.headers.get("content-type") or "").lower()
        body = resp.body()
        print(f"[BROWSER CTX DEBUG] status={status} ctype={ctype} size={len(body)}")

        if status != 200:
            print(f"[BROWSER CTX FAIL] HTTP {status}")
            return False
        if "text/html" in ctype:
            print("[BROWSER CTX FAIL] got html")
            return False
        if is_lock_placeholder_image(body):
            print("[BROWSER CTX FAIL] placeholder/locked")
            return False
        if is_yupoo(referer_url) and not validate_product_image_bytes(body, "yupoo-browser-download"):
            print("[BROWSER CTX FAIL] invalid Yupoo product image content")
            return False

        path = TEMP_DIR / filename
        if not normalize_and_save_img(body, path):
            return False
        if is_yupoo(referer_url) and not validate_product_image_bytes(path.read_bytes(), "yupoo-browser-normalized"):
            return False
        return upload_drive(path, filename)

    except Exception as e:
        print(f"[BROWSER CTX DOWNLOAD ERROR] {img_url} -> {e}")
        return False


def screenshot_best_browser_profile_element(page, filename: str) -> bool:
    """
    Fallback screenshot of the best visible product/article image element from browser profile.
    Used only after URL downloads fail.
    """
    try:
        elements = []
        selectors = [
            # StockX / React product images
            'img[src*="images.stockx.com"]',
            'img[src*="stockx"]',
            'picture img',
            '[data-testid*="product"] img',
            '[class*="product"] img',
            '[class*="Product"] img',
            # Articles
            'article img',
            '.entry-content img',
            '.post-content img',
            '.article-content img',
            '.wp-block-image img',
            # Generic final fallback
            'main img',
            'img',
        ]
        seen = set()
        for sel in selectors:
            try:
                loc = page.locator(sel)
                count = min(loc.count(), 60)
                for i in range(count):
                    try:
                        el = loc.nth(i)
                        box = el.bounding_box()
                        if not box:
                            continue
                        w = float(box.get("width") or 0)
                        h = float(box.get("height") or 0)
                        if w < 220 or h < 180:
                            continue
                        src = _image_src_from_element(el) or ""
                        joined = (src + " " + (el.get_attribute("alt") or "") + " " + (el.get_attribute("class") or "")).lower()
                        if any(t in joined for t in ["logo", "icon", "sprite", "avatar", "placeholder", "captcha", "banner", "hero"]):
                            continue
                        key = (round(w), round(h), src[:150])
                        if key in seen:
                            continue
                        seen.add(key)
                        area = w * h
                        score = area
                        if "images.stockx.com" in joined:
                            score += 300000
                        if any(k in joined for k in ["jordan", "nike", "shoe", "sneaker", "dunk", "air-", "product"]):
                            score += 90000
                        elements.append((score, el))
                    except Exception:
                        continue
            except Exception:
                continue

        elements.sort(key=lambda x: x[0], reverse=True)
        for idx, (_, el) in enumerate(elements[:8], start=1):
            try:
                path = TEMP_DIR / filename
                el.screenshot(path=str(path))
                if not path.exists() or path.stat().st_size < 8000:
                    continue
                with open(path, "rb") as f:
                    content = f.read()
                if not normalize_and_save_img(content, path):
                    continue
                print(f"[HYBRID ELEMENT SCREENSHOT OK] #{idx} -> {filename}")
                return upload_drive(path, filename)
            except Exception as e:
                print(f"[HYBRID ELEMENT SCREENSHOT TRY FAIL] {e}")
                continue
    except Exception as e:
        print(f"[HYBRID ELEMENT SCREENSHOT ERROR] {e}")

    return False


def download_with_hybrid_profile_fallback(url: str, filename: str, headless: bool = True, manual_wait: bool = False) -> bool:
    """
    Hybrid profile fallback:
    - Open URL with persistent browser profile.
    - Collect image candidates from rendered DOM/meta/JSON.
    - Download using browser context cookies/session.
    - If needed, screenshot best image element.
    - In manual mode, keep browser open and wait for ENTER before retrying.
    """
    p = None
    context = None
    try:
        print(f"[HYBRID PROFILE OPEN] {url} | headless={headless} manual_wait={manual_wait}")
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(18000)

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=70000)
        except Exception as e:
            print(f"[HYBRID GOTO WARN] {e}")

        page.wait_for_timeout(3500)
        try:
            for y in [500, 1000, 1500, 0]:
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(800)
        except Exception:
            pass

        # First pass: rendered page
        candidates = collect_browser_profile_image_candidates(page, url)
        for c in candidates[:30]:
            if download_image_url_with_browser_context(context, c["src"], url, filename):
                mark_profile_saved()
                mark_store_domain_unlocked(url)
                context.close(); p.stop()
                print(f"[HYBRID PROFILE IMAGE OK] {filename}")
                return True

        if screenshot_best_browser_profile_element(page, filename):
            mark_profile_saved()
            mark_store_domain_unlocked(url)
            context.close(); p.stop()
            return True

        # Manual pass: only when explicit manual route calls this function
        if manual_wait and not headless:
            ans = input("Verify/login/wait in browser. When product image is visible press ENTER, or type q to quit: ").strip().lower()
            if ans == "q":
                context.close(); p.stop()
                return False

            page.wait_for_timeout(2000)
            try:
                for y in [500, 1000, 1500, 0]:
                    page.evaluate(f"window.scrollTo(0, {y})")
                    page.wait_for_timeout(800)
            except Exception:
                pass

            candidates = collect_browser_profile_image_candidates(page, url)
            for c in candidates[:40]:
                if download_image_url_with_browser_context(context, c["src"], url, filename):
                    mark_profile_saved()
                    mark_store_domain_unlocked(url)
                    context.close(); p.stop()
                    print(f"[HYBRID MANUAL PROFILE IMAGE OK] {filename}")
                    return True

            if screenshot_best_browser_profile_element(page, filename):
                mark_profile_saved()
                mark_store_domain_unlocked(url)
                context.close(); p.stop()
                return True

            save_debug_page(page, f"hybrid_manual_fail_{filename}.png")

        save_debug_page(page, f"hybrid_no_image_{filename}.png")
        context.close(); p.stop()
        print(f"[HYBRID PROFILE FAIL] no valid image: {url}")
        return False

    except Exception as e:
        print(f"[HYBRID PROFILE ERROR] {url} -> {e}")
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass
        return False

# ================= DOWNLOAD/PROCESS =================
def _run_yupoo_browser_attempt(url: str, filename: str, password: str, headless: bool) -> tuple[bool, str]:
    """One self-contained Yupoo attempt. Returns (success, reason)."""
    p = None
    context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(15000)
        print(f"[YUPOO {mode} OPEN] {url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"[YUPOO {mode} GOTO WARN] {e}")
        page.wait_for_timeout(2200)

        if is_page_locked(page) and (password or "").strip():
            print(f"[YUPOO {mode}] trying album password")
            try_fill_password(page, password.strip())
            page.wait_for_timeout(1800)

        if is_yupoo_restricted_page(page):
            print(f"[YUPOO {mode} RESTRICTED 567]")
            save_debug_page(page, f"restricted_{mode.lower()}_{filename}.png")
            return False, "restricted_567"
        if is_page_locked(page):
            print(f"[YUPOO {mode} PASSWORD LOCKED]")
            return False, "password_locked"

        gallery_ready = wait_yupoo_gallery_ready(page, 30000 if not headless else 18000)
        if not gallery_ready:
            if is_yupoo_restricted_page(page):
                return False, "restricted_567"
            if is_page_locked(page):
                return False, "password_locked"
            print(f"[YUPOO {mode}] gallery did not become ready")
            save_debug_page(page, f"gallery_not_ready_{mode.lower()}_{filename}.png")
            return False, "gallery_not_ready"

        lazy_scroll(page)
        page.wait_for_timeout(700)

        ok, select_reason = select_and_save_yupoo_hero(page, context, url, filename)
        if ok:
            mark_profile_saved()
            mark_domain_unlocked(url)
            remember_image_cache(url, filename)
            print(f"[YUPOO {mode} HERO OK] reason={select_reason} -> {filename}")
            return True, select_reason

        save_debug_page(page, f"yupoo_no_product_{mode.lower()}_{filename}.png")
        return False, "no_valid_product_image"
    except Exception as e:
        print(f"[YUPOO {mode} ERROR] {url} -> {e}")
        return False, f"browser_error:{e}"
    finally:
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass


def download_yupoo(url: str, filename: str, password: str = "") -> bool:
    """
    Automatic Yupoo flow:
      1) headless first;
      2) on 567/lock/gallery/image failure, close it and retry visible with saved profile;
      3) download with that browser context or screenshot the image element only;
      4) validate before upload; fail only after visible attempt also fails.
    """
    domain = get_yupoo_domain(url)
    print(f"[YUPOO DOMAIN] {domain} | cached_unlocked={is_domain_unlocked(url)}")

    ok, reason = _run_yupoo_browser_attempt(url, filename, password, headless=True)
    if ok:
        return True

    print(f"[YUPOO AUTO VISIBLE FALLBACK] headless_reason={reason}")
    ok, visible_reason = _run_yupoo_browser_attempt(url, filename, password, headless=False)
    if ok:
        return True

    print(f"[YUPOO FINAL FAIL] visible browser could not save album image | reason={visible_reason} | url={url}")
    return False


def download_requests(url: str, filename: str) -> bool:
    try:
        print(f"[FAST] {url}")

        r = requests.get(url, headers=make_headers_for_url(url), timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        print(f"[FAST DEBUG] status={r.status_code} ctype={ctype} size={len(r.content)} final_url={r.url}")

        if r.status_code != 200:
            print(f"[FAST FAIL] HTTP {r.status_code}: {url}")
            return False
        if "text/html" in ctype:
            print(f"[FAST FAIL] HTML instead of image: {url}")
            return False

        path = TEMP_DIR / filename
        if not normalize_and_save_img(r.content, path):
            return False

        return upload_drive(path, filename)

    except Exception as e:
        print(f"[FAST ERROR] {url} -> {e}")
        return False


def process(url: str, password: str = "") -> bool:
    try:
        if not url or "http" not in url:
            return False

        # CACHE FIRST: if manual/previous run already uploaded this URL image to Drive,
        # return OK without opening the page again.
        if not is_yupoo(url) and check_drive_cached_image(url):
            return True
        if is_yupoo(url):
            print("[YUPOO CACHE BYPASS] Re-evaluating album image with safe selector")

        # STORE/WEB DOMAIN CACHE AUTO:
        # If this non-Yupoo domain was manually/profile verified before, use the
        # persistent browser profile first. This avoids re-verifying StockX/Nike/
        # SneakerNews/store domains on every new row from the same domain.
        if not is_yupoo(url) and is_store_domain_unlocked(url):
            print(f"[STORE DOMAIN CACHE AUTO] {get_store_web_domain(url)} is unlocked -> browser profile first")
            auto_filename = f"{md5_text(url)}.jpg"

            if is_store_product_page(url):
                auto_ok = screenshot_store_thumbnail(url, auto_filename, headless=True, manual_wait=False)
            else:
                auto_ok = download_with_hybrid_profile_fallback(url, auto_filename, headless=True, manual_wait=False)

            if auto_ok:
                remember_image_cache(url, auto_filename)
                mark_store_domain_unlocked(url)

                if is_store_product_page(url):
                    try:
                        slug_filename = f"{parse_store_key(url)}.jpg"
                        src_path = TEMP_DIR / auto_filename
                        slug_path = TEMP_DIR / slug_filename
                        if src_path.exists():
                            shutil.copyfile(src_path, slug_path)
                            if upload_drive(slug_path, slug_filename):
                                remember_image_cache(url, slug_filename)
                    except Exception as e:
                        print(f"[STORE DOMAIN CACHE AUTO SLUG COPY ERROR] {e}")

                return True

            print("[STORE DOMAIN CACHE AUTO FAIL] continue old flow")

        if is_yupoo(url):
            print("[MODE] YUPOO")
            key = parse_yupoo_key(url)
            filename = f"{key}.jpg"
            ok = download_yupoo(url, filename, password)
            if ok:
                remember_image_cache(url, filename)
            return ok

        if is_sneakernews_url(url) and is_direct_image_url(url):
            print("[MODE] SNEAKERNEWS DIRECT IMAGE")
            clean_url = clean_image_url(url)
            filename = f"{md5_text(url)}.jpg"
            ok = download_requests(clean_url, filename)
            if ok:
                remember_image_cache(url, filename)
            return ok

        if is_store_product_page(url):
            print("[MODE] STORE")
            md5_filename = f"{md5_text(url)}.jpg"
            slug_filename = f"{parse_store_key(url)}.jpg"

            ok = screenshot_store_thumbnail(url, md5_filename, headless=True, manual_wait=False)

            if ok:
                remember_image_cache(url, md5_filename)
                mark_store_domain_unlocked(url)
                src_path = TEMP_DIR / md5_filename
                slug_path = TEMP_DIR / slug_filename
                try:
                    if src_path.exists():
                        shutil.copyfile(src_path, slug_path)
                        if upload_drive(slug_path, slug_filename):
                            remember_image_cache(url, slug_filename)
                except Exception as e:
                    print(f"[STORE COPY SLUG ERROR] {e}")

            return ok

        if is_sneakernews_url(url):
            print("[MODE] SNEAKERNEWS ARTICLE HTML-FIRST")
            filename = f"{md5_text(url)}.jpg"
            ok = download_sneakernews_article_image(url, filename)
            if ok:
                remember_image_cache(url, filename)
                return True
            print("[SNEAKERNEWS META FALLBACK]")
            if download_metadata_image_from_html(url, filename):
                remember_image_cache(url, filename)
                return True
            if download_metadata_image_with_browser(url, filename):
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
                return True
            print("[SNEAKERNEWS HYBRID PROFILE FALLBACK]")
            if download_with_hybrid_profile_fallback(url, filename, headless=True, manual_wait=False):
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
                return True
            print("[SNEAKERNEWS FALLBACK] article screenshot old flow")
            ok = screenshot_article_main_image(url, filename)
            if ok:
                remember_image_cache(url, filename)
            return ok

        if is_article_page(url):
            print("[MODE] ARTICLE")
            filename = f"{md5_text(url)}.jpg"
            if download_metadata_image_from_html(url, filename):
                remember_image_cache(url, filename)
                return True
            if download_metadata_image_with_browser(url, filename):
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
                return True
            print("[ARTICLE HYBRID PROFILE FALLBACK]")
            if download_with_hybrid_profile_fallback(url, filename, headless=True, manual_wait=False):
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
                return True
            ok = screenshot_article_main_image(url, filename)
            if ok:
                remember_image_cache(url, filename)
            return ok

        if is_direct_image_url(url):
            print("[MODE] DIRECT IMAGE")
            clean_url = clean_image_url(url)
            filename = f"{md5_text(url)}.jpg"
            ok = download_requests(clean_url, filename)
            if ok:
                remember_image_cache(url, filename)
            return ok

        print("[MODE] DIRECT")
        key = md5_text(url)
        filename = f"{key}.jpg"

        # Keep old direct behavior first.
        ok = download_requests(url, filename)
        if ok:
            remember_image_cache(url, filename)
            return True

        # NEW SAFE FALLBACK: before screenshot, try metadata images from HTML:
        # og:image / twitter:image / JSON-LD / embedded product image URLs.
        # Helps StockX, Nike, KicksOnFire, SBD, articles, and product pages without
        # changing the old store/Yupoo/article flow.
        print("[MODE] DIRECT METADATA IMAGE FALLBACK")
        if download_metadata_image_from_html(url, filename):
            remember_image_cache(url, filename)
            return True

        print("[MODE] DIRECT BROWSER METADATA FALLBACK")
        if download_metadata_image_with_browser(url, filename):
            remember_image_cache(url, filename)
            return True

        print("[MODE] DIRECT HYBRID PROFILE FALLBACK")
        if download_with_hybrid_profile_fallback(url, filename, headless=True, manual_wait=False):
            remember_image_cache(url, filename)
            return True

        print("[MODE] DIRECT FALLBACK SCREENSHOT")
        ok = screenshot_store_thumbnail(url, filename, headless=True, manual_wait=False)
        if ok:
            remember_image_cache(url, filename)
        return ok

    except Exception as e:
        print(f"[PROCESS ERROR] {url} -> {e}")
        return False


def run_jobs(jobs):
    jobs = reorder_jobs_for_yupoo_unlock(jobs)
    ok = 0
    fail = 0
    results = []
    failed_rows = []
    failed_yupoo_rows = []
    failed_store_rows = []

    for job in jobs:
        url = job["url"]
        password = job["password"]
        row = job["row"]
        source = job["source"]

        try:
            success = process(url, password)
            status = "ok" if success else "fail"

            if success:
                ok += 1
            else:
                fail += 1
                if row not in failed_rows:
                    failed_rows.append(row)
                if is_yupoo(url):
                    if row not in failed_yupoo_rows:
                        failed_yupoo_rows.append(row)
                else:
                    if row not in failed_store_rows:
                        failed_store_rows.append(row)

            results.append({
                "row": row,
                "source": source,
                "url": url,
                "status": status
            })

        except Exception as e:
            fail += 1
            if row not in failed_rows:
                failed_rows.append(row)
            if is_yupoo(url):
                if row not in failed_yupoo_rows:
                    failed_yupoo_rows.append(row)
            else:
                if row not in failed_store_rows:
                    failed_store_rows.append(row)
            results.append({
                "row": row,
                "source": source,
                "url": url,
                "status": f"error: {e}"
            })
            print(f"[RUN LOOP ERROR] row={row} url={url} -> {e}")

    failed_rows = sorted(failed_rows)
    failed_yupoo_rows = sorted(failed_yupoo_rows)
    failed_store_rows = sorted(failed_store_rows)

    manual_store_command = ""
    manual_yupoo_command = ""
    if failed_store_rows:
        manual_store_command = (
            "Invoke-RestMethod -Method Post `\n"
            "-Uri \"http://127.0.0.1:8787/manual-store-rows\" `\n"
            "-ContentType \"application/json\" `\n"
            f"-Body '{{\"token\":\"{RUNNER_TOKEN}\",\"rows\":{failed_store_rows}}}'"
        )
    if failed_yupoo_rows:
        manual_yupoo_command = (
            "Invoke-RestMethod -Method Post `\n"
            "-Uri \"http://127.0.0.1:8787/manual-login-rows\" `\n"
            "-ContentType \"application/json\" `\n"
            f"-Body '{{\"token\":\"{RUNNER_TOKEN}\",\"rows\":{failed_yupoo_rows}}}'"
        )

    summary = {
        "ok": ok,
        "fail": fail,
        "total": len(jobs),
        "failed_rows": failed_rows,
        "failed_yupoo_rows": failed_yupoo_rows,
        "failed_store_rows": failed_store_rows,
        "manual_store_command": manual_store_command,
        "manual_yupoo_command": manual_yupoo_command,
        "results": results
    }

    print("\n" + "=" * 60)
    print(f"[RUN SUMMARY] ok={ok} fail={fail} total={len(jobs)}")
    print(f"[FAILED ROWS ALL] {failed_rows}")
    print(f"[FAILED YUPOO ROWS] {failed_yupoo_rows}")
    print(f"[FAILED STORE ROWS] {failed_store_rows}")
    if manual_yupoo_command:
        print("\n[MANUAL YUPOO COMMAND]\n" + manual_yupoo_command)
    if manual_store_command:
        print("\n[MANUAL STORE COMMAND]\n" + manual_store_command)
    print("=" * 60 + "\n")

    try:
        (TEMP_DIR / "last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
    except Exception as e:
        print(f"[WRITE LOG ERROR] {e}")

    return summary



# ================= EXCEL EXPORT WITH EMBEDDED IMAGES =================
def _excel_drive_folder_index(service) -> dict:
    """Build one filename -> Drive file metadata index for the TEMP image folder."""
    index = {}
    page_token = None
    while True:
        res = service.files().list(
            q=f"'{DRIVE_FOLDER_ID}' in parents and trashed=false",
            fields="nextPageToken,files(id,name,mimeType,modifiedTime,size)",
            pageSize=1000,
            pageToken=page_token,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        for item in res.get("files", []):
            name = (item.get("name") or "").strip().lower()
            if not name:
                continue
            prev = index.get(name)
            # Prefer the newest file if duplicate names somehow exist.
            if not prev or (item.get("modifiedTime") or "") >= (prev.get("modifiedTime") or ""):
                index[name] = item
        page_token = res.get("nextPageToken")
        if not page_token:
            break
    return index


def _excel_candidate_filenames_for_url(url: str):
    """Return filenames that the existing runner may have uploaded for this URL."""
    names = []

    def add(name):
        if name and name.lower() not in [x.lower() for x in names]:
            names.append(name)

    try:
        # Reuse saved manual/cache mapping first.
        for name in get_cached_filenames_for_url(url):
            add(name)
    except Exception:
        pass

    try:
        if is_yupoo(url):
            add(f"{parse_yupoo_key(url)}.jpg")
        elif is_store_product_page(url):
            add(f"{parse_store_key(url)}.jpg")
            add(f"{md5_text(url)}.jpg")
        else:
            add(f"{md5_text(url)}.jpg")
    except Exception:
        add(f"{md5_text(url)}.jpg")

    return names


def _excel_find_drive_image(url: str, folder_index: dict):
    for name in _excel_candidate_filenames_for_url(url):
        item = folder_index.get(name.lower())
        if item:
            return item
    return None


def _excel_download_drive_bytes(service, file_id: str) -> bytes:
    request_obj = service.files().get_media(fileId=file_id, supportsAllDrives=True)
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request_obj, chunksize=1024 * 1024)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return fh.getvalue()


def _excel_prepare_image_stream(content: bytes) -> io.BytesIO:
    """
    Re-encode only for the Excel package itself.
    This does NOT alter Drive images or the existing runner workflow.
    Max edge 600 keeps the exported .xlsx reasonably small while displaying at 128x128.
    """
    img = Image.open(io.BytesIO(content)).convert("RGB")
    img.thumbnail((600, 600), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=86, optimize=False, progressive=False, subsampling=0)
    out.seek(0)
    return out


def _excel_existing_image_cells(ws) -> set:
    """Return cells that already contain drawing images in the exported XLSX."""
    cells = set()
    for img in getattr(ws, "_images", []):
        try:
            anchor = getattr(img, "anchor", None)
            # Images loaded from XLSX normally use OneCellAnchor/TwoCellAnchor.
            from_marker = getattr(anchor, "_from", None)
            if from_marker is not None:
                row = int(from_marker.row) + 1
                col = int(from_marker.col) + 1
                cells.add((row, col))
                continue
            # Newly-added images can temporarily keep a string anchor such as "E3".
            if isinstance(anchor, str):
                m = re.match(r"^([A-Z]+)(\d+)$", anchor.upper())
                if m:
                    letters, row_text = m.groups()
                    col = 0
                    for ch in letters:
                        col = col * 26 + (ord(ch) - 64)
                    cells.add((int(row_text), col))
        except Exception:
            pass
    return cells


def _excel_needs_fallback(log_text: str) -> bool:
    return "CẦN EXPORT" in str(log_text or "").upper()


def _excel_sheet_rows(sheet_name: str):
    service = get_sheets()
    safe_name = (sheet_name or "").replace("'", "''")
    range_name = f"'{safe_name}'!A:I" if safe_name else "A:I"
    res = service.spreadsheets().values().get(
        spreadsheetId=GOOGLE_SHEET_ID,
        range=range_name,
    ).execute()
    return res.get("values", [])


def export_xlsx_with_embedded_images(sheet_name: str = "") -> dict:
    """
    Export the Google Sheet to XLSX, then embed the already-downloaded Drive images
    into E (Link1 image) and H (Link2 image) as real Excel drawing objects.

    Existing download/select/cache/login logic is untouched.
    """
    drive = get_drive()

    # 1) Export the current Google spreadsheet to a plain XLSX first.
    raw_xlsx = io.BytesIO()
    export_req = drive.files().export_media(
        fileId=GOOGLE_SHEET_ID,
        mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    downloader = MediaIoBaseDownload(raw_xlsx, export_req, chunksize=1024 * 1024)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    raw_xlsx.seek(0)

    # Spreadsheet name for the final file.
    meta = drive.files().get(
        fileId=GOOGLE_SHEET_ID,
        fields="name",
        supportsAllDrives=True,
    ).execute()
    base_name = (meta.get("name") or "Google_Sheet").strip()
    safe_base = re.sub(r'[\\/:*?"<>|]+', '_', base_name).strip() or "Google_Sheet"

    # 2) Open XLSX and target the same sheet requested by Apps Script.
    wb = load_workbook(raw_xlsx)
    if sheet_name and sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
    else:
        ws = wb[wb.sheetnames[0]]
        sheet_name = ws.title

    rows = _excel_sheet_rows(sheet_name)
    folder_index = _excel_drive_folder_index(drive)

    inserted = 0
    missing = 0
    errors = 0
    skipped_existing = 0
    skipped_not_needed = 0
    keep_streams = []  # openpyxl needs streams alive until wb.save()

    # Images that Google Sheets successfully inserted are already present in the
    # exported XLSX. Preserve them and only add fallback images for rows explicitly
    # marked "CẦN EXPORT" by Apps Script.
    existing_image_cells = _excel_existing_image_cells(ws)

    # 3) E = Link1 image, H = Link2 image. B/G contain URLs; F/I contain status logs.
    for row_num, row in enumerate(rows, start=1):
        if row_num == 1:
            continue

        link1 = str(row[1]).strip() if len(row) > 1 and row[1] else ""
        log1 = str(row[5]).strip() if len(row) > 5 and row[5] else ""
        link2 = str(row[6]).strip() if len(row) > 6 and row[6] else ""
        log2 = str(row[8]).strip() if len(row) > 8 and row[8] else ""

        for url, target_col, target_col_num, log_text in (
            (link1, "E", 5, log1),
            (link2, "H", 8, log2),
        ):
            if not url.startswith("http"):
                continue

            # Normal/old flow wins: if an image is already embedded, do nothing.
            if (row_num, target_col_num) in existing_image_cells:
                skipped_existing += 1
                continue

            # Hybrid fallback: only repair rows that Apps Script marked as failed insert.
            if not _excel_needs_fallback(log_text):
                skipped_not_needed += 1
                continue

            drive_item = _excel_find_drive_image(url, folder_index)
            if not drive_item:
                missing += 1
                print(f"[XLSX FALLBACK MISSING] row={row_num} col={target_col} url={url}")
                continue

            try:
                content = _excel_download_drive_bytes(drive, drive_item["id"])
                stream = _excel_prepare_image_stream(content)
                keep_streams.append(stream)

                xl_img = XLImage(stream)
                xl_img.width = 128
                xl_img.height = 128
                ws.add_image(xl_img, f"{target_col}{row_num}")
                existing_image_cells.add((row_num, target_col_num))
                inserted += 1
            except Exception as e:
                errors += 1
                print(
                    f"[XLSX FALLBACK ERROR] row={row_num} col={target_col} "
                    f"file={drive_item.get('name')} id={drive_item.get('id')} -> {e}"
                )

    # 4) Save final XLSX locally.
    timestamp = time.strftime("%Y-%m-%d_%H%M%S")
    filename = f"{timestamp}-{safe_base}-WITH-IMAGES.xlsx"
    local_path = TEMP_DIR / filename
    wb.save(local_path)

    # 5) Upload final XLSX to Drive so Apps Script can show a normal download link.
    media = MediaFileUpload(
        str(local_path),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        resumable=False,
    )
    created = drive.files().create(
        body={"name": filename},
        media_body=media,
        fields="id,name,webViewLink,webContentLink",
        supportsAllDrives=True,
    ).execute()

    file_id = created.get("id")
    download_url = created.get("webContentLink") or f"https://drive.google.com/uc?export=download&id={file_id}"

    print(
        f"[XLSX EXPORT OK] file={filename} fallback_inserted={inserted} "
        f"existing={skipped_existing} not_needed={skipped_not_needed} "
        f"missing={missing} errors={errors} drive_id={file_id}"
    )

    return {
        "ok": True,
        "file_id": file_id,
        "file_name": filename,
        "download_url": download_url,
        "web_view_url": created.get("webViewLink"),
        "images_inserted": inserted,
        "images_missing": missing,
        "image_errors": errors,
        "images_existing_preserved": skipped_existing,
        "images_not_needed": skipped_not_needed,
        "sheet_name": sheet_name,
    }


# ================= API =================
@flask_app.route("/health", methods=["GET"])
def health():
    age = profile_age_days()
    return jsonify({
        "ok": True,
        "message": "runner alive",
        "sheet_id": GOOGLE_SHEET_ID,
        "profile_exists": YUPOO_PROFILE_DIR.exists(),
        "profile_age_days": round(age, 2) if age is not None else None,
        "profile_fresh": profile_is_fresh(),
        "image_cache_exists": IMAGE_CACHE_FILE.exists(),
        "image_cache_items": len(load_image_cache()),
        "store_domain_cache_exists": STORE_DOMAIN_CACHE_FILE.exists(),
        "store_domain_cache_items": len(load_store_unlocked_domains()),
        "store_domain_cache_file": str(STORE_DOMAIN_CACHE_FILE),
        "ai_selector_import_ok": AI_SELECTOR_IMPORT_OK,
        "ai_selector_import_error": AI_SELECTOR_IMPORT_ERROR,
    })




def _runner_busy_response():
    return jsonify({"error": "runner busy", "message": "Another run/manual job is still running. Wait until it finishes, then retry."}), 429

@flask_app.route("/auth-test", methods=["GET"])
def auth_test():
    service = get_drive()
    about = service.about().get(fields="user").execute()
    return jsonify({"ok": True, "user": about.get("user", {})})


@flask_app.route("/manual-login", methods=["POST"])
def api_manual_login():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            ok = manual_login_first_sheet_link()
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify({"ok": ok}), 200 if ok else 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@flask_app.route("/manual-login-row", methods=["POST"])
def api_manual_login_row():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        row = int(data.get("row") or 0)
        if row < 2:
            return jsonify({"error": "row must be >= 2"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            ok = manual_login_row(row)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify({"ok": ok, "row": row}), 200 if ok else 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@flask_app.route("/manual-login-rows", methods=["POST"])
def api_manual_login_rows():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        rows = data.get("rows") or []
        if not isinstance(rows, list) or not rows:
            return jsonify({"error": "rows must be a non-empty list"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            summary = manual_login_rows(rows)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify(summary), 200 if summary.get("ok") else 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@flask_app.route("/clear-profile", methods=["POST"])
def api_clear_profile():
    data = request.get_json(silent=True) or {}
    if data.get("token") != RUNNER_TOKEN:
        return jsonify({"error": "invalid token"}), 403

    clear_profile()
    return jsonify({"ok": True, "message": "Profile cleared"})


@flask_app.route("/clear-image-cache", methods=["POST"])
def api_clear_image_cache():
    data = request.get_json(silent=True) or {}
    if data.get("token") != RUNNER_TOKEN:
        return jsonify({"error": "invalid token"}), 403
    try:
        if IMAGE_CACHE_FILE.exists():
            IMAGE_CACHE_FILE.unlink()
        return jsonify({"ok": True, "message": "Image cache cleared"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@flask_app.route("/clear-ai-classification-cache", methods=["POST"])
def api_clear_ai_classification_cache():
    data = request.get_json(silent=True) or {}
    if data.get("token") != RUNNER_TOKEN:
        return jsonify({"error": "invalid token"}), 403
    try:
        global _YUPOO_AI_CACHE_MEM, _YUPOO_AI_CACHE_LOADED, _YUPOO_AI_CACHE_DIRTY
        with _YUPOO_AI_CACHE_LOCK:
            _YUPOO_AI_CACHE_MEM = {}
            _YUPOO_AI_CACHE_LOADED = True
            _YUPOO_AI_CACHE_DIRTY = False
        if YUPOO_AI_CACHE_FILE.exists():
            YUPOO_AI_CACHE_FILE.unlink()
        return jsonify({"ok": True, "message": "AI classification cache cleared"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@flask_app.route("/clear-store-domain-cache", methods=["POST"])
def api_clear_store_domain_cache():
    data = request.get_json(silent=True) or {}
    if data.get("token") != RUNNER_TOKEN:
        return jsonify({"error": "invalid token"}), 403
    try:
        clear_store_domain_cache()
        return jsonify({"ok": True, "message": "Store/web domain cache cleared"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@flask_app.route("/run", methods=["POST"])
def run():
    try:
        data = request.get_json(silent=True) or {}

        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        if data.get("command") != "yupoo_download_missing":
            return jsonify({"error": "unsupported command"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            jobs = get_link_jobs()
            summary = run_jobs(jobs)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify(summary), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[RUN FATAL ERROR] {e}")
        return jsonify({"error": str(e)}), 500


@flask_app.route("/retry-failed", methods=["POST"])
def retry_failed():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            jobs = get_failed_jobs()
            summary = run_jobs(jobs)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify(summary), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[RETRY FAILED ERROR] {e}")
        return jsonify({"error": str(e)}), 500


@flask_app.route("/run-rows", methods=["POST"])
def run_rows():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        rows = data.get("rows") or []
        if not isinstance(rows, list) or not rows:
            return jsonify({"error": "rows must be a non-empty list"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            jobs = get_link_jobs_by_rows(rows)
            summary = run_jobs(jobs)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify(summary), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[RUN ROWS ERROR] {e}")
        return jsonify({"error": str(e)}), 500




@flask_app.route("/export-xlsx-with-images", methods=["POST"])
def api_export_xlsx_with_images():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        spreadsheet_id = str(data.get("spreadsheet_id") or "").strip()
        if spreadsheet_id and spreadsheet_id != GOOGLE_SHEET_ID:
            return jsonify({
                "error": "spreadsheet_id mismatch",
                "message": "Runner đang cấu hình cho một Google Sheet khác."
            }), 400

        sheet_name = str(data.get("sheet_name") or GOOGLE_SHEET_NAME or "").strip()

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            result = export_xlsx_with_embedded_images(sheet_name)
        finally:
            RUNNER_BUSY_LOCK.release()

        return jsonify(result), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[EXPORT XLSX WITH IMAGES ERROR] {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


@flask_app.route("/manual-store-row", methods=["POST"])
def api_manual_store_row():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        row = int(data.get("row") or 0)
        if row < 2:
            return jsonify({"error": "row must be >= 2"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            ok = manual_store_row(row)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify({"ok": ok, "row": row}), 200 if ok else 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@flask_app.route("/manual-store-rows", methods=["POST"])
def api_manual_store_rows():
    try:
        data = request.get_json(silent=True) or {}
        if data.get("token") != RUNNER_TOKEN:
            return jsonify({"error": "invalid token"}), 403

        rows = data.get("rows") or []
        if not isinstance(rows, list) or not rows:
            return jsonify({"error": "rows must be a non-empty list"}), 400

        if not RUNNER_BUSY_LOCK.acquire(blocking=False):
            return _runner_busy_response()
        try:
            summary = manual_store_rows(rows)
        finally:
            RUNNER_BUSY_LOCK.release()
        return jsonify(summary), 200 if summary.get("ok") else 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500



# ================= YUPOO SAFE SELECTION OVERRIDE (STABLE PATCH) =================
YUPOO_SAFE_MAX_PROBES = 36
YUPOO_SAFE_MIN_SCORE = 120.0
YUPOO_MAX_VARIANTS = 6
YUPOO_DUPLICATE_SIMILARITY = 0.955
YUPOO_VARIANT_SCORE_GAP = 360.0


def _safe_yupoo_candidate_metrics(content: bytes, record: dict) -> dict:
    """
    Rank a Yupoo candidate using rule-based composition + OpenCLIP.

    V6.8 important change: soft composition mistakes (frame-filling / too-close)
    are no longer returned before OpenCLIP gets a chance to inspect the image.
    Only unreadable bytes, extreme aspect ratio and obvious strip-like assets are
    hard rejected before AI. This prevents an entire valid album from becoming
    DETAIL merely because the background estimator reports bbox≈1.0.
    """
    metrics = {
        "valid": False,
        "score": -9999.0,
        "rule_score": -9999.0,
        "ai_confidence": None,
        "ai_adjustment": 0.0,
        "ai_result": None,
        "reject_reason": "unknown",
        "composition": {},
        "regions": 0,
        "order": int(record.get("order", 9999)),
    }

    try:
        if not validate_product_image_bytes(content, "yupoo-safe-candidate"):
            metrics["reject_reason"] = "invalid_bytes"
            return metrics

        img = Image.open(io.BytesIO(content)).convert("RGB")
        w, h = img.size
        ratio = w / max(1, h)

        analysis = get_yupoo_image_analysis(content)
        comp = analysis.get("composition") or {}
        regions = int(comp.get("large_regions", 0) or 0)
        bbox = float(comp.get("bbox_ratio", 1.0) or 1.0)
        bw = float(comp.get("bbox_width_ratio", 1.0) or 1.0)
        bh = float(comp.get("bbox_height_ratio", 1.0) or 1.0)
        fg = float(comp.get("foreground_ratio", 0.0) or 0.0)
        touches = int(comp.get("edge_touch_count", 4) or 4)
        centered = bool(comp.get("centered"))
        order = int(record.get("order", 9999))
        text = str(record.get("text", "") or "").lower()

        hard_detail_terms = [
            "size chart", "sizechart", "measure", "measurement", "尺码", "尺寸",
            "neck tag", "wash tag", "care label", "hangtag", "barcode", "bar code",
            "box label", "label closeup", "label close-up", "tag closeup", "tag close-up",
            "logo detail", "print detail", "detail closeup", "detail close-up",
            "包装", "吊牌", "洗标", "领标", "细节", "面料", "条形码", "盒标",
        ]
        soft_detail_terms = [
            "zipper", "zip", "stitch", "seam", "fabric", "material", "texture",
            "detail", "closeup", "close-up", "close up",
        ]
        term_penalty = 0.0
        if any(t in text for t in hard_detail_terms):
            term_penalty = 320.0
        elif any(t in text for t in soft_detail_terms):
            term_penalty = 150.0

        if ratio > 2.35 or ratio < 0.40:
            metrics.update({
                "reject_reason": "extreme_aspect_ratio", "composition": comp,
                "regions": regions, "order": order, "width": w, "height": h,
                "ratio": ratio, "bbox": bbox, "fg": fg, "touches": touches,
            })
            return metrics

        if bw >= 0.97 and bh <= 0.30:
            metrics.update({
                "reject_reason": "wide_logo_strip", "composition": comp,
                "regions": regions, "order": order, "width": w, "height": h,
                "ratio": ratio, "bbox": bbox, "fg": fg, "touches": touches,
            })
            return metrics

        if bh >= 0.97 and bw <= 0.30:
            metrics.update({
                "reject_reason": "narrow_detail_strip", "composition": comp,
                "regions": regions, "order": order, "width": w, "height": h,
                "ratio": ratio, "bbox": bbox, "fg": fg, "touches": touches,
            })
            return metrics

        # These are SOFT reasons only. Continue through AI scoring.
        soft_reason = "ok"
        if (
            touches >= 3 and bbox >= 0.92 and fg >= 0.82
            and bool(comp.get("likely_detail"))
        ):
            soft_reason = "frame_filling_detail"
        elif (
            fg >= 0.94 and bbox >= 0.94 and touches >= 3
            and bool(comp.get("likely_detail"))
        ):
            soft_reason = "too_close"

        rule_score = 0.0
        rule_score += min((w * h) / 18000.0, 180.0)
        rule_score += max(0.0, 90.0 - min(order, 30) * 3.0)
        rule_score -= term_penalty

        if comp.get("likely_full_product"):
            rule_score += 460.0
        if not comp.get("likely_detail"):
            rule_score += 150.0
        else:
            rule_score -= 120.0  # was too punitive; AI/ranking decides the rest
        if centered:
            rule_score += 60.0
        if touches <= 1:
            rule_score += 80.0
        elif touches == 2:
            rule_score += 20.0

        if 0.18 <= bbox <= 0.82:
            rule_score += 150.0
        elif 0.10 <= bbox < 0.18:
            rule_score += 35.0
        elif bbox > 0.88:
            rule_score -= 70.0

        if 0.05 <= fg <= 0.70:
            rule_score += 65.0
        elif fg < 0.02:
            rule_score -= 180.0

        if 2 <= regions <= 5 and not comp.get("likely_detail"):
            rule_score += 70.0
        elif regions >= 7:
            rule_score -= 60.0

        ai_result = analysis.get("ai_result")
        ai_confidence = analysis.get("ai_confidence")
        ai_adjustment = float(analysis.get("ai_adjustment") or 0.0)

        if ai_result:
            print(
                "[YUPOO AI SCORE] "
                f"order={order} confidence={float(ai_confidence or 0):.3f} "
                f"adjustment={ai_adjustment:+.1f} "
                f"positive={ai_result.get('best_positive_prompt')} "
                f"negative={ai_result.get('best_negative_prompt')}"
            )
        else:
            print(f"[YUPOO AI FALLBACK] order={order} AI unavailable; using rule score only")

        final_score = rule_score + ai_adjustment
        ai_strong_reject = (
            ai_confidence is not None
            and float(ai_confidence) <= 0.16
            and not comp.get("likely_full_product")
            and term_penalty >= 300
        )

        valid = final_score >= YUPOO_SAFE_MIN_SCORE and not ai_strong_reject
        if ai_strong_reject:
            reject_reason = "ai_rejected_detail_or_bad_image"
        elif valid:
            reject_reason = soft_reason if soft_reason != "ok" else "ok"
        else:
            reject_reason = "low_confidence"

        metrics.update({
            "valid": valid,
            "score": final_score,
            "rule_score": rule_score,
            "ai_confidence": ai_confidence,
            "ai_adjustment": ai_adjustment,
            "ai_result": ai_result,
            "reject_reason": reject_reason,
            "composition": comp,
            "regions": regions,
            "order": order,
            "width": w,
            "height": h,
            "ratio": ratio,
            "bbox": bbox,
            "fg": fg,
            "touches": touches,
        })
        return metrics

    except Exception as e:
        metrics["reject_reason"] = f"analysis_error:{e}"
        return metrics

def _save_yupoo_bytes(content: bytes, filename: str, label: str) -> bool:
    try:
        path = TEMP_DIR / filename
        if not normalize_and_save_yupoo_img(content, path):
            return False
        if not validate_product_image_bytes(path.read_bytes(), f"{label}-normalized"):
            return False
        return upload_drive(path, filename)
    except Exception as e:
        print(f"[YUPOO SAFE SAVE ERROR] {label} -> {e}")
        return False


# ================= YUPOO IMAGE POLICY V3 (FINAL OVERRIDE) =================
# This override is intentionally appended instead of replacing old functions.
# All existing routes, Google Sheets/Drive logic, login, cache and fallbacks stay intact.
#
# Selection priority:
#   1) Existing collage
#   2) Grid from 2–6 distinct complete-product images
#   3) Best complete-product image
#   4) Best intact non-detail thumbnail
#   5) Whole image-element screenshot
#
# Detail images are never selected while a complete/non-detail image exists.

YUPOO_V3_MAX_PROBES = 42
YUPOO_V3_MAX_GRID_IMAGES = 6
YUPOO_V3_DUPLICATE_SIMILARITY = 0.975
YUPOO_V3_MIN_FULL_SCORE = -250.0

_YUPOO_V3_DETAIL_TERMS = (
    "detail", "closeup", "close-up", "close up", "zoom",
    "toe box", "toebox", "toe-box", "outsole", "sole detail",
    "heel detail", "tongue detail", "lace detail", "logo detail",
    "zipper", "zip detail", "stitch", "stitching", "seam",
    "fabric", "material", "texture", "tag", "label", "hangtag",
    "neck tag", "wash tag", "care label", "size chart", "sizechart",
    "measure", "measurement", "尺码", "尺寸", "吊牌", "洗标",
    "领标", "细节", "面料", "包装",
)


def _yupoo_v3_classify(item: dict) -> str:
    """Classify one fetched image before ranking it."""
    metrics = item.get("metrics", {})
    comp = metrics.get("composition", {}) or {}
    text = str(item.get("record", {}).get("text", "") or "").lower()
    regions = int(metrics.get("regions", 0) or 0)
    bbox = float(metrics.get("bbox", comp.get("bbox_ratio", 1.0)) or 1.0)
    fg = float(metrics.get("fg", comp.get("foreground_ratio", 0.0)) or 0.0)
    touches = int(metrics.get("touches", comp.get("edge_touch_count", 4)) or 4)
    bw = float(comp.get("bbox_width_ratio", 1.0) or 1.0)
    bh = float(comp.get("bbox_height_ratio", 1.0) or 1.0)
    reason = str(metrics.get("reject_reason", "") or "")

    if reason in {
        "invalid_bytes", "extreme_aspect_ratio",
        "wide_logo_strip", "narrow_detail_strip",
    }:
        return "REJECT"

    has_detail_term = any(term in text for term in _YUPOO_V3_DETAIL_TERMS)

    # Existing collage: several substantial product regions and usable margins.
    if (
        regions >= 3
        and not comp.get("likely_detail")
        and not has_detail_term
        and bbox <= 0.94
        and touches <= 2
    ):
        return "COLLAGE"

    # Strong detail signals. Text alone is not enough; combine with composition.
    strong_detail = (
        bool(comp.get("likely_detail"))
        or reason in {"frame_filling_detail", "too_close"}
        or (
            has_detail_term
            and (
                bbox >= 0.78
                or fg >= 0.72
                or touches >= 2
            )
        )
        or (bbox >= 0.94 and touches >= 3)
        or (bw >= 0.98 and bh >= 0.88)
        or (bh >= 0.98 and bw >= 0.88)
    )
    if strong_detail:
        return "DETAIL"

    # Complete-product image. Do not require the AI threshold here.
    full_product = (
        bool(comp.get("likely_full_product"))
        or (
            0.08 <= bbox <= 0.93
            and 0.02 <= fg <= 0.88
            and touches <= 2
            and not has_detail_term
            and (
                bool(comp.get("centered"))
                or regions >= 1
            )
        )
    )
    if full_product:
        return "FULL"

    # Readable whole thumbnail that is not recognized as a detail.
    if reason not in {
        "invalid_bytes", "extreme_aspect_ratio",
        "wide_logo_strip", "narrow_detail_strip",
        "frame_filling_detail", "too_close",
    }:
        return "INTACT"

    return "REJECT"


def _yupoo_v3_color_signature(content: bytes, size=(16, 16)):
    """
    Small color signature used only for duplicate filtering.
    Keeping RGB information prevents different colorways from being treated as duplicates.
    """
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img.thumbnail((256, 256), Image.LANCZOS)
        canvas = Image.new("RGB", (256, 256), "white")
        x = (256 - img.width) // 2
        y = (256 - img.height) // 2
        canvas.paste(img, (x, y))
        small = canvas.resize(size, Image.LANCZOS)
        return tuple(channel for pixel in small.getdata() for channel in pixel)
    except Exception:
        return None


def _yupoo_v3_color_similarity(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    # 1.0 means identical; 0.0 means maximally different.
    distance = sum(abs(int(x) - int(y)) for x, y in zip(a, b))
    max_distance = 255 * len(a)
    return 1.0 - (distance / max(1, max_distance))


def _yupoo_v3_pick_distinct(items, limit=YUPOO_V3_MAX_GRID_IMAGES):
    """Pick distinct complete-product images in album order."""
    selected = []
    signatures = []

    ordered = sorted(
        items,
        key=lambda x: (
            int(x.get("record", {}).get("order", 9999)),
            -float(x.get("metrics", {}).get("score", -9999)),
        ),
    )

    for item in ordered:
        sig = _yupoo_v3_color_signature(item["content"])
        gray_sig = _image_gray_signature(item["content"])
        if sig is None:
            continue

        duplicate = False
        for old_color, old_gray in signatures:
            color_sim = _yupoo_v3_color_similarity(sig, old_color)
            gray_sim = _signature_similarity(gray_sig, old_gray)
            # Require both silhouette and color to be very similar.
            if (
                color_sim >= YUPOO_V3_DUPLICATE_SIMILARITY
                and gray_sim >= 0.985
            ):
                duplicate = True
                break

        if duplicate:
            continue

        selected.append(item)
        signatures.append((sig, gray_sig))
        if len(selected) >= limit:
            break

    return selected


def save_yupoo_element_screenshot(page, filename: str) -> bool:
    """
    Final element fallback.
    Only complete or intact non-detail elements are eligible.
    A detail element is never used merely because it has the highest score.
    """
    if is_yupoo_blocked(page):
        print("[YUPOO V3 ELEMENT SKIP] page blocked")
        return False

    elements = collect_yupoo_visual_elements(page)
    ranked = []
    print(f"[YUPOO V3 ELEMENT] candidates={len(elements)}")

    for idx, el in enumerate(elements[:42], start=1):
        try:
            el.scroll_into_view_if_needed(timeout=4000)
            page.wait_for_timeout(160)
            loaded = el.evaluate(
                "el => !!(el.complete && el.naturalWidth >= 100 && el.naturalHeight >= 100)"
            )
            if not loaded:
                continue

            tmp = TEMP_DIR / f"_yupoo_v3_element_{idx}.png"
            el.screenshot(path=str(tmp), animations="disabled")
            if not tmp.exists() or tmp.stat().st_size < 3000:
                continue

            raw = tmp.read_bytes()
            rec = {"order": idx - 1, "text": ""}
            metrics = _safe_yupoo_candidate_metrics(raw, rec)
            item = {
                "record": rec,
                "content": raw,
                "metrics": metrics,
            }
            image_class = _yupoo_v3_classify(item)

            print(
                f"[YUPOO V3 ELEMENT SCORE] #{idx} class={image_class} "
                f"score={metrics.get('score', -9999):.1f} "
                f"reason={metrics.get('reject_reason')} "
                f"full={metrics.get('composition', {}).get('likely_full_product')} "
                f"detail={metrics.get('composition', {}).get('likely_detail')}"
            )

            if image_class not in {"FULL", "INTACT", "COLLAGE"}:
                continue

            class_priority = {
                "COLLAGE": 3,
                "FULL": 2,
                "INTACT": 1,
            }[image_class]
            ranked.append((
                class_priority,
                float(metrics.get("score", -9999)),
                -idx,
                raw,
                image_class,
            ))

        except Exception as e:
            print(f"[YUPOO V3 ELEMENT WARN] #{idx} -> {e}")

    ranked.sort(reverse=True)

    for _, score, neg_idx, raw, image_class in ranked:
        idx = -neg_idx
        if _save_yupoo_bytes(raw, filename, f"yupoo-v3-element-{idx}"):
            print(
                f"[YUPOO V3 ELEMENT OK] #{idx} class={image_class} "
                f"score={score:.1f} -> {filename}"
            )
            return True

    print("[YUPOO V3 ELEMENT FAIL] no intact product element")
    return False


def select_and_save_yupoo_hero(page, context, url: str, filename: str) -> tuple[bool, str]:
    """
    Optimized final selection:
      COLLAGE > GRID OF FULL PRODUCTS > FULL PRODUCT > INTACT THUMBNAIL > ELEMENT.

    The AI score ranks images inside a class. It cannot promote a DETAIL image
    above a FULL image.
    """
    records = collect_yupoo_gallery_records(page, url)
    if not records:
        if save_yupoo_element_screenshot(page, filename):
            return True, "v3_element_no_records"
        return False, "v3_no_gallery_records"

    # Cover the beginning, middle and end of long albums.
    if len(records) <= YUPOO_V3_MAX_PROBES:
        probe_records = records
    else:
        early = list(range(min(20, len(records))))
        spread = [
            round(i * (len(records) - 1) / 21)
            for i in range(22)
        ]
        positions = sorted(set(early + spread))
        probe_records = [records[i] for i in positions[:YUPOO_V3_MAX_PROBES]]

    fetched = []
    seen_urls = set()

    for rec in probe_records:
        content = None
        used_url = ""

        for img_url in rec.get("urls", [])[:6]:
            if img_url in seen_urls:
                continue
            seen_urls.add(img_url)
            content = fetch_image_bytes_with_browser_context(context, img_url, url)
            if content:
                used_url = img_url
                break

        if not content:
            continue

        metrics = _safe_yupoo_candidate_metrics(content, rec)
        item = {
            "record": rec,
            "content": content,
            "url": used_url,
            "metrics": metrics,
        }
        image_class = _yupoo_v3_classify(item)
        item["image_class"] = image_class
        fetched.append(item)

        comp = metrics.get("composition", {})
        print(
            f"[YUPOO V3 CLASSIFY] order={rec.get('order')} "
            f"class={image_class} score={metrics.get('score', -9999):.1f} "
            f"reason={metrics.get('reject_reason')} "
            f"full={comp.get('likely_full_product')} "
            f"detail={comp.get('likely_detail')} "
            f"regions={metrics.get('regions', 0)} "
            f"bbox={metrics.get('bbox', 0):.3f} "
            f"url={used_url[:105]}"
        )

    if not fetched:
        if save_yupoo_element_screenshot(page, filename):
            return True, "v3_element_download_failed"
        return False, "v3_candidate_download_failed"

    collage_items = [
        x for x in fetched
        if x.get("image_class") == "COLLAGE"
    ]
    full_items = [
        x for x in fetched
        if x.get("image_class") == "FULL"
        and float(x.get("metrics", {}).get("score", -9999)) >= YUPOO_V3_MIN_FULL_SCORE
    ]
    intact_items = [
        x for x in fetched
        if x.get("image_class") == "INTACT"
    ]
    detail_items = [
        x for x in fetched
        if x.get("image_class") == "DETAIL"
    ]

    print(
        "[YUPOO V3 SUMMARY] "
        f"collage={len(collage_items)} full={len(full_items)} "
        f"intact={len(intact_items)} detail_rejected={len(detail_items)}"
    )

    # 1) Existing collage.
    collage_items.sort(
        key=lambda x: (
            int(x["metrics"].get("regions", 0)),
            float(x["metrics"].get("score", -9999)),
            -int(x["record"].get("order", 9999)),
        ),
        reverse=True,
    )
    for item in collage_items:
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v3-existing-collage"):
            print(
                f"[YUPOO V3 COLLAGE OK] order={item['record'].get('order')} "
                f"regions={item['metrics'].get('regions')} -> {filename}"
            )
            return True, "v3_existing_collage"

    # 2) Build grid from 2–6 distinct FULL images.
    distinct_full = _yupoo_v3_pick_distinct(full_items)
    if len(distinct_full) >= 2:
        path = TEMP_DIR / filename
        contents = [item["content"] for item in distinct_full]
        if compose_variant_grid(contents, path) and upload_drive(path, filename):
            orders = [item["record"].get("order") for item in distinct_full]
            print(
                f"[YUPOO V3 GRID OK] count={len(distinct_full)} "
                f"orders={orders} -> {filename}"
            )
            return True, f"v3_full_grid_{len(distinct_full)}"

    # 3) Best single FULL image.
    full_items.sort(
        key=lambda x: (
            float(x["metrics"].get("score", -9999)),
            -int(x["record"].get("order", 9999)),
        ),
        reverse=True,
    )
    for item in full_items:
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v3-full-product"):
            print(
                f"[YUPOO V3 FULL OK] order={item['record'].get('order')} "
                f"score={item['metrics'].get('score', -9999):.1f} -> {filename}"
            )
            return True, "v3_full_product"

    # 4) Best intact non-detail thumbnail.
    intact_items.sort(
        key=lambda x: (
            float(x["metrics"].get("score", -9999)),
            -int(x["record"].get("order", 9999)),
        ),
        reverse=True,
    )
    for item in intact_items:
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v3-intact-thumbnail"):
            print(
                f"[YUPOO V3 INTACT OK] order={item['record'].get('order')} "
                f"score={item['metrics'].get('score', -9999):.1f} -> {filename}"
            )
            return True, "v3_intact_thumbnail"

    # 5) Whole element fallback. DETAIL images remain excluded.
    if save_yupoo_element_screenshot(page, filename):
        return True, "v3_element_last_fallback"

    print(
        f"[YUPOO V3 FAIL] no complete/non-detail image; "
        f"detail candidates rejected={len(detail_items)}"
    )
    return False, "v3_no_complete_product_image"



# ================= YUPOO IMAGE POLICY V6.8 (RESILIENT CDN + AI BALANCE) =================
# Runtime override only: all existing routes, Sheets/Drive, cache, login and browser
# workflows remain unchanged. This policy fixes the V3 false-detail problem for
# shoes, apparel, bags, watches, hats, glasses, jewelry and accessories.

YUPOO_V4_MAX_PROBES = 48
YUPOO_V4_MAX_GRID_IMAGES = 6
YUPOO_V4_DUPLICATE_SIMILARITY = 0.975

_YUPOO_V4_PLACEHOLDER_TERMS = (
    "notaccess", "im_404", "/404.", "restricted", "error_567",
    "placeholder", "captcha", "qrcode", "qr-code", "loading", "spinner",
)

_YUPOO_V4_FULL_PROMPT_TERMS = (
    "a clear ecommerce product photo showing the complete product",
    "a full product visible in the image",
    "full product visible",
    "complete product",
    "whole product",
    "entire product",
    "a complete sneaker product photo",
    "a complete clothing product photo",
    "a full view of a shoe",
    "a full view of a garment",
    "a person clearly wearing the complete fashion product",
)

_YUPOO_V4_BAD_PROMPT_TERMS = (
    "size chart", "cropped partial product", "blurry low quality image",
    "packaging only", "logo only", "text only", "blank image",
)

# Packaging/label signals used only to stop box labels, barcodes and tags from
# becoming a last-resort product image. A full shoe/apparel image that merely
# includes a box is still allowed when the composition detector sees a full product.
_YUPOO_V4_PACKAGING_TERMS = (
    "packaging only", "box only", "shoe box", "shoebox", "box label",
    "size label", "barcode", "bar code", "sku label", "product code",
    "style code", "carton", "care label", "wash tag", "hangtag",
    "label closeup", "label close-up", "tag closeup", "tag close-up",
    "包装", "鞋盒", "盒标", "条形码", "吊牌", "洗标", "领标",
)



def _yupoo_visual_packaging_metrics(content: bytes) -> dict:
    """
    Detect packaging-only / box-label photos from pixels.

    This is deliberately conservative. One weak cue never rejects an image.
    It combines several independent cues:
      - barcode-like vertical stripe runs;
      - dense text/label edges inside a mostly flat, low-saturation rectangle;
      - long horizontal/vertical box-face boundaries;
      - low organic/color variation typical of a photographed carton or label.

    A normal full product may include a box and still pass because the detector
    requires multiple packaging cues to agree.
    """
    result = {
        "likely_packaging": False,
        "confidence": 0.0,
        "barcode_score": 0.0,
        "text_edge_score": 0.0,
        "line_score": 0.0,
        "flat_ratio": 0.0,
        "mean_saturation": 0.0,
        "reasons": [],
    }

    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img.thumbnail((192, 192), Image.LANCZOS)
        w, h = img.size
        if w < 80 or h < 80:
            return result

        px = img.load()
        gray = [[0] * w for _ in range(h)]
        sat_sum = 0.0
        flat_count = 0

        for y in range(h):
            for x in range(w):
                r, g, b = px[x, y]
                gray[y][x] = (299 * r + 587 * g + 114 * b) // 1000
                mx = max(r, g, b)
                mn = min(r, g, b)
                sat = 0.0 if mx == 0 else (mx - mn) / mx
                sat_sum += sat
                if mx - mn <= 22:
                    flat_count += 1

        total = max(1, w * h)
        mean_sat = sat_sum / total
        flat_ratio = flat_count / total

        # Pixel gradients. Text/barcodes create many sharp local transitions.
        gx = [[0] * w for _ in range(h)]
        gy = [[0] * w for _ in range(h)]
        for y in range(1, h - 1):
            for x in range(1, w - 1):
                gx[y][x] = abs(gray[y][x + 1] - gray[y][x - 1])
                gy[y][x] = abs(gray[y + 1][x] - gray[y - 1][x])

        # Barcode: repeated strong vertical transitions in the same horizontal band,
        # with noticeably more vertical than horizontal gradient energy.
        best_barcode = 0.0
        band_h = max(10, h // 8)
        for y0 in range(0, max(1, h - band_h + 1), max(4, band_h // 2)):
            y1 = min(h, y0 + band_h)
            strong_x = 0
            strong_y = 0
            transitions = 0
            samples = 0
            for y in range(y0, y1):
                prev = 0
                for x in range(1, w - 1):
                    vx = gx[y][x]
                    vy = gy[y][x]
                    is_strong = 1 if vx >= 55 else 0
                    strong_x += is_strong
                    strong_y += 1 if vy >= 55 else 0
                    if is_strong != prev:
                        transitions += 1
                    prev = is_strong
                    samples += 1
            if samples:
                vertical_density = strong_x / samples
                directional = strong_x / max(1, strong_y)
                transition_density = transitions / samples
                score = min(1.0, vertical_density * 7.0) * min(1.0, directional / 2.0) * min(1.0, transition_density * 8.0)
                best_barcode = max(best_barcode, score)

        # Dense small edges in the central 80% are typical of labels/text.
        x0, x1 = int(w * 0.10), int(w * 0.90)
        y0, y1 = int(h * 0.10), int(h * 0.90)
        edge_pixels = 0
        center_samples = 0
        for y in range(y0, y1):
            for x in range(x0, x1):
                if gx[y][x] >= 42 or gy[y][x] >= 42:
                    edge_pixels += 1
                center_samples += 1
        text_edge_score = edge_pixels / max(1, center_samples)

        # Long straight boundaries: count rows/columns where many pixels share
        # a strong gradient. Box faces and rectangular labels often produce these.
        strong_rows = 0
        for y in range(1, h - 1):
            count = sum(1 for x in range(1, w - 1) if gy[y][x] >= 48)
            if count >= w * 0.38:
                strong_rows += 1
        strong_cols = 0
        for x in range(1, w - 1):
            count = sum(1 for y in range(1, h - 1) if gx[y][x] >= 48)
            if count >= h * 0.38:
                strong_cols += 1
        line_score = min(1.0, (strong_rows + strong_cols) / 8.0)

        reasons = []
        confidence = 0.0

        if best_barcode >= 0.42:
            reasons.append("barcode_pattern")
            confidence += 0.62
        if text_edge_score >= 0.115 and flat_ratio >= 0.52:
            reasons.append("dense_label_text")
            confidence += 0.28
        if line_score >= 0.35 and flat_ratio >= 0.58:
            reasons.append("rectangular_box_face")
            confidence += 0.24
        if mean_sat <= 0.16 and flat_ratio >= 0.68 and text_edge_score >= 0.085:
            reasons.append("flat_low_color_packaging")
            confidence += 0.20

        # Require either a clear barcode or at least two agreeing non-barcode cues.
        non_barcode_reasons = [r for r in reasons if r != "barcode_pattern"]
        likely = (
            best_barcode >= 0.58
            or (best_barcode >= 0.42 and len(non_barcode_reasons) >= 1)
            or len(non_barcode_reasons) >= 2
        )

        result.update({
            "likely_packaging": bool(likely),
            "confidence": min(1.0, confidence),
            "barcode_score": best_barcode,
            "text_edge_score": text_edge_score,
            "line_score": line_score,
            "flat_ratio": flat_ratio,
            "mean_saturation": mean_sat,
            "reasons": reasons,
        })
        return result
    except Exception as e:
        print(f"[YUPOO VISUAL PACKAGING WARN] {e}")
        return result


def _yupoo_v4_url_is_placeholder(url: str) -> bool:
    low = (url or "").lower()
    return any(term in low for term in _YUPOO_V4_PLACEHOLDER_TERMS)


def _yupoo_v4_ai_prompt(metrics: dict) -> tuple[str, str, float | None]:
    ai_result = metrics.get("ai_result") or {}
    positive = str(ai_result.get("best_positive_prompt") or "").lower()
    negative = str(ai_result.get("best_negative_prompt") or "").lower()
    confidence = metrics.get("ai_confidence")
    try:
        confidence = float(confidence) if confidence is not None else None
    except Exception:
        confidence = None
    return positive, negative, confidence


def _yupoo_v4_classify(item: dict) -> str:
    """
    Balanced all-product classifier (V6.8).

    Principles:
    - high-confidence OpenCLIP full-product evidence can rescue soft bbox/touch errors;
    - packaging is rejected only with hard, agreeing evidence;
    - a negative CLIP prompt is context, not an automatic packaging verdict;
    - hard label/size-chart text remains a strong detail signal.
    """
    metrics = item.get("metrics", {}) or {}
    comp = metrics.get("composition", {}) or {}
    record = item.get("record", {}) or {}
    url = str(item.get("url") or record.get("src") or "")
    text = str(record.get("text") or "").lower()
    reason = str(metrics.get("reject_reason") or "")
    ratio = float(metrics.get("ratio", 1.0) or 1.0)
    bbox = float(metrics.get("bbox", comp.get("bbox_ratio", 1.0)) or 1.0)
    fg = float(metrics.get("fg", comp.get("foreground_ratio", 0.0)) or 0.0)
    touches = int(metrics.get("touches", comp.get("edge_touch_count", 4)) or 4)
    bw = float(comp.get("bbox_width_ratio", 1.0) or 1.0)
    bh = float(comp.get("bbox_height_ratio", 1.0) or 1.0)
    centered = bool(comp.get("centered"))
    regions = int(metrics.get("regions", 0) or 0)
    positive, negative, confidence = _yupoo_v4_ai_prompt(metrics)

    if _yupoo_v4_url_is_placeholder(url):
        return "REJECT"
    if reason == "invalid_bytes":
        return "REJECT"
    if ratio > 4.5 or ratio < 0.22:
        return "REJECT"

    hard_detail_terms = (
        "size chart", "sizechart", "measurement", "measurements",
        "wash tag", "care label", "neck tag", "hangtag",
        "barcode", "bar code", "box label", "sku label",
        "label closeup", "label close-up", "tag closeup", "tag close-up",
        "尺码", "尺寸", "洗标", "吊牌", "领标", "盒标", "条形码",
    )
    has_hard_detail_text = any(term in text for term in hard_detail_terms)
    has_detail_text = any(term in text for term in _YUPOO_V3_DETAIL_TERMS)
    has_packaging_text = any(term in text for term in _YUPOO_V4_PACKAGING_TERMS)

    ai_full = (
        confidence is not None
        and confidence >= 0.62
        and any(term in positive for term in _YUPOO_V4_FULL_PROMPT_TERMS)
    )
    ai_very_full = (
        confidence is not None
        and confidence >= 0.88
        and any(term in positive for term in _YUPOO_V4_FULL_PROMPT_TERMS)
    )

    # Best negative prompt alone must never equal a rejection. CLIP always returns
    # one 'best negative' prompt even when the positive class wins strongly.
    ai_negative_packaging = (
        confidence is not None
        and confidence <= 0.35
        and any(term in negative for term in _YUPOO_V4_PACKAGING_TERMS)
    )
    ai_bad = (
        confidence is not None
        and confidence <= 0.24
        and any(term in negative for term in _YUPOO_V4_BAD_PROMPT_TERMS)
    )

    visual_packaging = _yupoo_visual_packaging_metrics(item.get("content", b""))
    packaging_conf = float(visual_packaging.get("confidence", 0.0) or 0.0)
    barcode_score = float(visual_packaging.get("barcode_score", 0.0) or 0.0)
    text_edge_score = float(visual_packaging.get("text_edge_score", 0.0) or 0.0)
    visual_packaging_detected = bool(visual_packaging.get("likely_packaging"))

    # Hard packaging requires several agreeing cues. A normal shoe with laces/sole
    # can look barcode-like, therefore barcode alone is insufficient.
    hard_visual_packaging = (
        visual_packaging_detected
        and packaging_conf >= 0.92
        and barcode_score >= 0.76
        and text_edge_score >= 0.12
        and not ai_very_full
    )

    if visual_packaging_detected:
        print(
            "[YUPOO VISUAL PACKAGING] "
            f"order={record.get('order')} confidence={packaging_conf:.3f} "
            f"barcode={barcode_score:.3f} text_edges={text_edge_score:.3f} "
            f"hard={hard_visual_packaging} reasons={visual_packaging.get('reasons', [])}"
        )

    strip_crop = (bw >= 0.97 and bh <= 0.30) or (bh >= 0.97 and bw <= 0.30)
    strong_crop = (
        strip_crop
        or (
            bool(comp.get("likely_detail"))
            and bbox >= 0.965
            and touches >= 3
            and fg >= 0.84
        )
        or (
            bbox >= 0.985
            and touches >= 4
            and fg >= 0.78
            and not centered
        )
    )

    collage_like = (
        regions >= 3
        and not has_hard_detail_text
        and not hard_visual_packaging
        and not strong_crop
        and bbox <= 0.97
        and touches <= 2
        and fg <= 0.88
    )
    if collage_like:
        return "COLLAGE"

    if hard_visual_packaging:
        return "DETAIL"
    if has_packaging_text and has_hard_detail_text and not ai_very_full:
        return "DETAIL"
    if ai_negative_packaging and not ai_full:
        return "DETAIL"
    if has_hard_detail_text and not ai_very_full:
        return "DETAIL"
    if ai_bad and not ai_full:
        return "REJECT"

    # Crucial rescue: if OpenCLIP confidently sees a complete product, bbox=1.0,
    # touches=4, or a dark/lifestyle background are soft signals only.
    if ai_full:
        return "FULL"

    if bool(comp.get("likely_full_product")) and not strong_crop:
        return "FULL"

    if strong_crop:
        return "DETAIL"

    intact_candidate = (
        reason not in {"invalid_bytes", "analysis_error", "wide_logo_strip", "narrow_detail_strip"}
        and not has_hard_detail_text
        and not hard_visual_packaging
        and not ai_negative_packaging
        and bbox <= 0.985
        and touches <= 3
        and not (
            bool(comp.get("likely_detail")) and fg >= 0.90 and touches >= 3
        )
    )
    if intact_candidate:
        return "INTACT"

    # With no strong rejection evidence, keep a readable candidate as INTACT if
    # AI is unavailable. This avoids zero-result albums while still excluding
    # obvious labels/packaging/strip crops.
    if (
        confidence is None
        and reason not in {"invalid_bytes", "analysis_error", "wide_logo_strip", "narrow_detail_strip"}
        and not has_hard_detail_text
        and not hard_visual_packaging
        and not strip_crop
    ):
        return "INTACT"

    return "DETAIL"

def _yupoo_v4_rank(item: dict) -> tuple:
    metrics = item.get("metrics", {}) or {}
    image_class = item.get("image_class", "REJECT")
    positive, negative, confidence = _yupoo_v4_ai_prompt(metrics)
    class_priority = {"COLLAGE": 4, "FULL": 3, "INTACT": 2, "DETAIL": 1, "REJECT": 0}.get(image_class, 0)
    ai_full_bonus = 1 if any(t in positive for t in _YUPOO_V4_FULL_PROMPT_TERMS) else 0
    conf = confidence if confidence is not None else -1.0
    score = float(metrics.get("score", -9999) or -9999)
    order = int(item.get("record", {}).get("order", 9999))
    return (class_priority, ai_full_bonus, conf, score, -order)


def _yupoo_v4_pick_distinct(items, limit=YUPOO_V4_MAX_GRID_IMAGES):
    selected = []
    signatures = []
    for item in sorted(items, key=_yupoo_v4_rank, reverse=True):
        color_sig = _yupoo_v3_color_signature(item["content"])
        gray_sig = _image_gray_signature(item["content"])
        if color_sig is None:
            continue
        duplicate = False
        for old_color, old_gray in signatures:
            if (
                _yupoo_v3_color_similarity(color_sig, old_color) >= YUPOO_V4_DUPLICATE_SIMILARITY
                and _signature_similarity(gray_sig, old_gray) >= 0.985
            ):
                duplicate = True
                break
        if duplicate:
            continue
        selected.append(item)
        signatures.append((color_sig, gray_sig))
        if len(selected) >= limit:
            break
    return selected


def save_yupoo_element_screenshot(page, filename: str) -> bool:
    """V4 element fallback: choose the best readable product element, never 404/lock art."""
    if is_yupoo_blocked(page):
        print("[YUPOO V4 ELEMENT SKIP] page blocked")
        return False

    elements = collect_yupoo_visual_elements(page)
    ranked = []
    print(f"[YUPOO V4 ELEMENT] candidates={len(elements)}")

    for idx, el in enumerate(elements[:48], start=1):
        try:
            el.scroll_into_view_if_needed(timeout=4000)
            page.wait_for_timeout(120)
            info = el.evaluate("""
                el => ({
                    loaded: !!(el.complete && el.naturalWidth >= 100 && el.naturalHeight >= 100),
                    src: el.currentSrc || el.getAttribute('data-origin') ||
                         el.getAttribute('data-original') || el.getAttribute('data-src') ||
                         el.getAttribute('src') || '',
                    alt: el.getAttribute('alt') || '',
                    cls: el.getAttribute('class') || ''
                })
            """)
            if not info.get("loaded"):
                continue
            src = str(info.get("src") or "")
            if _yupoo_v4_url_is_placeholder(src):
                continue

            tmp = TEMP_DIR / f"_yupoo_v4_element_{idx}.png"
            el.screenshot(path=str(tmp), animations="disabled")
            if not tmp.exists() or tmp.stat().st_size < 3000:
                continue

            raw = tmp.read_bytes()
            rec = {
                "order": idx - 1,
                "text": f"{src} {info.get('alt','')} {info.get('cls','')}",
                "src": src,
            }
            metrics = _safe_yupoo_candidate_metrics(raw, rec)
            item = {"record": rec, "content": raw, "metrics": metrics, "url": src}
            image_class = _yupoo_v4_classify(item)
            item["image_class"] = image_class

            print(
                f"[YUPOO V4 ELEMENT SCORE] #{idx} class={image_class} "
                f"score={metrics.get('score', -9999):.1f} "
                f"ai={metrics.get('ai_confidence')} src={src[:100]}"
            )
            if image_class in {"COLLAGE", "FULL", "INTACT"}:
                ranked.append(item)
        except Exception as e:
            print(f"[YUPOO V4 ELEMENT WARN] #{idx} -> {e}")

    ranked.sort(key=_yupoo_v4_rank, reverse=True)
    for item in ranked:
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v4-element"):
            print(f"[YUPOO V4 ELEMENT OK] class={item['image_class']} -> {filename}")
            return True

    print("[YUPOO V4 ELEMENT FAIL] no readable product element")
    return False


def _capture_yupoo_record_element_bytes(page, record: dict):
    """
    Capture the exact rendered album <img> when photo.yupoo.com cannot be fetched
    through APIRequestContext/requests (for example transient DNS ENOTFOUND).

    The image is cloned into a temporary white overlay and enlarged up to its
    natural dimensions (capped at 900 px) so the selector evaluates the whole
    rendered product rather than a 150 px thumbnail crop.
    """
    dom_index = int(record.get("dom_index", -1) or -1)
    if dom_index < 0:
        return None

    overlay_id = "__yupoo_product_capture_overlay__"
    try:
        imgs = page.locator("img")
        if dom_index >= imgs.count():
            return None
        el = imgs.nth(dom_index)
        el.scroll_into_view_if_needed(timeout=5000)
        page.wait_for_timeout(180)

        info = el.evaluate("""
            el => ({
                complete: !!el.complete,
                nw: Number(el.naturalWidth || 0),
                nh: Number(el.naturalHeight || 0),
                src: el.currentSrc || el.getAttribute('data-origin') ||
                     el.getAttribute('data-original') || el.getAttribute('data-src') ||
                     el.getAttribute('src') || ''
            })
        """)
        if not info.get("complete") or int(info.get("nw") or 0) < 80 or int(info.get("nh") or 0) < 80:
            return None

        page.evaluate(
            """({index, overlayId}) => {
                const old = document.getElementById(overlayId);
                if (old) old.remove();
                const srcEl = document.querySelectorAll('img')[index];
                if (!srcEl) return false;
                const wrap = document.createElement('div');
                wrap.id = overlayId;
                Object.assign(wrap.style, {
                    position: 'fixed', left: '0', top: '0', zIndex: '2147483647',
                    background: '#fff', padding: '24px', margin: '0',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    width: '948px', height: '948px', overflow: 'hidden'
                });
                const img = srcEl.cloneNode(true);
                img.removeAttribute('srcset');
                img.removeAttribute('sizes');
                img.src = srcEl.currentSrc || srcEl.src;
                Object.assign(img.style, {
                    position: 'static', display: 'block', objectFit: 'contain',
                    width: 'auto', height: 'auto', maxWidth: '900px', maxHeight: '900px',
                    margin: '0', padding: '0', transform: 'none', opacity: '1',
                    visibility: 'visible', clip: 'auto'
                });
                wrap.appendChild(img);
                document.body.appendChild(wrap);
                return true;
            }""",
            {"index": dom_index, "overlayId": overlay_id},
        )

        overlay_img = page.locator(f"#{overlay_id} img").first
        try:
            overlay_img.wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(250)
        except Exception:
            pass

        tmp = TEMP_DIR / f"_yupoo_rendered_{record.get('order', dom_index)}.png"
        overlay_img.screenshot(path=str(tmp), animations="disabled")
        if not tmp.exists() or tmp.stat().st_size < 1200:
            return None
        raw = tmp.read_bytes()
        if not validate_product_image_bytes(raw, "yupoo-rendered-element"):
            return None
        print(
            f"[YUPOO RENDERED ELEMENT OK] order={record.get('order')} "
            f"natural={info.get('nw')}x{info.get('nh')} bytes={len(raw)}"
        )
        return raw
    except Exception as e:
        print(f"[YUPOO RENDERED ELEMENT WARN] order={record.get('order')} -> {e}")
        return None
    finally:
        try:
            page.evaluate("id => { const x=document.getElementById(id); if(x) x.remove(); }", overlay_id)
        except Exception:
            pass


def _yupoo_v68_ai_rescue_eligible(item: dict) -> bool:
    """Allow a strong complete-product AI result to rescue soft geometry errors."""
    metrics = item.get("metrics", {}) or {}
    record = item.get("record", {}) or {}
    text = str(record.get("text") or "").lower()
    positive, negative, confidence = _yupoo_v4_ai_prompt(metrics)
    if confidence is None or confidence < 0.72:
        return False
    if not any(term in positive for term in _YUPOO_V4_FULL_PROMPT_TERMS):
        return False
    if any(term in text for term in (
        "size chart", "sizechart", "wash tag", "care label", "neck tag",
        "hangtag", "barcode", "bar code", "box label", "sku label",
        "尺码", "洗标", "吊牌", "盒标", "条形码",
    )):
        return False
    visual = _yupoo_visual_packaging_metrics(item.get("content", b""))
    if (
        float(visual.get("confidence", 0.0) or 0.0) >= 0.95
        and float(visual.get("barcode_score", 0.0) or 0.0) >= 0.82
        and float(visual.get("text_edge_score", 0.0) or 0.0) >= 0.14
    ):
        return False
    return True


def select_and_save_yupoo_hero(page, context, url: str, filename: str) -> tuple[bool, str]:
    """
    V6.8 Yupoo selection.

    Priority is unchanged:
      existing collage -> grid of distinct FULL products -> best FULL -> INTACT ->
      strong-AI rescue -> element fallback.

    New resilience: when direct Yupoo CDN fetch fails, the exact already-rendered
    album image is captured and sent through the SAME classifier. This addresses
    albums that render normally in Chromium but fail through photo.yupoo.com API
    requests/DNS, without bypassing product-quality checks.
    """
    records = [
        rec for rec in collect_yupoo_gallery_records(page, url)
        if not any(_yupoo_v4_url_is_placeholder(u) for u in rec.get("urls", [])[:2])
    ]

    if not records:
        if save_yupoo_element_screenshot(page, filename):
            return True, "v68_element_no_records"
        return False, "v68_no_gallery_records"

    if len(records) <= YUPOO_V4_MAX_PROBES:
        probe_records = records
    else:
        early = list(range(min(24, len(records))))
        spread = [round(i * (len(records) - 1) / 23) for i in range(24)]
        positions = sorted(set(early + spread))[:YUPOO_V4_MAX_PROBES]
        probe_records = [records[i] for i in positions]

    fetched = []
    seen_urls = set()

    for rec in probe_records:
        content = None
        used_url = ""
        source_mode = "network"

        for img_url in rec.get("urls", [])[:8]:
            variants = _yupoo_image_url_variants(img_url)
            if all(v in seen_urls for v in variants):
                continue
            for v in variants:
                seen_urls.add(v)
            content = fetch_image_bytes_with_browser_context(context, img_url, url)
            if content:
                used_url = img_url
                break

        # Critical fallback for DNS/CDN/API failures: use the browser-rendered image.
        if not content:
            content = _capture_yupoo_record_element_bytes(page, rec)
            if content:
                used_url = str(rec.get("src") or "")
                source_mode = "rendered"

        if not content:
            continue

        metrics = _safe_yupoo_candidate_metrics(content, rec)
        item = {
            "record": rec,
            "content": content,
            "url": used_url,
            "metrics": metrics,
            "source_mode": source_mode,
        }
        image_class = _yupoo_v4_classify(item)
        item["image_class"] = image_class
        fetched.append(item)

        positive, negative, confidence = _yupoo_v4_ai_prompt(metrics)
        print(
            f"[YUPOO V6.8 CLASSIFY] order={rec.get('order')} class={image_class} "
            f"source={source_mode} score={metrics.get('score', -9999):.1f} "
            f"ai={confidence} positive={positive[:55]} "
            f"reason={metrics.get('reject_reason')} bbox={metrics.get('bbox', 0):.3f} "
            f"url={used_url[:95]}"
        )

    if not fetched:
        if save_yupoo_element_screenshot(page, filename):
            return True, "v68_element_all_fetch_failed"
        return False, "v68_candidate_fetch_and_render_failed"

    collage_items = [x for x in fetched if x.get("image_class") == "COLLAGE"]
    full_items = [x for x in fetched if x.get("image_class") == "FULL"]
    intact_items = [x for x in fetched if x.get("image_class") == "INTACT"]
    detail_items = [x for x in fetched if x.get("image_class") == "DETAIL"]
    reject_items = [x for x in fetched if x.get("image_class") == "REJECT"]

    print(
        "[YUPOO V6.8 SUMMARY] "
        f"fetched={len(fetched)} collage={len(collage_items)} full={len(full_items)} "
        f"intact={len(intact_items)} detail={len(detail_items)} reject={len(reject_items)} "
        f"rendered={sum(1 for x in fetched if x.get('source_mode') == 'rendered')}"
    )

    for item in sorted(collage_items, key=_yupoo_v4_rank, reverse=True):
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v68-existing-collage"):
            return True, "v68_existing_collage"

    distinct_full = _yupoo_v4_pick_distinct(full_items)
    if len(distinct_full) >= 2:
        path = TEMP_DIR / filename
        if compose_variant_grid([x["content"] for x in distinct_full], path) and upload_drive(path, filename):
            return True, f"v68_full_grid_{len(distinct_full)}"

    for item in sorted(full_items, key=_yupoo_v4_rank, reverse=True):
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v68-full-product"):
            return True, "v68_full_product"

    for item in sorted(intact_items, key=_yupoo_v4_rank, reverse=True):
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v68-intact"):
            return True, "v68_intact"

    # If geometry wrongly classified every photo as DETAIL, strong OpenCLIP full-
    # product evidence gets one final chance. Packaging/labels are still blocked.
    ai_rescue = [x for x in fetched if _yupoo_v68_ai_rescue_eligible(x)]
    ai_rescue.sort(key=_yupoo_v4_rank, reverse=True)
    for item in ai_rescue:
        if _save_yupoo_bytes(item["content"], filename, "yupoo-v68-ai-rescue"):
            print(
                f"[YUPOO V6.8 AI RESCUE OK] order={item['record'].get('order')} "
                f"ai={item['metrics'].get('ai_confidence')}"
            )
            return True, "v68_ai_full_rescue"

    if save_yupoo_element_screenshot(page, filename):
        return True, "v68_element_last_fallback"

    return False, "v68_no_valid_product_image"

# ================= YUPOO CATEGORY POLICY V5 (COLLECTION GRID) =================
# Adds category-page support without changing the existing album/store/article flow.
# Yupoo album links keep using the V4 selector above.
# Yupoo category links collect representative album thumbnails and build one grid image.

YUPOO_V5_CATEGORY_MAX_ITEMS = 36
YUPOO_V5_CATEGORY_WAIT_SEC = 35
YUPOO_V5_CATEGORY_STABLE_ROUNDS = 3


def is_yupoo_category_url(url: str) -> bool:
    """Return True only for Yupoo category collection URLs."""
    try:
        return is_yupoo(url) and re.search(r"/categories/[^/?#]+", urlparse(url).path, re.I) is not None
    except Exception:
        return False


def parse_yupoo_category_key(url: str) -> str:
    """Stable Drive filename key for one Yupoo category."""
    try:
        m = re.search(r"/categories/([^/?#]+)", urlparse(url).path, re.I)
        if m:
            return re.sub(r"[^a-zA-Z0-9_-]+", "-", m.group(1)).strip("-")
    except Exception:
        pass
    return parse_yupoo_key(url)


def _collect_yupoo_category_cards(page, base_url: str):
    """Collect album href + representative thumbnail from a rendered category page."""
    try:
        raw = page.evaluate(r"""
        () => {
          const out = [];
          const seen = new Set();
          const anchors = Array.from(document.querySelectorAll('a[href*="/albums/"]'));

          for (const a of anchors) {
            const href = a.getAttribute('href') || '';
            if (!href || seen.has(href)) continue;

            let img = a.querySelector('img');
            if (!img) {
              const card = a.closest('li, article, figure, .album, .showindex__children, .showindex__children-item, div');
              if (card) img = card.querySelector('img');
            }
            if (!img) continue;

            const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
            const srcsetUrls = srcset.split(',').map(x => x.trim().split(/\s+/)[0]).filter(Boolean);
            const urls = [
              img.getAttribute('data-origin'),
              img.getAttribute('data-original'),
              img.getAttribute('data-large'),
              img.getAttribute('data-zoom-image'),
              img.getAttribute('data-src'),
              img.currentSrc,
              img.getAttribute('src'),
              ...srcsetUrls.reverse(),
            ].filter(Boolean);

            const r = img.getBoundingClientRect();
            const nw = Number(img.naturalWidth || 0);
            const nh = Number(img.naturalHeight || 0);
            if (nw < 80 || nh < 80) continue;

            seen.add(href);
            out.push({
              href,
              urls,
              naturalWidth: nw,
              naturalHeight: nh,
              displayWidth: Number(r.width || 0),
              displayHeight: Number(r.height || 0),
              alt: img.getAttribute('alt') || '',
              cls: img.getAttribute('class') || '',
              text: (a.innerText || a.closest('li, article, figure, div')?.innerText || '').slice(0, 220),
            });
          }
          return out;
        }
        """)
    except Exception as e:
        print(f"[YUPOO V5 CATEGORY COLLECT ERROR] {e}")
        return []

    cards = []
    seen_album = set()
    for item in raw or []:
        album_url = abs_url(base_url, str(item.get("href") or ""))
        if not album_url or "/albums/" not in album_url or album_url in seen_album:
            continue

        image_urls = []
        for u in item.get("urls") or []:
            full = abs_url(base_url, str(u or ""))
            if not full or not full.startswith("http"):
                continue
            if _yupoo_v4_url_is_placeholder(full) or is_bad_image_src(full):
                continue
            if full not in image_urls:
                image_urls.append(full)

        if not image_urls:
            continue

        seen_album.add(album_url)
        cards.append({
            "album_url": album_url,
            "urls": image_urls,
            "src": image_urls[0],
            "natural_width": _safe_int(item.get("naturalWidth")),
            "natural_height": _safe_int(item.get("naturalHeight")),
            "display_width": float(item.get("displayWidth") or 0),
            "display_height": float(item.get("displayHeight") or 0),
            "text": f"{item.get('alt','')} {item.get('cls','')} {item.get('text','')}".lower(),
            "order": len(cards),
        })

    print(f"[YUPOO V5 CATEGORY CARDS] {len(cards)}")
    return cards


def wait_and_collect_yupoo_category_cards(page, base_url: str, timeout_sec: int = YUPOO_V5_CATEGORY_WAIT_SEC):
    """Scroll a lazy-loaded category until album count stabilizes, then return all cards."""
    deadline = time.time() + max(8, int(timeout_sec))
    best_cards = []
    last_count = -1
    stable_rounds = 0

    while time.time() < deadline:
        if is_yupoo_blocked(page):
            print("[YUPOO V5 CATEGORY WAIT] page blocked")
            return []

        cards = _collect_yupoo_category_cards(page, base_url)
        if len(cards) > len(best_cards):
            best_cards = cards

        count_now = len(cards)
        if count_now == last_count and count_now > 0:
            stable_rounds += 1
        else:
            stable_rounds = 0
            last_count = count_now

        print(
            f"[YUPOO V5 CATEGORY WAIT] albums={count_now} "
            f"best={len(best_cards)} stable={stable_rounds}/{YUPOO_V5_CATEGORY_STABLE_ROUNDS}"
        )

        if stable_rounds >= YUPOO_V5_CATEGORY_STABLE_ROUNDS:
            break

        try:
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(1100)
        except Exception:
            try:
                page.mouse.wheel(0, 1800)
                page.wait_for_timeout(1100)
            except Exception:
                pass

    try:
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(400)
    except Exception:
        pass

    return best_cards


def _select_category_sample(cards, limit: int = YUPOO_V5_CATEGORY_MAX_ITEMS):
    """Deterministically represent the beginning, middle and end of a large category."""
    n = len(cards)
    if n <= limit:
        return list(cards)

    # Keep the first six newest/most prominent albums, then spread across the rest.
    first_count = min(6, limit)
    indices = list(range(first_count))
    remaining = limit - len(indices)
    start = first_count
    end = n - 1

    if remaining > 0 and end >= start:
        if remaining == 1:
            indices.append((start + end) // 2)
        else:
            for i in range(remaining):
                idx = round(start + i * (end - start) / (remaining - 1))
                indices.append(idx)

    # De-dupe while preserving intended order.
    out = []
    seen = set()
    for idx in indices:
        idx = max(0, min(n - 1, int(idx)))
        if idx not in seen:
            seen.add(idx)
            out.append(cards[idx])

    # Fill any rounding gaps from left to right.
    if len(out) < limit:
        for idx, card in enumerate(cards):
            if idx in seen:
                continue
            out.append(card)
            seen.add(idx)
            if len(out) >= limit:
                break

    return out[:limit]


def compose_yupoo_category_grid(contents, output_path: Path, total_count: int) -> bool:
    """Create an adaptive 3x3–6x6 collection grid and add a count badge when truncated."""
    try:
        images = []
        for content in contents[:YUPOO_V5_CATEGORY_MAX_ITEMS]:
            img = Image.open(io.BytesIO(content)).convert("RGB")
            images.append(img)

        n = len(images)
        if n < 2:
            return False

        if n <= 9:
            cols = 3
        elif n <= 16:
            cols = 4
        elif n <= 25:
            cols = 5
        else:
            cols = 6
        rows = (n + cols - 1) // cols

        cell = 220
        gap = 12
        canvas_w = cols * cell + (cols + 1) * gap
        canvas_h = rows * cell + (rows + 1) * gap
        canvas = Image.new("RGB", (canvas_w, canvas_h), "white")

        for i, img in enumerate(images):
            # Preserve the complete thumbnail; no crop.
            img.thumbnail((cell - 16, cell - 16), Image.LANCZOS)
            col = i % cols
            row = i // cols
            x = gap + col * cell + (cell - img.width) // 2
            y = gap + row * cell + (cell - img.height) // 2
            canvas.paste(img, (x, y))

        if total_count > n:
            from PIL import ImageDraw, ImageFont
            draw = ImageDraw.Draw(canvas)
            label = f"+{total_count - n} more"
            try:
                font = ImageFont.truetype("arial.ttf", max(18, cell // 9))
            except Exception:
                font = ImageFont.load_default()

            bbox = draw.textbbox((0, 0), label, font=font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            pad_x = 14
            pad_y = 9
            x2 = canvas_w - gap
            y2 = canvas_h - gap
            x1 = x2 - tw - pad_x * 2
            y1 = y2 - th - pad_y * 2
            draw.rounded_rectangle((x1, y1, x2, y2), radius=12, fill=(20, 20, 20))
            draw.text((x1 + pad_x, y1 + pad_y), label, fill="white", font=font)

        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=88, optimize=False, progressive=False, subsampling=0)
        raw = buf.getvalue()
        if not validate_product_image_bytes(raw, "yupoo-v5-category-grid"):
            return False
        return normalize_and_save_yupoo_img(raw, output_path)
    except Exception as e:
        print(f"[YUPOO V5 CATEGORY GRID ERROR] {e}")
        return False


def _run_yupoo_category_attempt(url: str, filename: str, password: str, headless: bool) -> tuple[bool, str]:
    """Open one category, collect album thumbnails, compose and upload its representative grid."""
    p = None
    context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(16000)
        print(f"[YUPOO V5 CATEGORY {mode} OPEN] {url}")

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=70000)
        except Exception as e:
            print(f"[YUPOO V5 CATEGORY {mode} GOTO WARN] {e}")
        page.wait_for_timeout(2200)

        if is_page_locked(page) and (password or "").strip():
            print(f"[YUPOO V5 CATEGORY {mode}] trying password")
            try_fill_password(page, password.strip())
            page.wait_for_timeout(1800)

        if is_yupoo_restricted_page(page):
            save_debug_page(page, f"category_restricted_{mode.lower()}_{filename}.png")
            return False, "restricted_567"
        if is_page_locked(page):
            return False, "password_locked"

        cards = wait_and_collect_yupoo_category_cards(page, url)
        if not cards:
            save_debug_page(page, f"category_no_cards_{mode.lower()}_{filename}.png")
            return False, "category_no_album_cards"

        selected_cards = _select_category_sample(cards)
        contents = []
        used_albums = []

        for card in selected_cards:
            content = None
            for img_url in card.get("urls", [])[:6]:
                if _yupoo_v4_url_is_placeholder(img_url):
                    continue
                content = fetch_image_bytes_with_browser_context(context, img_url, url)
                if content:
                    break
            if content:
                contents.append(content)
                used_albums.append(card.get("album_url"))

        print(
            f"[YUPOO V5 CATEGORY FETCH] total_albums={len(cards)} "
            f"selected={len(selected_cards)} downloaded={len(contents)}"
        )

        if len(contents) < 2:
            return False, "category_not_enough_thumbnails"

        path = TEMP_DIR / filename
        if not compose_yupoo_category_grid(contents, path, len(cards)):
            return False, "category_grid_compose_failed"
        if not upload_drive(path, filename):
            return False, "category_grid_upload_failed"

        mark_profile_saved()
        mark_domain_unlocked(url)
        remember_image_cache(url, filename)
        print(
            f"[YUPOO V5 CATEGORY OK] albums={len(cards)} tiles={len(contents)} "
            f"-> {filename}"
        )
        return True, f"v5_category_grid_{len(contents)}_of_{len(cards)}"

    except Exception as e:
        print(f"[YUPOO V5 CATEGORY {mode} ERROR] {url} -> {e}")
        return False, f"category_browser_error:{e}"
    finally:
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass


def download_yupoo_category(url: str, filename: str, password: str = "") -> bool:
    """Automatic category flow: headless first, visible fallback second."""
    ok, reason = _run_yupoo_category_attempt(url, filename, password, headless=True)
    if ok:
        return True

    print(f"[YUPOO V5 CATEGORY VISIBLE FALLBACK] headless_reason={reason}")
    ok, visible_reason = _run_yupoo_category_attempt(url, filename, password, headless=False)
    if ok:
        return True

    print(f"[YUPOO V5 CATEGORY FINAL FAIL] reason={visible_reason} | url={url}")
    return False


# Preserve the complete V4 process flow and intercept only Yupoo category URLs.
_process_v4_all_existing_modes = process


def process(url: str, password: str = "") -> bool:
    try:
        if is_yupoo_category_url(url):
            print("[MODE] YUPOO CATEGORY V5")
            filename = f"{parse_yupoo_category_key(url)}.jpg"
            ok = download_yupoo_category(url, filename, password)
            if ok:
                remember_image_cache(url, filename)
            return ok

        return _process_v4_all_existing_modes(url, password)
    except Exception as e:
        print(f"[PROCESS V5 ERROR] {url} -> {e}")
        return False



# ================= STOCKX ONLY HANDLER V6.6 (BALANCED / ISOLATED) =================
# IMPORTANT:
# - This block intercepts StockX only.
# - It does not modify Yupoo album/category/password/AI selection logic.
# - It handles newer StockX React/Next pages, visible challenge pages, escaped JSON
#   image URLs, browser performance resources, direct CDN downloads and element screenshots.

STOCKX_HOST = "stockx.com"
STOCKX_IMAGE_HOST_TERMS = (
    "images.stockx.com",
    "stockx-assets.imgix.net",
    "media.stockx.com",
    "images.ctfassets.net",
)


def is_stockx_url(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower().split(":")[0]
        return host == STOCKX_HOST or host.endswith("." + STOCKX_HOST)
    except Exception:
        return False


def _stockx_slug_tokens(url: str):
    try:
        slug = urlparse(url).path.strip("/").split("/")[-1].lower()
        stop = {"air", "jordan", "nike", "adidas", "the", "and", "men", "women", "gs"}
        return [t for t in re.split(r"[^a-z0-9]+", slug) if len(t) >= 3 and t not in stop]
    except Exception:
        return []


def _stockx_clean_candidate_url(value: str, base_url: str = "") -> str:
    try:
        import html as _html
        value = _html.unescape(str(value or "").strip().strip('"').strip("'"))
        value = value.replace("\\u002F", "/").replace("\\u002f", "/")
        value = value.replace("\\/", "/").replace("&amp;", "&")
        value = value.rstrip('\\,;})]')
        if value.startswith("//"):
            value = "https:" + value
        elif value.startswith("/"):
            value = abs_url(base_url, value)
        elif not value.startswith("http"):
            value = abs_url(base_url, value)
        return value
    except Exception:
        return ""


def _stockx_bad_candidate(url: str) -> bool:
    low = (url or "").lower()
    bad = (
        "logo", "favicon", "sprite", "icon", "avatar", "placeholder",
        "loading", "spinner", "captcha",
        "payment", "trust", "badge", "size-chart", "sizechart", "flag-",
        "country", "avatar", "profile", "newsroom", "sell-now", "gift-card",
    )
    if not url.startswith("http") or any(term in low for term in bad):
        return True
    if any(ext in low for ext in (".svg", ".gif", ".ico", ".mp4", ".webm")):
        return True
    return False


def _stockx_candidate_score(url: str, page_url: str, source: str = "", width: int = 0, height: int = 0) -> float:
    if _stockx_bad_candidate(url):
        return -999999.0

    low = url.lower()
    source_low = (source or "").lower()
    score = 0.0

    if "images.stockx.com" in low:
        score += 1800
    elif "stockx-assets.imgix.net" in low:
        score += 1500
    elif "media.stockx.com" in low:
        score += 1350
    elif "images.ctfassets.net" in low:
        score += 850

    if any(ext in low for ext in (".jpg", ".jpeg", ".png", ".webp", ".avif")):
        score += 350
    if any(term in source_low for term in ("product", "gallery", "media", "picture", "json", "meta", "performance")):
        score += 260
    if any(term in low for term in ("product", "gallery", "media", "shoe", "sneaker", "jordan")):
        score += 180

    slug_hits = sum(1 for token in _stockx_slug_tokens(page_url) if token in low)
    score += slug_hits * 190

    try:
        w = max(0, int(width or 0))
        h = max(0, int(height or 0))
        score += min(w, 2000) * min(h, 2000) / 1400.0
        if w >= 600 and h >= 400:
            score += 220
    except Exception:
        pass

    if any(term in low for term in ("thumb", "thumbnail")):
        score -= 80
    if any(term in low for term in ("w=16", "w=32", "w=64", "width=64", "height=64")):
        score -= 600
    return score


def _stockx_visible_blocked(page) -> bool:
    """Use visible challenge signals only; normal StockX scripts may contain captcha words."""
    try:
        selectors = [
            'iframe[src*="captcha"]', 'iframe[src*="challenge"]',
            '[id*="captcha"]', '[class*="captcha"]',
            '[data-testid*="challenge"]', '[data-testid*="captcha"]',
        ]
        for sel in selectors:
            try:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible(timeout=800):
                    return True
            except Exception:
                pass

        try:
            visible = page.locator("body").inner_text(timeout=2500).lower()[:7000]
        except Exception:
            visible = ""
        phrases = (
            "verify you are human", "checking your browser", "attention required",
            "access denied", "unusual traffic", "complete the security check",
            "press and hold", "temporarily blocked",
        )
        return any(p in visible for p in phrases)
    except Exception:
        return False


def _stockx_prepare_page(page):
    try:
        for text in ("Accept All", "Accept", "I Agree", "Got it", "OK"):
            try:
                btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(text)}$", re.I)).first
                if btn.count() and btn.is_visible(timeout=500):
                    btn.click(timeout=1200)
                    page.wait_for_timeout(400)
                    break
            except Exception:
                pass
    except Exception:
        pass

    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    try:
        for y in (0, 450, 950, 1500, 0):
            page.evaluate("y => window.scrollTo(0, y)", y)
            page.wait_for_timeout(850)
    except Exception:
        pass


def _collect_stockx_candidates(page, base_url: str):
    candidates = []

    def add(src, source="", width=0, height=0):
        try:
            src = _stockx_clean_candidate_url(src, base_url)
            score = _stockx_candidate_score(src, base_url, source, width, height)
            if score <= -999000:
                return
            candidates.append({
                "src": src,
                "source": source,
                "width": _safe_int(width),
                "height": _safe_int(height),
                "score": score,
            })
        except Exception:
            pass

    try:
        html_text = page.content()
        for c in extract_metadata_image_urls_from_html(html_text, base_url):
            add(c.get("src"), "meta:" + str(c.get("source") or ""))

        # Supports plain, escaped-slash and unicode-escaped URLs in Next/React JSON.
        patterns = [
            r'https?://images\.stockx\.com/[^"\'<>\s\\]+',
            r'https?:\\/\\/images\.stockx\.com\\/[^"\'<>\s]+',
            r'https?://stockx-assets\.imgix\.net/[^"\'<>\s\\]+',
            r'https?:\\/\\/stockx-assets\.imgix\.net\\/[^"\'<>\s]+',
            r'https?://media\.stockx\.com/[^"\'<>\s\\]+',
            r'https?://images\.ctfassets\.net/[^"\'<>\s\\]+',
        ]
        for pattern in patterns:
            for match in re.findall(pattern, html_text, flags=re.I):
                add(match, "json/raw")
    except Exception as e:
        print(f"[STOCKX META COLLECT WARN] {e}")

    try:
        raw = page.evaluate(r"""
        () => {
          const out = [];
          const add = (src, source, w, h) => {
            if (src) out.push({src, source, width: Number(w || 0), height: Number(h || 0)});
          };

          const selectors = [
            'meta[property="og:image"]', 'meta[property="og:image:secure_url"]',
            'meta[name="twitter:image"]', 'meta[itemprop="image"]',
            '[data-testid*="product"] img', '[data-testid*="media"] img',
            '[data-testid*="gallery"] img', '[data-component*="Product"] img',
            '[class*="ProductMedia"] img', '[class*="product-media"] img',
            '[class*="productMedia"] img', '[class*="Gallery"] img',
            '[class*="gallery"] img', 'picture img', 'picture source', 'main img'
          ];

          for (const selector of selectors) {
            let nodes = [];
            try { nodes = Array.from(document.querySelectorAll(selector)); } catch (e) {}
            for (const el of nodes) {
              const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
              const w = el.naturalWidth || el.width || rect.width || 0;
              const h = el.naturalHeight || el.height || rect.height || 0;
              for (const attr of ['content','src','data-src','data-original','data-large_image','data-zoom-image']) {
                add(el.getAttribute && el.getAttribute(attr), 'dom:' + selector + ':' + attr, w, h);
              }
              add(el.currentSrc, 'dom:' + selector + ':currentSrc', w, h);
              const srcset = (el.getAttribute && (el.getAttribute('srcset') || el.getAttribute('data-srcset'))) || '';
              for (const part of srcset.split(',')) add(part.trim().split(/\s+/)[0], 'dom:' + selector + ':srcset', w, h);
            }
          }

          try {
            for (const entry of performance.getEntriesByType('resource')) {
              add(entry.name, 'performance:' + (entry.initiatorType || ''), 0, 0);
            }
          } catch (e) {}
          return out;
        }
        """)
        for item in raw or []:
            add(item.get("src"), item.get("source") or "dom", item.get("width") or 0, item.get("height") or 0)
    except Exception as e:
        print(f"[STOCKX DOM/PERFORMANCE COLLECT WARN] {e}")

    seen = set()
    out = []
    for c in candidates:
        key = c["src"].split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        out.append(c)

    out.sort(key=lambda x: x["score"], reverse=True)
    print(f"[STOCKX CANDIDATES V6.6] {len(out)}")
    for c in out[:12]:
        print(f"[STOCKX CANDIDATE] score={c['score']:.1f} source={c['source']} size={c['width']}x{c['height']} url={c['src'][:180]}")
    return out


def _save_stockx_bytes(body: bytes, filename: str, label: str) -> bool:
    """Balanced StockX image saver.

    StockX often serves compressed WebP/AVIF thumbnails or transparent product
    images that the generic placeholder detector can mistake for empty. This
    saver validates readability first, then only rejects truly tiny/uniform art.
    Small-but-real product images are upscaled before the normal blob-safe save.
    """
    try:
        if not body or len(body) < 1200:
            print(f"[STOCKX SAVE REJECT] {label}: too few bytes={len(body) if body else 0}")
            return False

        img = Image.open(io.BytesIO(body)).convert("RGB")
        w, h = img.size
        if w < 100 or h < 100:
            print(f"[STOCKX SAVE REJECT] {label}: too small {w}x{h}")
            return False

        # Reject only genuinely blank/near-uniform images. Do not use the stricter
        # lock-placeholder rule here because transparent/white StockX renders are valid.
        sample = img.copy()
        sample.thumbnail((96, 96), Image.LANCZOS)
        pixels = list(sample.getdata())
        if not pixels:
            return False
        unique = len(set(pixels))
        luminances = [(r * 299 + g * 587 + b * 114) // 1000 for r, g, b in pixels]
        spread = max(luminances) - min(luminances)
        if unique < 12 and spread < 10:
            print(f"[STOCKX SAVE REJECT] {label}: near-uniform unique={unique} spread={spread}")
            return False

        # Upscale valid thumbnails so the existing normalizer accepts them.
        if w < MIN_GOOD_WIDTH or h < MIN_GOOD_HEIGHT:
            scale = max(MIN_GOOD_WIDTH / max(1, w), MIN_GOOD_HEIGHT / max(1, h))
            img = img.resize((max(MIN_GOOD_WIDTH, round(w * scale)),
                              max(MIN_GOOD_HEIGHT, round(h * scale))), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=88, optimize=False, progressive=False, subsampling=0)
            body = buf.getvalue()
            print(f"[STOCKX UPSCALE] {label}: {w}x{h} -> {img.width}x{img.height}")

        path = TEMP_DIR / filename
        if not normalize_and_save_img(body, path):
            return False
        print(f"[STOCKX SAVE OK] {label} {w}x{h} -> {filename}")
        return upload_drive(path, filename)
    except Exception as e:
        print(f"[STOCKX SAVE FAIL] {label} -> {e}")
        return False


def _download_stockx_candidate(context, page, img_url: str, referer_url: str, filename: str) -> bool:
    headers = {
        "Referer": referer_url,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    try:
        print(f"[STOCKX DOWNLOAD] {img_url}")
        response = context.request.get(img_url, headers=headers, timeout=REQUEST_TIMEOUT * 1000)
        body = response.body()
        ctype = (response.headers.get("content-type") or "").lower()
        print(f"[STOCKX DOWNLOAD DEBUG] status={response.status} ctype={ctype} bytes={len(body)}")
        if response.status == 200 and "text/html" not in ctype:
            if _save_stockx_bytes(body, filename, "browser-context"):
                return True
    except Exception as e:
        print(f"[STOCKX DOWNLOAD WARN] context request -> {e}")

    # CDN fallback with normal requests and browser-like headers.
    try:
        r = requests.get(img_url, headers={**make_headers_for_url(img_url), "Referer": referer_url}, timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        print(f"[STOCKX REQUESTS DEBUG] status={r.status_code} ctype={ctype} bytes={len(r.content)}")
        if r.status_code == 200 and "text/html" not in ctype:
            if _save_stockx_bytes(r.content, filename, "requests-cdn"):
                return True
    except Exception as e:
        print(f"[STOCKX REQUESTS WARN] {e}")

    # Last direct-CDN fallback: render the image URL in the same browser profile.
    try:
        img_page = context.new_page()
        img_page.set_default_timeout(12000)
        img_page.goto(img_url, wait_until="domcontentloaded", timeout=35000)
        img_page.wait_for_timeout(1200)
        el = img_page.locator("img").first
        if el.count():
            path = TEMP_DIR / filename
            el.screenshot(path=str(path), animations="disabled")
            raw = path.read_bytes()
            img_page.close()
            return _save_stockx_bytes(raw, filename, "rendered-cdn-image")
        img_page.close()
    except Exception as e:
        print(f"[STOCKX RENDER IMAGE WARN] {e}")
    return False


def _stockx_element_score(el, page_url: str) -> float:
    try:
        box = el.bounding_box()
        if not box:
            return -999999.0
        w = float(box.get("width") or 0)
        h = float(box.get("height") or 0)
        if w < 140 or h < 120:
            return -999999.0
        src = _image_src_from_element(el) or ""
        alt = (el.get_attribute("alt") or "").lower()
        cls = (el.get_attribute("class") or "").lower()
        joined = f"{src.lower()} {alt} {cls}"
        if any(t in joined for t in ("logo", "icon", "avatar", "placeholder", "captcha")):
            return -999999.0
        score = w * h
        if any(host in joined for host in STOCKX_IMAGE_HOST_TERMS):
            score += 650000
        score += sum(1 for token in _stockx_slug_tokens(page_url) if token in joined) * 120000
        if any(t in joined for t in ("product", "gallery", "media", "shoe", "sneaker", "jordan")):
            score += 180000
        if 0.60 <= (w / max(1.0, h)) <= 2.2:
            score += 60000
        return score
    except Exception:
        return -999999.0


def _screenshot_stockx_product(page, filename: str, page_url: str) -> bool:
    selectors = [
        'main [data-testid*="product"] picture img', 'main [data-testid*="product"] img',
        'main [data-testid*="media"] img', 'main [data-testid*="gallery"] img',
        'main [data-component*="Product"] img', 'main [class*="ProductMedia"] img',
        'main [class*="product-media"] img', 'main [class*="Gallery"] img',
        'main img[src*="images.stockx.com"]', 'main picture img', 'main img'
    ]
    ranked, seen = [], set()
    for selector in selectors:
        try:
            loc = page.locator(selector)
            for i in range(min(loc.count(), 100)):
                el = loc.nth(i)
                try:
                    box = el.bounding_box()
                    src = _image_src_from_element(el) or ""
                    key = (round(float((box or {}).get("width") or 0)), round(float((box or {}).get("height") or 0)), src[:180])
                    if key in seen:
                        continue
                    seen.add(key)
                    score = _stockx_element_score(el, page_url)
                    if score > -999000:
                        ranked.append((score, el))
                except Exception:
                    pass
        except Exception:
            pass

    ranked.sort(key=lambda x: x[0], reverse=True)
    print(f"[STOCKX SCREENSHOT ELEMENTS V6.6] {len(ranked)}")
    for idx, (score, el) in enumerate(ranked[:16], 1):
        try:
            el.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(350)
            path = TEMP_DIR / filename
            el.screenshot(path=str(path), animations="disabled")
            raw = path.read_bytes()
            if _save_stockx_bytes(raw, filename, f"element-{idx}"):
                print(f"[STOCKX ELEMENT SCREENSHOT OK] #{idx} score={score:.1f}")
                return True
        except Exception as e:
            print(f"[STOCKX ELEMENT SCREENSHOT WARN] #{idx} -> {e}")

    # Product media container, then viewport crop around largest product image.
    for selector in ('main [data-testid*="product-media"]', 'main [data-testid*="gallery"]', 'main [class*="ProductMedia"]', 'main [class*="product-media"]'):
        try:
            loc = page.locator(selector)
            for i in range(min(loc.count(), 12)):
                el = loc.nth(i)
                box = el.bounding_box()
                if not box or box.get("width", 0) < 350 or box.get("height", 0) < 250:
                    continue
                path = TEMP_DIR / filename
                el.screenshot(path=str(path), animations="disabled")
                if _save_stockx_bytes(path.read_bytes(), filename, "media-container"):
                    return True
        except Exception:
            pass
    return False


def _run_stockx_attempt(url: str, filename: str, headless: bool) -> tuple[bool, str]:
    p = context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        print(f"[STOCKX V6.6 {mode} OPEN] {url}")
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(20000)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=80000)
        except Exception as e:
            print(f"[STOCKX {mode} GOTO WARN] {e}")

        page.wait_for_timeout(5000)
        _stockx_prepare_page(page)

        visibly_blocked = _stockx_visible_blocked(page)
        if visibly_blocked:
            print(f"[STOCKX {mode} VISIBLE BLOCKED] continuing with rendered/meta fallbacks")
            save_debug_page(page, f"stockx_blocked_{mode.lower()}_{filename}.png")

        # Screenshot the actual rendered product first. This is the most reliable
        # path when StockX signs CDN URLs or serves them through React state.
        if _screenshot_stockx_product(page, filename, url):
            mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
            return True, "product_element_screenshot"

        candidates = _collect_stockx_candidates(page, url)
        for candidate in candidates[:60]:
            if _download_stockx_candidate(context, page, candidate["src"], url, filename):
                mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
                return True, "direct_product_image"

        # Last fallback: crop the largest visible main-area image from a viewport
        # screenshot. This keeps the product even when the DOM image is canvas-backed.
        try:
            main = page.locator("main").first
            box = main.bounding_box() if main.count() else None
            if box and box.get("width", 0) >= 320 and box.get("height", 0) >= 240:
                path = TEMP_DIR / filename
                main.screenshot(path=str(path), animations="disabled")
                if _save_stockx_bytes(path.read_bytes(), filename, "main-container"):
                    mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
                    return True, "main_container_screenshot"
        except Exception as e:
            print(f"[STOCKX MAIN SCREENSHOT WARN] {e}")

        save_debug_page(page, f"stockx_no_product_{mode.lower()}_{filename}.png")
        return False, "visible_challenge" if visibly_blocked else "no_product_image"
    except Exception as e:
        print(f"[STOCKX V6.6 {mode} ERROR] {url} -> {e}")
        return False, f"browser_error:{e}"
    finally:
        try:
            if context: context.close()
        except Exception: pass
        try:
            if p: p.stop()
        except Exception: pass


def download_stockx_product(url: str, filename: str) -> bool:
    ok, reason = _run_stockx_attempt(url, filename, headless=True)
    if ok:
        return True
    print(f"[STOCKX V6.6 VISIBLE FALLBACK] headless_reason={reason}")
    ok, visible_reason = _run_stockx_attempt(url, filename, headless=False)
    if ok:
        return True
    print(f"[STOCKX V6.6 FINAL FAIL] reason={visible_reason} | url={url}")
    return False


# Preserve every existing non-StockX process mode unchanged.
_process_before_stockx_only_patch = process


def process(url: str, password: str = "") -> bool:
    try:
        if is_stockx_url(url):
            print("[MODE] STOCKX ONLY HANDLER V6.6")
            filename = f"{md5_text(url)}.jpg"
            return download_stockx_product(url, filename)
        return _process_before_stockx_only_patch(url, password)
    except Exception as e:
        print(f"[STOCKX PROCESS WRAPPER ERROR] {url} -> {e}")
        return False



# ================= STOCKX HANDLER V6.7 (RELAXED + RESILIENT OVERRIDE) =================
# This override is intentionally isolated to StockX URLs only.
# Every existing Yupoo/store/article/direct-image/API/Drive flow remains unchanged.
# Main changes versus V6.6:
#   - Accept smaller but valid StockX image responses and upscale safely.
#   - Collect more React/Next JSON, DOM, srcset and performance-resource URLs.
#   - Do not reject a valid product candidate merely because its URL lacks slug tokens.
#   - Try direct browser-context download before screenshot, then multiple screenshot fallbacks.
#   - Keep visible-browser fallback and profile reuse.

STOCKX_V67_MIN_BYTES = 700
STOCKX_V67_MIN_SIDE = 72
STOCKX_V67_MAX_CANDIDATES = 120


def _stockx_v67_bad_candidate(url: str) -> bool:
    """Reject only unmistakable non-product assets; stay permissive for signed CDN URLs."""
    low = (url or "").lower()
    if not url.startswith("http"):
        return True
    hard_bad = (
        "favicon", "sprite", "captcha", "recaptcha", "hcaptcha",
        "country-flag", "payment-method", "social-icon", "app-store-badge",
        "/logo.", "/logos/", "avatar-default", "spinner.gif",
    )
    if any(term in low for term in hard_bad):
        return True
    if low.split("?", 1)[0].endswith((".svg", ".ico", ".mp4", ".webm")):
        return True
    return False


def _stockx_v67_candidate_score(url: str, page_url: str, source: str = "", width: int = 0, height: int = 0) -> float:
    if _stockx_v67_bad_candidate(url):
        return -999999.0
    low = url.lower()
    src = (source or "").lower()
    score = 100.0
    if "images.stockx.com" in low:
        score += 2200
    elif "stockx-assets.imgix.net" in low:
        score += 1800
    elif "media.stockx.com" in low:
        score += 1600
    elif "images.ctfassets.net" in low:
        score += 900
    elif any(x in low for x in ("cdn", "image", "imgix", "cloudinary")):
        score += 450

    if any(x in src for x in ("product", "gallery", "media", "picture", "json", "meta", "performance", "srcset")):
        score += 350
    if any(x in low for x in ("product", "gallery", "shoe", "sneaker", "jordan", "true-flight")):
        score += 220

    tokens = _stockx_slug_tokens(page_url)
    score += sum(1 for token in tokens if token in low) * 160

    try:
        w, h = int(width or 0), int(height or 0)
        if w > 0 and h > 0:
            score += min(w, 2400) * min(h, 2400) / 1800.0
            if w >= 400 and h >= 300:
                score += 180
    except Exception:
        pass

    # Soft penalties only. Some valid StockX product URLs contain thumbnail params.
    if any(x in low for x in ("w=16", "w=32", "width=32", "height=32")):
        score -= 500
    if "thumb" in low or "thumbnail" in low:
        score -= 60
    return score


def _stockx_v67_collect_candidates(page, base_url: str):
    candidates = []

    def add(value, source="", width=0, height=0):
        try:
            u = _stockx_clean_candidate_url(value, base_url)
            if not u or _stockx_v67_bad_candidate(u):
                return
            score = _stockx_v67_candidate_score(u, base_url, source, width, height)
            if score <= -999000:
                return
            candidates.append({
                "src": u,
                "source": source,
                "width": _safe_int(width),
                "height": _safe_int(height),
                "score": score,
            })
        except Exception:
            pass

    # 1) Rendered HTML metadata and embedded React/Next JSON.
    try:
        html_text = page.content()
        for c in extract_metadata_image_urls_from_html(html_text, base_url):
            add(c.get("src"), "meta:" + str(c.get("source") or ""))

        normalized = html_text.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
        patterns = [
            r'https?://images\.stockx\.com/[^"\'<>\s]+',
            r'https?://stockx-assets\.imgix\.net/[^"\'<>\s]+',
            r'https?://media\.stockx\.com/[^"\'<>\s]+',
            r'https?://images\.ctfassets\.net/[^"\'<>\s]+',
            r'https?://[^"\'<>\s]+\.(?:jpg|jpeg|png|webp|avif)(?:\?[^"\'<>\s]*)?',
        ]
        for pat in patterns:
            for match in re.findall(pat, normalized, flags=re.I):
                add(match, "html/json")
    except Exception as e:
        print(f"[STOCKX V6.7 HTML COLLECT WARN] {e}")

    # 2) DOM attributes, srcsets, CSS backgrounds and performance resources.
    try:
        raw = page.evaluate(r"""
        () => {
          const out = [];
          const add = (src, source, w, h) => {
            if (src) out.push({src, source, width: Number(w || 0), height: Number(h || 0)});
          };
          const nodes = Array.from(document.querySelectorAll('img, source, picture, [style], meta, link'));
          for (const el of nodes) {
            const w = el.naturalWidth || el.width || el.clientWidth || 0;
            const h = el.naturalHeight || el.height || el.clientHeight || 0;
            for (const name of ['src','href','content','data-src','data-original','data-image','data-large-image','data-zoom-image']) {
              try { add(el.getAttribute(name), 'dom:' + name, w, h); } catch (e) {}
            }
            add(el.currentSrc, 'dom:currentSrc', w, h);
            const srcset = (el.getAttribute && (el.getAttribute('srcset') || el.getAttribute('data-srcset'))) || '';
            if (srcset) {
              for (const part of srcset.split(',')) add(part.trim().split(/\s+/)[0], 'dom:srcset', w, h);
            }
            const style = (el.getAttribute && el.getAttribute('style')) || '';
            const matches = [...style.matchAll(/url\(([^)]+)\)/ig)];
            for (const m of matches) add(m[1].replace(/["']/g, ''), 'dom:style', w, h);
          }
          try {
            for (const e of performance.getEntriesByType('resource')) {
              const n = e.name || '';
              if (/stockx|image|imgix|ctfassets|\.jpg|\.jpeg|\.png|\.webp|\.avif/i.test(n)) {
                add(n, 'performance', 0, 0);
              }
            }
          } catch (e) {}
          return out;
        }
        """)
        for item in raw or []:
            add(item.get("src"), item.get("source") or "dom", item.get("width") or 0, item.get("height") or 0)
    except Exception as e:
        print(f"[STOCKX V6.7 DOM COLLECT WARN] {e}")

    # De-dupe by URL, keeping the highest score.
    best = {}
    for c in candidates:
        u = c["src"]
        if u not in best or c["score"] > best[u]["score"]:
            best[u] = c
    out = sorted(best.values(), key=lambda x: x["score"], reverse=True)
    print(f"[STOCKX CANDIDATES V6.7] {len(out)}")
    for c in out[:12]:
        print(f"[STOCKX V6.7 CANDIDATE] score={c['score']:.1f} source={c['source']} size={c['width']}x{c['height']} url={c['src'][:180]}")
    return out


def _stockx_v67_ai_quality(body: bytes) -> tuple[float, dict | None]:
    """AI quality score for StockX candidates. AI ranks, but never blocks all fallbacks."""
    try:
        result = score_product_image_bytes(body)
        if not result:
            return 0.0, None
        confidence = float(result.get("confidence", 0.0) or 0.0)
        positive = str(result.get("best_positive_prompt") or "").lower()
        negative = str(result.get("best_negative_prompt") or "").lower()
        adjustment = calculate_ai_score_adjustment(confidence)
        # Extra semantic preference for complete shoe/product views.
        if any(t in positive for t in _YUPOO_V4_FULL_PROMPT_TERMS):
            adjustment += 260.0
        if any(t in negative for t in ("website logo", "empty background", "packaging only", "cropped partial product")):
            adjustment -= 280.0
        return float(adjustment), result
    except Exception as e:
        print(f"[STOCKX AI WARN] {e}")
        return 0.0, None


def _save_stockx_v67_bytes(body: bytes, filename: str, label: str) -> bool:
    """Permissive but safe StockX image validator and Drive uploader."""
    try:
        if not body or len(body) < STOCKX_V67_MIN_BYTES:
            print(f"[STOCKX V6.7 SAVE REJECT] {label}: bytes={len(body) if body else 0}")
            return False
        img = Image.open(io.BytesIO(body)).convert("RGB")
        w, h = img.size
        if w < STOCKX_V67_MIN_SIDE or h < STOCKX_V67_MIN_SIDE:
            print(f"[STOCKX V6.7 SAVE REJECT] {label}: too small {w}x{h}")
            return False

        ai_adjustment, ai_result = _stockx_v67_ai_quality(body)
        if ai_result:
            ai_conf = float(ai_result.get("confidence", 0.0) or 0.0)
            print(
                f"[STOCKX AI SCORE] label={label} confidence={ai_conf:.3f} "
                f"adjustment={ai_adjustment:+.1f} "
                f"positive={ai_result.get('best_positive_prompt')} "
                f"negative={ai_result.get('best_negative_prompt')}"
            )
            # Reject only extremely certain non-product assets. Keep uncertain
            # candidates so the rendered screenshot fallback still works.
            if ai_conf <= 0.06 and ai_adjustment <= -450:
                print(f"[STOCKX AI REJECT] {label}: obvious non-product asset")
                return False

        sample = img.copy()
        sample.thumbnail((96, 96), Image.LANCZOS)
        pixels = list(sample.getdata())
        if not pixels:
            return False
        unique = len(set(pixels))
        lums = [(r * 299 + g * 587 + b * 114) // 1000 for r, g, b in pixels]
        spread = max(lums) - min(lums)
        if unique < 10 and spread < 8:
            print(f"[STOCKX V6.7 SAVE REJECT] {label}: near uniform unique={unique} spread={spread}")
            return False

        # Upscale small but real thumbnails before the common blob-safe normalizer.
        if w < MIN_GOOD_WIDTH or h < MIN_GOOD_HEIGHT:
            scale = max(MIN_GOOD_WIDTH / max(1, w), MIN_GOOD_HEIGHT / max(1, h))
            img = img.resize((max(MIN_GOOD_WIDTH, int(round(w * scale))), max(MIN_GOOD_HEIGHT, int(round(h * scale)))), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=90, optimize=False, progressive=False, subsampling=0)
            body = buf.getvalue()
            print(f"[STOCKX V6.7 UPSCALE] {label}: {w}x{h} -> {img.width}x{img.height}")

        path = TEMP_DIR / filename
        if not normalize_and_save_img(body, path):
            return False
        if upload_drive(path, filename):
            print(f"[STOCKX V6.7 SAVE OK] {label} -> {filename}")
            return True
    except Exception as e:
        print(f"[STOCKX V6.7 SAVE FAIL] {label} -> {e}")
    return False


def _stockx_v67_download_candidate(context, img_url: str, referer_url: str, filename: str) -> bool:
    headers = {
        "Referer": referer_url,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }
    try:
        print(f"[STOCKX V6.7 CTX DOWNLOAD] {img_url}")
        resp = context.request.get(img_url, headers=headers, timeout=45000)
        ctype = (resp.headers.get("content-type") or "").lower()
        body = resp.body()
        print(f"[STOCKX V6.7 CTX DEBUG] status={resp.status} ctype={ctype} bytes={len(body)}")
        if resp.status == 200 and "text/html" not in ctype and _save_stockx_v67_bytes(body, filename, "browser-context"):
            return True
    except Exception as e:
        print(f"[STOCKX V6.7 CTX WARN] {e}")

    try:
        r = requests.get(img_url, headers={**make_headers_for_url(img_url), "Referer": referer_url}, timeout=45)
        ctype = (r.headers.get("content-type") or "").lower()
        print(f"[STOCKX V6.7 REQUESTS DEBUG] status={r.status_code} ctype={ctype} bytes={len(r.content)}")
        if r.status_code == 200 and "text/html" not in ctype and _save_stockx_v67_bytes(r.content, filename, "requests"):
            return True
    except Exception as e:
        print(f"[STOCKX V6.7 REQUESTS WARN] {e}")
    return False


def _stockx_v67_screenshot_product(page, filename: str, page_url: str) -> bool:
    selectors = [
        '[data-testid*="product"] img', '[data-testid*="media"] img', '[data-testid*="gallery"] img',
        '[class*="ProductMedia"] img', '[class*="product-media"] img', '[class*="Gallery"] img',
        'main picture img', 'main img[src*="stockx"]', 'main img', 'picture img',
    ]
    ranked, seen = [], set()
    for sel_rank, selector in enumerate(selectors):
        try:
            loc = page.locator(selector)
            for i in range(min(loc.count(), 120)):
                el = loc.nth(i)
                try:
                    box = el.bounding_box()
                    if not box:
                        continue
                    w, h = float(box.get("width") or 0), float(box.get("height") or 0)
                    if w < 90 or h < 80:
                        continue
                    src = _image_src_from_element(el) or ""
                    joined = (src + " " + (el.get_attribute("alt") or "") + " " + (el.get_attribute("class") or "")).lower()
                    if any(x in joined for x in ("favicon", "captcha", "country-flag", "payment-method")):
                        continue
                    key = (round(w), round(h), src[:180])
                    if key in seen:
                        continue
                    seen.add(key)
                    score = w * h + max(0, 500000 - sel_rank * 30000)
                    if "images.stockx.com" in joined:
                        score += 700000
                    score += sum(1 for t in _stockx_slug_tokens(page_url) if t in joined) * 80000
                    ranked.append((score, el))
                except Exception:
                    continue
        except Exception:
            continue

    ranked.sort(key=lambda x: x[0], reverse=True)
    print(f"[STOCKX SCREENSHOT ELEMENTS V6.7] {len(ranked)}")
    for idx, (score, el) in enumerate(ranked[:28], 1):
        try:
            el.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(300)
            path = TEMP_DIR / filename
            el.screenshot(path=str(path), animations="disabled")
            if path.exists() and _save_stockx_v67_bytes(path.read_bytes(), filename, f"element-{idx}"):
                print(f"[STOCKX V6.7 ELEMENT OK] #{idx} score={score:.1f}")
                return True
        except Exception as e:
            print(f"[STOCKX V6.7 ELEMENT WARN] #{idx} -> {e}")

    # Container fallback, but avoid full page/header where possible.
    containers = [
        'main [data-testid*="product-media"]', 'main [data-testid*="gallery"]',
        'main [class*="ProductMedia"]', 'main [class*="product-media"]',
        'main section:has(img)', 'main',
    ]
    for selector in containers:
        try:
            loc = page.locator(selector)
            for i in range(min(loc.count(), 16)):
                el = loc.nth(i)
                box = el.bounding_box()
                if not box or box.get("width", 0) < 280 or box.get("height", 0) < 200:
                    continue
                path = TEMP_DIR / filename
                el.screenshot(path=str(path), animations="disabled")
                if _save_stockx_v67_bytes(path.read_bytes(), filename, f"container:{selector}"):
                    return True
        except Exception:
            continue
    return False


def _run_stockx_v67_attempt(url: str, filename: str, headless: bool) -> tuple[bool, str]:
    p = context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        print(f"[STOCKX V6.7 {mode} OPEN] {url}")
        p, context = open_persistent_context(headless=headless)
        page = context.new_page()
        page.set_default_timeout(22000)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=90000)
        except Exception as e:
            print(f"[STOCKX V6.7 {mode} GOTO WARN] {e}")

        page.wait_for_timeout(6500)
        _stockx_prepare_page(page)

        # Wait a little longer for at least one meaningful image, but do not hard-fail.
        try:
            page.wait_for_function("""
                () => Array.from(document.images).some(img => img.complete && img.naturalWidth >= 90 && img.naturalHeight >= 80)
            """, timeout=12000)
        except Exception:
            pass

        blocked = _stockx_visible_blocked(page)
        if blocked:
            print(f"[STOCKX V6.7 {mode} BLOCKED] still trying metadata/DOM/screenshots")
            save_debug_page(page, f"stockx_v67_blocked_{mode.lower()}_{filename}.png")

        # Try only the strongest direct candidates first. Previous versions could
        # spend minutes probing unrelated React assets before reaching the visible
        # product screenshot. AI validation is applied inside the save function.
        candidates = _stockx_v67_collect_candidates(page, url)
        first_pass = candidates[:24]
        for candidate in first_pass:
            if _stockx_v67_download_candidate(context, candidate["src"], url, filename):
                mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
                return True, "direct_candidate_ai"

        # Screenshot the rendered product/image container early. This is the most
        # reliable fallback when StockX signs or blocks its CDN URLs.
        if _stockx_v67_screenshot_product(page, filename, url):
            mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
            return True, "rendered_product_ai"

        # Last direct pass over the remaining candidates, capped for stability.
        for candidate in candidates[24:STOCKX_V67_MAX_CANDIDATES]:
            if _stockx_v67_download_candidate(context, candidate["src"], url, filename):
                mark_profile_saved(); mark_store_domain_unlocked(url); remember_image_cache(url, filename)
                return True, "direct_candidate_late_ai"

        save_debug_page(page, f"stockx_v67_no_product_{mode.lower()}_{filename}.png")
        return False, "visible_challenge" if blocked else "no_product_image"
    except Exception as e:
        print(f"[STOCKX V6.7 {mode} ERROR] {url} -> {e}")
        return False, f"browser_error:{e}"
    finally:
        try:
            if context: context.close()
        except Exception:
            pass
        try:
            if p: p.stop()
        except Exception:
            pass


def download_stockx_product_v67(url: str, filename: str) -> bool:
    ok, reason = _run_stockx_v67_attempt(url, filename, headless=True)
    if ok:
        return True
    print(f"[STOCKX V6.7 VISIBLE FALLBACK] headless_reason={reason}")
    ok, visible_reason = _run_stockx_v67_attempt(url, filename, headless=False)
    if ok:
        return True
    print(f"[STOCKX V6.7 FINAL FAIL] reason={visible_reason} | url={url}")
    return False


# Final process override: StockX uses V6.7; every other mode uses the exact
# pre-StockX process reference preserved by the original V6.6 block.
def process(url: str, password: str = "") -> bool:
    try:
        if is_stockx_url(url):
            print("[MODE] STOCKX ONLY HANDLER V6.7 RELAXED")
            filename = f"{md5_text(url)}.jpg"
            return download_stockx_product_v67(url, filename)
        return _process_before_stockx_only_patch(url, password)
    except Exception as e:
        print(f"[STOCKX V6.7 PROCESS WRAPPER ERROR] {url} -> {e}")
        return False


# ================= SNEAKERNEWS / NEWSNEAKER HANDLER V6.9 (CHROME VERIFY) =================
# Isolated override: only URLs whose host contains "sneakernews.com" or "newsneaker".
# Yupoo / StockX / store / article / Drive / Excel flows are untouched.
#
# Flow for each SneakerNews link:
#   1) Fast requests (direct image, or article HTML + og:image)        -> no browser
#   2) Headless Google Chrome with its own saved profile (cookies)      -> no window
#   3) If the site is blocked (Cloudflare / "Verify you are human") or no image:
#      open a VISIBLE Google Chrome window. You verify in that window; the runner
#      polls automatically and saves the image as soon as the page is open.
#      No need to press ENTER. Waits up to SNEAKERNEWS_MANUAL_WAIT_SEC seconds.
# After one successful verify, the Chrome profile keeps the cookie, so the next
# SneakerNews rows usually pass headless without opening a window.

SNEAKERNEWS_V69_HOST_TERMS = ("sneakernews.com", "newsneaker")
SNEAKERNEWS_CHROME_PROFILE_DIR = Path("sneakernews_chrome_profile")
SNEAKERNEWS_CHROMIUM_PROFILE_DIR = Path("sneakernews_chromium_profile")
SNEAKERNEWS_UA_FILE = Path("sneakernews_user_agent.json")
SNEAKERNEWS_MANUAL_WAIT_SEC = 300
SNEAKERNEWS_MAX_CANDIDATES = 30
SNEAKERNEWS_NOT_BLOCKED_NO_IMAGE_RETRIES = 4


def is_sneakernews_family_url(url: str) -> bool:
    try:
        host = urlparse(url or "").netloc.lower()
        return any(term in host for term in SNEAKERNEWS_V69_HOST_TERMS)
    except Exception:
        return False


def _sn_load_user_agent() -> str:
    try:
        if SNEAKERNEWS_UA_FILE.exists():
            data = json.loads(SNEAKERNEWS_UA_FILE.read_text(encoding="utf-8"))
            ua = str(data.get("user_agent") or "").strip()
            # Headless must look like the headed Chrome that passed verification,
            # otherwise Cloudflare's cf_clearance cookie is not accepted.
            return ua.replace("HeadlessChrome", "Chrome")
    except Exception as e:
        print(f"[SNEAKERNEWS UA READ WARN] {e}")
    return ""


def _sn_save_user_agent(page):
    try:
        ua = str(page.evaluate("() => navigator.userAgent") or "").strip()
        if ua and "Headless" not in ua:
            SNEAKERNEWS_UA_FILE.write_text(
                json.dumps({"user_agent": ua, "saved_at": time.time()}, ensure_ascii=False),
                encoding="utf-8",
            )
            print(f"[SNEAKERNEWS UA SAVED] {ua[:90]}")
    except Exception as e:
        print(f"[SNEAKERNEWS UA SAVE WARN] {e}")


def _sn_open_context(headless: bool):
    """
    Prefer the installed Google Chrome (passes Cloudflare much more reliably than
    bundled Chromium). Falls back to Playwright Chromium if Chrome is missing.
    Uses a separate profile folder so the Yupoo profile is never touched.
    """
    from playwright.sync_api import sync_playwright
    p = sync_playwright().start()
    common = dict(
        headless=headless,
        viewport={"width": 1366, "height": 900},
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    if headless:
        ua = _sn_load_user_agent()
        if ua:
            common["user_agent"] = ua

    try:
        SNEAKERNEWS_CHROME_PROFILE_DIR.mkdir(exist_ok=True)
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(SNEAKERNEWS_CHROME_PROFILE_DIR),
            channel="chrome",
            **common,
        )
        print(f"[SNEAKERNEWS BROWSER] Google Chrome | headless={headless}")
        return p, context
    except Exception as e:
        print(f"[SNEAKERNEWS CHROME UNAVAILABLE] {e} -> fallback Playwright Chromium")

    try:
        SNEAKERNEWS_CHROMIUM_PROFILE_DIR.mkdir(exist_ok=True)
        common["args"] = common["args"] + ["--no-sandbox"]
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(SNEAKERNEWS_CHROMIUM_PROFILE_DIR),
            **common,
        )
        print(f"[SNEAKERNEWS BROWSER] Playwright Chromium | headless={headless}")
        return p, context
    except Exception:
        try:
            p.stop()
        except Exception:
            pass
        raise


def _sn_page_blocked(page, response_status=None) -> bool:
    """Cloudflare / bot-check detector based on visible signals only."""
    try:
        title = (page.title() or "").lower()
    except Exception:
        title = ""
    if any(t in title for t in (
        "just a moment", "attention required", "access denied",
        "security check", "please wait", "un instant", "un momento",
    )):
        return True

    try:
        body = page.locator("body").inner_text(timeout=2500).lower()[:6000]
    except Exception:
        body = ""
    phrases = (
        "verify you are human", "verifying you are human", "checking your browser",
        "needs to review the security of your connection", "enable javascript and cookies",
        "performing security verification", "press and hold", "complete the security check",
        "error 1020", "unusual traffic", "you have been blocked", "sorry, you have been blocked",
    )
    if any(ph in body for ph in phrases):
        return True

    for sel in (
        'iframe[src*="challenges.cloudflare.com"]', "#challenge-form",
        "#cf-challenge-running", '[id*="turnstile"]', 'iframe[src*="captcha"]',
    ):
        try:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible(timeout=500):
                return True
        except Exception:
            pass

    if response_status in (403, 429, 503) and len(body) < 2500:
        return True
    return False


def _sn_scroll(page):
    try:
        for y in (500, 1100, 1800, 0):
            page.evaluate("y => window.scrollTo(0, y)", y)
            page.wait_for_timeout(600)
    except Exception:
        pass


def _sn_strip_size_suffix(u: str) -> str:
    """WordPress thumbnail -> original: image-1200x800.jpg -> image.jpg"""
    return re.sub(
        r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp)(?:\?|$))", "", u or "", flags=re.I
    )


_SN_DOM_IMAGES_JS = r"""
() => {
  const out = [];
  const sels = [
    '.entry-content img', '.post-content img', '.article-content img',
    '.wp-block-image img', '.featured-image img', '.post-thumbnail img',
    'article img', 'figure img', 'main img', 'body > img'
  ];
  const seen = new Set();
  sels.forEach((sel, rank) => {
    let nodes = [];
    try { nodes = Array.from(document.querySelectorAll(sel)); } catch (e) {}
    for (const img of nodes) {
      if (seen.has(img)) continue;
      seen.add(img);
      const w = Number(img.naturalWidth || img.width || 0);
      const h = Number(img.naturalHeight || img.height || 0);
      const urls = [
        img.getAttribute('data-orig-file'), img.getAttribute('data-large-file'),
        img.getAttribute('data-lazy-src'), img.getAttribute('data-src'),
        img.currentSrc, img.getAttribute('src')
      ];
      const srcset = img.getAttribute('srcset') || img.getAttribute('data-srcset') ||
                     img.getAttribute('data-lazy-srcset') || '';
      const parts = srcset.split(',').map(x => x.trim().split(/\s+/)[0]).filter(Boolean);
      if (parts.length) urls.unshift(parts[parts.length - 1]);
      for (const u of urls) if (u) out.push({src: u, w, h, rank,
        alt: img.getAttribute('alt') || '', cls: img.getAttribute('class') || ''});
    }
  });
  return out;
}
"""


def _sn_collect_candidates(page, base_url: str):
    cands = {}

    def add(u, score, source):
        try:
            u = abs_url(base_url, _clean_meta_image_url(u))
            if not u.startswith("http") or is_bad_image_src(u):
                return
            low = u.lower().split("?", 1)[0]
            if low.endswith((".svg", ".gif", ".ico")):
                return
            if any(t in low for t in ("gravatar", "doubleclick", "adsystem", "/ads/", "pixel", "1x1")):
                return
            for v, bonus in ((_sn_strip_size_suffix(u), 40.0), (u, 0.0)):
                s = float(score) + bonus
                prev = cands.get(v)
                if not prev or s > prev["score"]:
                    cands[v] = {"src": v, "score": s, "source": source}
        except Exception:
            pass

    # The page URL itself is an image (direct link opened in browser).
    if is_direct_image_url(base_url):
        add(clean_image_url(base_url), 9000, "page-url")

    try:
        html = page.content()
        for c in extract_metadata_image_urls_from_html(html, base_url):
            add(c.get("src"), 2000 + float(c.get("score") or 0), "meta:" + str(c.get("source") or ""))
        for i, u in enumerate(extract_sneakernews_images_from_html(html)):
            add(u, 1200 - i * 10, "sneakernews-html")
        normalized = html.replace("\\/", "/")
        for m in re.findall(
            r'https?://[^"\'<>\s]+?/wp-content/uploads/[^"\'<>\s]+?\.(?:jpg|jpeg|png|webp)',
            normalized, flags=re.I,
        ):
            add(m, 900, "wp-uploads")
    except Exception as e:
        print(f"[SNEAKERNEWS HTML COLLECT WARN] {e}")

    try:
        for item in page.evaluate(_SN_DOM_IMAGES_JS) or []:
            w = _safe_int(item.get("w"))
            h = _safe_int(item.get("h"))
            if w and h and (w < 200 or h < 150):
                continue
            joined = f"{item.get('alt', '')} {item.get('cls', '')}".lower()
            if any(t in joined for t in ("logo", "avatar", "icon", "author")):
                continue
            rank = _safe_int(item.get("rank"))
            score = 1000 + min(w * h / 1000.0, 800) - rank * 40
            add(item.get("src"), score, "dom")
    except Exception as e:
        print(f"[SNEAKERNEWS DOM COLLECT WARN] {e}")

    out = sorted(cands.values(), key=lambda x: x["score"], reverse=True)
    print(f"[SNEAKERNEWS CANDIDATES] {len(out)}")
    for c in out[:8]:
        print(f"[SNEAKERNEWS CANDIDATE] score={c['score']:.0f} source={c['source']} url={c['src'][:170]}")
    return out[:SNEAKERNEWS_MAX_CANDIDATES]


def _sn_fetch_bytes(context, img_url: str, referer: str):
    headers = {
        "Referer": referer,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        resp = context.request.get(img_url, headers=headers, timeout=REQUEST_TIMEOUT * 1000)
        body = resp.body()
        ctype = (resp.headers.get("content-type") or "").lower()
        if resp.status == 200 and "text/html" not in ctype and len(body) >= 1500:
            return body
        print(f"[SNEAKERNEWS CTX MISS] status={resp.status} ctype={ctype} bytes={len(body)} url={img_url[:140]}")
    except Exception as e:
        print(f"[SNEAKERNEWS CTX WARN] {img_url[:140]} -> {e}")
    try:
        r = requests.get(
            img_url,
            headers={**make_headers_for_url(img_url), "Referer": referer},
            timeout=REQUEST_TIMEOUT,
        )
        ctype = (r.headers.get("Content-Type") or "").lower()
        if r.status_code == 200 and "text/html" not in ctype and len(r.content) >= 1500:
            return r.content
    except Exception as e:
        print(f"[SNEAKERNEWS REQUESTS WARN] {img_url[:140]} -> {e}")
    return None


def _sn_save_bytes(body: bytes, filename: str, label: str) -> bool:
    try:
        if is_lock_placeholder_image(body):
            print(f"[SNEAKERNEWS SAVE REJECT] {label}: placeholder")
            return False
        if not validate_product_image_bytes(body, label):
            return False
        path = TEMP_DIR / filename
        if not normalize_and_save_img(body, path):
            return False
        ok = upload_drive(path, filename)
        if ok:
            print(f"[SNEAKERNEWS SAVE OK] {label} -> {filename}")
        return ok
    except Exception as e:
        print(f"[SNEAKERNEWS SAVE ERROR] {label} -> {e}")
        return False


def _sn_try_save_from_page(page, context, url: str, filename: str) -> tuple[bool, str]:
    if _sn_page_blocked(page):
        return False, "blocked"

    for c in _sn_collect_candidates(page, url):
        body = _sn_fetch_bytes(context, c["src"], url)
        if body and _sn_save_bytes(body, filename, f"sneakernews-{c['source']}"):
            return True, f"candidate:{c['source']}"

    # Image opened directly in the tab: screenshot the <img> itself.
    if is_direct_image_url(url):
        try:
            el = page.locator("img").first
            if el.count() and screenshot_element_blob_safe(el, filename, "SNEAKERNEWS DIRECT IMG"):
                return True, "direct_img_screenshot"
        except Exception as e:
            print(f"[SNEAKERNEWS DIRECT IMG WARN] {e}")

    best = find_best_visual_element(page, mode="article")
    if best and screenshot_element_blob_safe(best, filename, "SNEAKERNEWS ELEMENT"):
        return True, "element_screenshot"
    return False, "no_image"


def _sn_run_attempt(url: str, filename: str, headless: bool) -> tuple[bool, str]:
    p = context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        p, context = _sn_open_context(headless)
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(15000)

        status = None
        print(f"[SNEAKERNEWS {mode} OPEN] {url}")
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            status = resp.status if resp else None
        except Exception as e:
            print(f"[SNEAKERNEWS {mode} GOTO WARN] {e}")
        page.wait_for_timeout(3000)

        if headless:
            if _sn_page_blocked(page, status):
                print("[SNEAKERNEWS HEADLESS BLOCKED] need visible Chrome verify")
                save_debug_page(page, f"sneakernews_blocked_headless_{filename}.png")
                return False, "blocked"
            _sn_scroll(page)
            return _sn_try_save_from_page(page, context, url, filename)

        # VISIBLE: user verifies, runner polls and saves automatically.
        deadline = time.time() + SNEAKERNEWS_MANUAL_WAIT_SEC
        announced = False
        no_image_rounds = 0
        while time.time() < deadline:
            if page.is_closed():
                print("[SNEAKERNEWS VISIBLE] window was closed by user")
                return False, "window_closed"

            if _sn_page_blocked(page, status):
                status = None  # only trust the first HTTP status
                if not announced:
                    print("\n" + "=" * 60)
                    print("SNEAKERNEWS CẦN XÁC THỰC")
                    print(f"Link: {url}")
                    print("Chrome đã mở. Hãy bấm xác thực (Verify you are human) trong cửa sổ Chrome.")
                    print("Không cần nhấn ENTER: trang mở được là tool tự lấy ảnh.")
                    print(f"Chờ tối đa {SNEAKERNEWS_MANUAL_WAIT_SEC} giây.")
                    print("=" * 60 + "\n")
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                    announced = True
                page.wait_for_timeout(2000)
                continue

            status = None
            _sn_scroll(page)
            ok, reason = _sn_try_save_from_page(page, context, url, filename)
            if ok:
                _sn_save_user_agent(page)
                print(f"[SNEAKERNEWS VISIBLE OK] reason={reason}")
                return True, f"visible_{reason}"

            no_image_rounds += 1
            if no_image_rounds >= SNEAKERNEWS_NOT_BLOCKED_NO_IMAGE_RETRIES:
                save_debug_page(page, f"sneakernews_visible_no_image_{filename}.png")
                return False, "visible_no_image"
            page.wait_for_timeout(3000)

        save_debug_page(page, f"sneakernews_visible_timeout_{filename}.png")
        print("[SNEAKERNEWS VISIBLE TIMEOUT] chưa xác thực trong thời gian chờ")
        return False, "manual_timeout"

    except Exception as e:
        print(f"[SNEAKERNEWS {mode} ERROR] {url} -> {e}")
        return False, f"browser_error:{e}"
    finally:
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            if p:
                p.stop()
        except Exception:
            pass


def download_sneakernews_v69(url: str, filename: str, force_visible: bool = False) -> bool:
    if not force_visible:
        # 1) Fast path without browser (old behaviour kept).
        if is_direct_image_url(url):
            if download_requests(clean_image_url(url), filename):
                return True
        else:
            if download_sneakernews_article_image(url, filename):
                return True
            if download_metadata_image_from_html(url, filename):
                return True

        # 2) Headless Chrome with saved SneakerNews profile.
        ok, reason = _sn_run_attempt(url, filename, headless=True)
        if ok:
            return True
        print(f"[SNEAKERNEWS -> OPEN CHROME FOR VERIFY] headless_reason={reason}")

    # 3) Visible Chrome: user verifies.
    ok, reason = _sn_run_attempt(url, filename, headless=False)
    if not ok:
        print(f"[SNEAKERNEWS FINAL FAIL] reason={reason} | url={url}")
    return ok


_process_before_sneakernews_v69 = process


def process(url: str, password: str = "") -> bool:
    try:
        if is_sneakernews_family_url(url) and not is_yupoo(url):
            print("[MODE] SNEAKERNEWS V6.9 (Chrome verify fallback)")
            if check_drive_cached_image(url):
                return True
            filename = f"{md5_text(url)}.jpg"
            ok = download_sneakernews_v69(url, filename)
            if ok:
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
            return ok
        return _process_before_sneakernews_v69(url, password)
    except Exception as e:
        print(f"[SNEAKERNEWS V6.9 PROCESS WRAPPER ERROR] {url} -> {e}")
        return False


_manual_store_row_before_sneakernews_v69 = manual_store_row


def manual_store_row(row_number: int) -> bool:
    """Manual store route: SneakerNews links go straight to visible Chrome verify."""
    try:
        jobs = get_link_jobs_by_rows([row_number])
        non_yupoo = [j for j in jobs if not is_yupoo(j.get("url", ""))]
        sn_jobs = [j for j in non_yupoo if is_sneakernews_family_url(j.get("url", ""))]
        if not sn_jobs:
            return _manual_store_row_before_sneakernews_v69(row_number)

        all_ok = True
        for job in sn_jobs:
            url = job["url"]
            filename = f"{md5_text(url)}.jpg"
            print(f"[MANUAL SNEAKERNEWS ROW] row={row_number} url={url}")
            ok = download_sneakernews_v69(url, filename, force_visible=True)
            if ok:
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
            all_ok = all_ok and ok

        # Other (non-SneakerNews) store links in the same row keep the old manual flow.
        for job in [j for j in non_yupoo if j not in sn_jobs]:
            url = job["url"]
            filename = f"{md5_text(url)}.jpg"
            ok = screenshot_store_thumbnail(url, filename, headless=False, manual_wait=True)
            if not ok:
                ok = download_with_hybrid_profile_fallback(url, filename, headless=False, manual_wait=True)
            if ok:
                remember_image_cache(url, filename)
                mark_store_domain_unlocked(url)
            all_ok = all_ok and ok
        return all_ok
    except Exception as e:
        print(f"[MANUAL SNEAKERNEWS ROW ERROR] row={row_number} -> {e}")
        return False


_clear_profile_before_sneakernews_v69 = clear_profile


def clear_profile():
    _clear_profile_before_sneakernews_v69()
    for d in (SNEAKERNEWS_CHROME_PROFILE_DIR, SNEAKERNEWS_CHROMIUM_PROFILE_DIR):
        try:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        except Exception as e:
            print(f"[SNEAKERNEWS PROFILE CLEAR WARN] {d} -> {e}")
    try:
        if SNEAKERNEWS_UA_FILE.exists():
            SNEAKERNEWS_UA_FILE.unlink()
    except Exception:
        pass
    print("[SNEAKERNEWS PROFILE] Cleared")


# ================= MULTI-COLOR GROUP IMAGE V7.0 (TANGMA + YUPOO GRID) =================
# Rule for a product page / album that shows one model in several colours:
#   1) If the page already has a composite photo (several colours in one shot) -> use it.
#   2) Otherwise take ONE single full-product photo per colour (first one = usually
#      the front view) and compose them into one grid: max 9 images, 3 cols x 3 rows.
#   3) Close-ups, size charts, tags and packaging are never used.
#   4) Only one colour found -> that single product photo is used as before.

GROUP_GRID_MAX = 9
GROUP_GRID_COLS = 3
GROUP_GRID_CELL = 290
GROUP_GRID_GAP = 10
GROUP_SAME_COLOR_DE = 8.0       # Lab ΔE below this = same colour (navy vs black ≈ 15)
GROUP_SAME_SHAPE_IOU = 0.72     # silhouette overlap needed to treat two shots as one item
GROUP_POLICY_TAG = "group_v71_ai"  # bump = rebuild cached group images once

TANGMA_HOST_TERMS = ("tangma2088.com",)
TANGMA_MAX_IMAGES = 30


def is_tangma_url(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
        return any(t in host for t in TANGMA_HOST_TERMS)
    except Exception:
        return False


def _grp_srgb_to_lab(r, g, b):
    def lin(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    rl, gl, bl = lin(r), lin(g), lin(b)
    x = (rl * 0.4124 + gl * 0.3576 + bl * 0.1805) / 0.95047
    y = rl * 0.2126 + gl * 0.7152 + bl * 0.0722
    z = (rl * 0.0193 + gl * 0.1192 + bl * 0.9505) / 1.08883

    def f(t):
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0

    fx, fy, fz = f(x), f(y), f(z)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def _grp_de(a, b) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _grp_kmeans(points, k: int, iters: int = 10):
    pts = sorted(points, key=lambda p: p[0])
    n = len(pts)
    k = max(1, min(k, n))
    centers = [pts[int((i + 0.5) * n / k)] for i in range(k)]
    labels = [0] * n
    for _ in range(iters):
        sums = [[0.0, 0.0, 0.0, 0] for _ in range(k)]
        for idx, p in enumerate(pts):
            j = min(range(k), key=lambda c: _grp_de(p, centers[c]))
            labels[idx] = j
            s = sums[j]
            s[0] += p[0]; s[1] += p[1]; s[2] += p[2]; s[3] += 1
        centers = [
            (s[0] / s[3], s[1] / s[3], s[2] / s[3]) if s[3] else centers[i]
            for i, s in enumerate(sums)
        ]
    weights = [0] * k
    for j in labels:
        weights[j] += 1
    return [(centers[i], weights[i] / float(n)) for i in range(k)]


def analyze_group_photo(content: bytes) -> dict:
    """
    Classify one product photo as COMPOSITE / SINGLE / DETAIL and extract its
    dominant colour (Lab), silhouette mask and product bounding box.
    """
    res = {"kind": "DETAIL", "reason": "unknown"}
    try:
        full = Image.open(io.BytesIO(content)).convert("RGB")
        W, H = full.size
        if W < 200 or H < 200:
            res["reason"] = "too_small"
            return res
        img = full.copy()
        img.thumbnail((160, 160), Image.LANCZOS)
        w, h = img.size
        px = img.load()

        border = ([px[x, 0] for x in range(w)] + [px[x, h - 1] for x in range(w)] +
                  [px[0, y] for y in range(h)] + [px[w - 1, y] for y in range(h)])
        bg = tuple(sorted(c[i] for c in border)[len(border) // 2] for i in range(3))

        def dist(c):
            return abs(c[0] - bg[0]) + abs(c[1] - bg[1]) + abs(c[2] - bg[2])

        bg_uniform = sum(1 for c in border if dist(c) < 40) / float(len(border))
        mask = [[False] * w for _ in range(h)]
        fg = []
        for y in range(h):
            for x in range(w):
                if dist(px[x, y]) >= 48:
                    mask[y][x] = True
                    fg.append((x, y))

        total = float(w * h)
        fg_ratio = len(fg) / total
        res.update({"bg_uniform": bg_uniform, "fg": fg_ratio, "size": (W, H)})
        if fg_ratio < 0.03:
            res["reason"] = "empty"
            return res

        minx = min(p[0] for p in fg); maxx = max(p[0] for p in fg)
        miny = min(p[1] for p in fg); maxy = max(p[1] for p in fg)
        bw = (maxx - minx + 1) / float(w)
        bh = (maxy - miny + 1) / float(h)
        bbox = bw * bh
        mx, my = max(2, int(w * 0.03)), max(2, int(h * 0.03))
        touch_l, touch_r = minx <= mx, maxx >= w - 1 - mx
        touch_t, touch_b = miny <= my, maxy >= h - 1 - my
        touches = int(touch_l) + int(touch_r) + int(touch_t) + int(touch_b)
        density = fg_ratio / max(bbox, 1e-6)

        # Dominant foreground colours (prints/logos under 15% are ignored).
        step = max(1, len(fg) // 2500)
        labs = [_grp_srgb_to_lab(*px[x, y]) for (x, y) in fg[::step]]
        merged = []
        for c, wgt in sorted(_grp_kmeans(labs, 5), key=lambda t: -t[1]):
            for m in merged:
                if _grp_de(c, m[0]) < 20:
                    tot = m[1] + wgt
                    m[0] = tuple((m[0][i] * m[1] + c[i] * wgt) / tot for i in range(3))
                    m[1] = tot
                    break
            else:
                merged.append([c, wgt])
        merged.sort(key=lambda t: -t[1])
        dominant = [m for m in merged if m[1] >= 0.15]

        # Silhouette (24x24 inside the product bbox) for same-item checks.
        sil = []
        for sy in range(24):
            yy = miny + int((sy + 0.5) * (maxy - miny + 1) / 24.0)
            for sx in range(24):
                xx = minx + int((sx + 0.5) * (maxx - minx + 1) / 24.0)
                sil.append(mask[min(yy, h - 1)][min(xx, w - 1)])

        sx_ = W / float(w)
        sy_ = H / float(h)
        res.update({
            "bbox": bbox, "bw": bw, "bh": bh, "touches": touches, "density": density,
            "n_colors": len(dominant),
            "main_lab": tuple(merged[0][0]),
            "silhouette": sil,
            "crop": (int(minx * sx_), int(miny * sy_), int((maxx + 1) * sx_), int((maxy + 1) * sy_)),
        })

        # Composite: 3+ clearly different colours on a clean background. It may
        # touch the left/right edge (items lined up), but not top AND bottom.
        composite = (
            len(dominant) >= 3
            and bg_uniform >= 0.60
            and 0.10 <= fg_ratio <= 0.85
            and density >= 0.30
            and not (touch_t and touch_b)
            and bh < 0.95
        )
        if composite:
            res.update({"kind": "COMPOSITE", "reason": "multi_color_shot"})
            return res

        single = (
            bg_uniform >= 0.80
            and touches <= 2
            and 0.04 <= fg_ratio <= 0.80
            and bbox <= 0.92
            and density >= 0.30
            and bw < 0.98 and bh < 0.98
        )
        if single:
            res.update({"kind": "SINGLE", "reason": "full_product"})
        else:
            res["reason"] = "close_up_or_chart"
        return res
    except Exception as e:
        res["reason"] = f"error:{e}"
        return res


def _grp_silhouette_iou(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    inter = sum(1 for x, y in zip(a, b) if x and y)
    union = sum(1 for x, y in zip(a, b) if x or y)
    return inter / float(union) if union else 0.0


def group_single_photos_by_color(items):
    """
    items: list of dicts with 'content' and 'analysis' (SINGLE), in page order.
    Returns one representative item per colour/item group (page order kept).
    """
    groups = []
    for item in items:
        a = item["analysis"]
        for g in groups:
            ref = g[0]["analysis"]
            if (
                _grp_de(a["main_lab"], ref["main_lab"]) < GROUP_SAME_COLOR_DE
                and _grp_silhouette_iou(a["silhouette"], ref["silhouette"]) >= GROUP_SAME_SHAPE_IOU
            ):
                g.append(item)
                break
        else:
            groups.append([item])
    return [g[0] for g in groups]


def compose_group_grid(items, output_path: Path) -> bool:
    """Compose up to 9 product photos into a 3-column grid (max 3x3)."""
    try:
        tiles = []
        for item in items[:GROUP_GRID_MAX]:
            img = Image.open(io.BytesIO(item["content"])).convert("RGB")
            crop = (item.get("analysis") or {}).get("crop")
            if crop:
                x0, y0, x1, y1 = crop
                pad = int(max(x1 - x0, y1 - y0) * 0.08)
                img = img.crop((max(0, x0 - pad), max(0, y0 - pad),
                                min(img.width, x1 + pad), min(img.height, y1 + pad)))
            tiles.append(img)
        n = len(tiles)
        if n < 2:
            return False

        if n <= 3:
            cols = n
        elif n == 4:
            cols = 2
        else:
            cols = GROUP_GRID_COLS
        rows = (n + cols - 1) // cols
        cell, gap = GROUP_GRID_CELL, GROUP_GRID_GAP
        canvas = Image.new(
            "RGB",
            (cols * cell + (cols + 1) * gap, rows * cell + (rows + 1) * gap),
            "white",
        )
        for i, tile in enumerate(tiles):
            tile.thumbnail((cell, cell), Image.LANCZOS)
            col, row = i % cols, i // cols
            x0 = gap + col * (cell + gap) + (cell - tile.width) // 2
            y0 = gap + row * (cell + gap) + (cell - tile.height) // 2
            canvas.paste(tile, (x0, y0))

        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=90, subsampling=0)
        return normalize_and_save_img(buf.getvalue(), output_path)
    except Exception as e:
        print(f"[GROUP GRID ERROR] {e}")
        return False


def upload_drive_fresh(local_path: Path, filename: str) -> bool:
    """
    Replace a Drive image by deleting the old file and creating a new one.
    Overwriting content in place (files.update) makes Apps Script's getBlob()
    fail right afterwards with "server error ... reading from storage. INTERNAL".
    """
    try:
        service = get_drive()
        safe_name = filename.replace("'", "\\'")
        res = service.files().list(
            q=f"'{DRIVE_FOLDER_ID}' in parents and name = '{safe_name}' and trashed=false",
            fields="files(id)", pageSize=20,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        for f in res.get("files", []):
            try:
                service.files().delete(fileId=f["id"], supportsAllDrives=True).execute()
                print(f"[Drive Deleted old] {filename} ({f['id']})")
            except Exception as e:
                print(f"[Drive delete WARN] {filename}: {e} -> fallback to in-place update")
                return upload_drive(local_path, filename)
    except Exception as e:
        print(f"[Drive fresh-upload lookup WARN] {filename}: {e}")
    return upload_drive(local_path, filename)


GROUP_AI_MIN_FULL = 0.50      # below: AI says close-up/logo/tag -> reject
GROUP_AI_RESCUE_FULL = 0.85   # above: AI may rescue a non-studio photo when nothing else exists

try:
    from ai_selector import classify_full_vs_detail as _ai_full_vs_detail
except Exception as _e:
    _ai_full_vs_detail = None
    print(f"[GROUP AI WARN] full-vs-detail check unavailable: {_e}")


def _group_ai(content: bytes):
    if _ai_full_vs_detail is None:
        return None
    try:
        return _ai_full_vs_detail(content)
    except Exception as e:
        print(f"[GROUP AI WARN] {e}")
        return None


def classify_group_photo(content: bytes) -> dict:
    """Geometry first (fast), then OpenCLIP vetoes close-ups that look like products."""
    a = analyze_group_photo(content)
    if a.get("kind") in ("SINGLE", "COMPOSITE"):
        r = _group_ai(content)
        if r is not None:
            a["ai_p_full"] = r["p_full"]
            a["ai_top"] = r["top_prompt"]
            if r["p_full"] < GROUP_AI_MIN_FULL:
                a["kind"] = "DETAIL"
                a["reason"] = f"ai_close_up({r['top_prompt']})"
    return a


def select_group_image(contents, filename: str, label: str):
    """
    contents: list of image bytes in page/album order.
    Returns (ok, reason). Saves + uploads <filename> on success.
    """
    analysed = []
    for idx, content in enumerate(contents):
        a = classify_group_photo(content)
        analysed.append({"content": content, "analysis": a, "order": idx})
        ai_txt = f" ai={a['ai_p_full']:.2f}" if "ai_p_full" in a else ""
        print(
            f"[{label} GROUP CLASSIFY] #{idx + 1} kind={a.get('kind')} reason={a.get('reason')}{ai_txt} "
            f"colors={a.get('n_colors')} lab={tuple(round(v) for v in a.get('main_lab', (0, 0, 0)))}"
        )

    path = TEMP_DIR / filename
    composites = [x for x in analysed if x["analysis"]["kind"] == "COMPOSITE"]
    for item in composites:
        if normalize_and_save_img(item["content"], path) and upload_drive_fresh(path, filename):
            print(f"[{label} GROUP] existing composite #{item['order'] + 1} -> {filename}")
            return True, "existing_composite"

    singles = [x for x in analysed if x["analysis"]["kind"] == "SINGLE"]
    if not singles:
        # No studio-style photo (e.g. garment on a hanger in a dark room):
        # let a confident AI verdict pick complete-product photos instead.
        for x in analysed:
            a = x["analysis"]
            if a.get("main_lab") is None or not a.get("silhouette"):
                continue
            if str(a.get("reason", "")).startswith("ai_close_up"):
                continue
            r = _group_ai(x["content"])
            if r is not None and r["p_full"] >= GROUP_AI_RESCUE_FULL:
                a["kind"], a["reason"], a["ai_p_full"] = "SINGLE", "ai_rescue", r["p_full"]
                singles.append(x)
                print(f"[{label} GROUP AI RESCUE] #{x['order'] + 1} ai={r['p_full']:.2f} ({r['top_prompt']})")
    reps = group_single_photos_by_color(singles)
    print(f"[{label} GROUP] singles={len(singles)} colour_groups={len(reps)} "
          f"-> use {min(len(reps), GROUP_GRID_MAX)}")

    if len(reps) >= 2:
        if compose_group_grid(reps, path) and upload_drive_fresh(path, filename):
            return True, f"color_grid_{min(len(reps), GROUP_GRID_MAX)}"

    if reps:
        if normalize_and_save_img(reps[0]["content"], path) and upload_drive_fresh(path, filename):
            return True, "single_color_product"

    return False, "no_product_photo"


# ---------- tangma2088.com ----------
def _tangma_quote_url(url: str, encoding: str = "utf-8") -> str:
    from urllib.parse import quote, urlsplit, urlunsplit
    parts = urlsplit(url)
    path = quote(parts.path.encode(encoding, errors="ignore"), safe="/%:@&=+$,;~-._")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


TANGMA_FETCH_WORKERS = 3
TANGMA_TIMEOUT = (20, 40)          # (connect incl. TLS handshake, read)
TANGMA_LINK_BUDGET_SEC = 150       # max time spent downloading one product page
_TANGMA_SESSION = None
_TANGMA_SESSION_LOCK = threading.Lock()


def _tangma_session():
    """One keep-alive session: the server is slow at TLS handshakes, so reuse connections."""
    global _TANGMA_SESSION
    with _TANGMA_SESSION_LOCK:
        if _TANGMA_SESSION is None:
            from requests.adapters import HTTPAdapter
            sess = requests.Session()
            sess.headers.update({
                "User-Agent": HEADERS["User-Agent"],
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            })
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=TANGMA_FETCH_WORKERS + 1, max_retries=0)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _TANGMA_SESSION = sess
        return _TANGMA_SESSION


def _tangma_get(url: str, referer: str = "", attempts: int = 2):
    """Returns (response or None, status) where status is 'ok', an HTTP code, or 'error'."""
    headers = {"Referer": referer} if referer else {}
    last, status = None, "error"
    for attempt in range(1, attempts + 1):
        try:
            r = _tangma_session().get(url, headers=headers, timeout=TANGMA_TIMEOUT)
            if r.status_code == 200 and r.content:
                return r, "ok"
            last, status = f"HTTP {r.status_code}", r.status_code
            if r.status_code == 404:
                break
        except Exception as e:
            last, status = f"{type(e).__name__}", "error"
        if attempt < attempts:
            time.sleep(1.5 * attempt)
    print(f"[TANGMA GET FAIL] {url[:120]} -> {last} (attempts={attempts})")
    return None, status


def _tangma_collect_image_urls(url: str):
    import html as _html
    r, _ = _tangma_get(url, attempts=3)
    if r is None:
        return []
    text = r.content.decode("gb18030", errors="ignore")
    urls = []
    for m in re.finditer(r'<img\b[^>]*>', text, flags=re.I):
        tag = m.group(0)
        src = ""
        for attr in ("data-original", "data-src", "src"):
            am = re.search(attr + r'\s*=\s*"([^"]+)"', tag, flags=re.I)
            if am and "/upfile/product/" in am.group(1):
                src = am.group(1)
                break
        if not src:
            continue
        full = urljoin(url, _html.unescape(src).strip())
        if full not in urls:
            urls.append(full)
    print(f"[TANGMA] product images on page: {len(urls)}")
    return urls[:TANGMA_MAX_IMAGES]


def _tangma_fetch_image(img_url: str, referer: str, attempts: int = 1):
    r, status = _tangma_get(_tangma_quote_url(img_url, "utf-8"), referer=referer, attempts=attempts)
    if r is None and status == 404:
        # Only a 404 suggests the server wants GBK-encoded file names; never on timeouts.
        r, status = _tangma_get(_tangma_quote_url(img_url, "gb18030"), referer=referer, attempts=1)
    if r is None:
        return None
    try:
        Image.open(io.BytesIO(r.content)).verify()
        return r.content
    except Exception:
        print(f"[TANGMA BAD IMAGE] {img_url[:120]}")
        return None


def download_tangma_product(url: str, filename: str):
    """
    Download product photos in page order (product shots first, close-ups last),
    3 at a time on a keep-alive session. Stops once 3 close-ups in a row follow the
    product shots, retries failures afterwards, and respects a per-link time budget.
    Returns (ok, complete). complete=False means some photo before the close-ups
    could not be downloaded, so the result is not cached as final.
    """
    from concurrent.futures import ThreadPoolExecutor

    started = time.time()
    img_urls = _tangma_collect_image_urls(url)
    if not img_urls:
        return False, False

    got, kinds, failed = {}, {}, []
    stop_at = len(img_urls)
    budget_cut = False           # first pass ended by the clock, not by close-ups
    i = 0
    while i < len(img_urls):
        if time.time() - started > TANGMA_LINK_BUDGET_SEC:
            print(f"[TANGMA] time budget reached during first pass; {len(img_urls) - i} images not tried")
            stop_at = i
            budget_cut = True
            break
        batch = list(range(i, min(i + TANGMA_FETCH_WORKERS, len(img_urls))))
        with ThreadPoolExecutor(max_workers=len(batch)) as ex:
            results = list(ex.map(lambda k: _tangma_fetch_image(img_urls[k], url, attempts=1), batch))
        for k, content in zip(batch, results):
            if content:
                got[k] = content
                kinds[k] = classify_group_photo(content).get("kind")
            else:
                failed.append(k)
        i = batch[-1] + 1

        done = sorted(kinds)
        if any(kinds[k] == "COMPOSITE" for k in done):
            # Composite photo wins by rule: nothing else is needed.
            print("[TANGMA] composite photo found -> stop downloading")
            failed, stop_at = [], i
            break
        has_product = any(kinds[k] in ("SINGLE", "COMPOSITE") for k in done)
        if has_product and len(done) >= 3 and all(kinds[k] == "DETAIL" for k in done[-3:]):
            stop_at = i
            print(f"[TANGMA] close-ups reached at #{done[-3] + 1}; skip remaining {len(img_urls) - i} images")
            break

    # Retry failures (earliest first: those are the likely product shots).
    still_failed = []
    detail_seen = [k for k in kinds if kinds[k] == "DETAIL"]
    first_detail_before_retry = min(detail_seen) if detail_seen else stop_at
    for k in sorted(failed):
        if k > first_detail_before_retry:
            still_failed.append(k)   # sits among close-ups: not needed
            continue
        if time.time() - started > TANGMA_LINK_BUDGET_SEC:
            still_failed.append(k)
            continue
        content = _tangma_fetch_image(img_urls[k], url, attempts=2)
        if content:
            got[k] = content
            kinds[k] = classify_group_photo(content).get("kind")
            print(f"[TANGMA RETRY OK] #{k + 1}")
            if kinds[k] == "COMPOSITE":
                print("[TANGMA] composite photo found on retry -> stop retrying")
                still_failed = []
                break
        else:
            still_failed.append(k)

    # Failures after the first close-up do not matter for the product image,
    # and nothing matters once a composite photo is in hand.
    first_detail = min([k for k in kinds if kinds[k] == "DETAIL"] or [stop_at])
    missing_products = [k for k in still_failed if k < first_detail]
    has_composite = any(v == "COMPOSITE" for v in kinds.values())
    # Images never tried because of the budget may hold more colours, unless the
    # close-ups were already reached before the cut.
    untried_products = budget_cut and not any(v == "DETAIL" for v in kinds.values())
    complete = has_composite or (not missing_products and not untried_products)
    print(
        f"[TANGMA] downloaded {len(got)}/{len(img_urls)} in {time.time() - started:.0f}s; "
        f"failed={[k + 1 for k in still_failed]} complete={complete}"
    )
    if not got:
        return False, False

    contents = [got[k] for k in sorted(got)]
    ok, reason = select_group_image(contents, filename, "TANGMA")
    print(f"[TANGMA RESULT] ok={ok} reason={reason}")
    return ok, complete


# ---------- X / Twitter posts ----------
# x.com serves the ACCOUNT AVATAR as og:image to logged-out clients, so the generic
# metadata flow saved the House of Heat logo. The public embed endpoint (the one the
# official tweet-embed widget uses) returns the post's real photos.
X_HOST_TERMS = ("x.com", "twitter.com")
X_SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result"
X_MAX_PHOTOS = 9


def is_x_status_url(url: str) -> bool:
    return bool(_x_status_id(url))


def _x_status_id(url: str) -> str:
    try:
        parts = urlparse(url)
        host = parts.netloc.lower().split(":")[0]
        if not any(host == h or host.endswith("." + h) for h in X_HOST_TERMS):
            return ""
        m = re.search(r"/status(?:es)?/(\d{5,25})", parts.path)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _x_syndication_token(tweet_id: str) -> str:
    """Same token as the embed widget: ((id / 1e15) * PI).toString(36) without 0s and '.'."""
    import math
    value = (int(tweet_id) / 1e15) * math.pi
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    radix = 36
    # Port of V8 DoubleToRadixCString (shortest digits that round-trip).
    integer = math.floor(value)
    fraction = value - integer
    delta = max(0.5 * (math.nextafter(value, math.inf) - value), math.nextafter(0.0, 1.0))
    frac_digits = []
    if fraction >= delta:
        while True:
            fraction *= radix
            delta *= radix
            digit = int(fraction)
            frac_digits.append(digit)
            fraction -= digit
            if fraction > 0.5 or (fraction == 0.5 and (digit & 1)):
                if fraction + delta > 1:
                    # round up with carry
                    while True:
                        if not frac_digits:
                            integer += 1
                            break
                        last = frac_digits.pop()
                        if last + 1 < radix:
                            frac_digits.append(last + 1)
                            break
                    break
            if fraction < delta:
                break
    int_part = ""
    integer = int(integer)
    while integer:
        int_part = chars[integer % radix] + int_part
        integer //= radix
    s = (int_part or "0") + ("." + "".join(chars[d] for d in frac_digits) if frac_digits else "")
    return re.sub(r"(0+|\.)", "", s)


def _x_http_get(url: str, params=None, timeout=(10, 25)):
    return requests.get(url, params=params, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=timeout)


def _x_media_urls_from_tweet(data: dict):
    """Photos (or video posters) of the post; falls back to the quoted post, then the link card."""
    def from_media(d):
        out = []
        for m in (d or {}).get("mediaDetails") or []:
            u = m.get("media_url_https") or m.get("media_url")
            if u and m.get("type") in ("photo", "video", "animated_gif") and u not in out:
                out.append(u)
        if not out:
            for p in (d or {}).get("photos") or []:
                if p.get("url") and p["url"] not in out:
                    out.append(p["url"])
        if not out and (d or {}).get("video", {}).get("poster"):
            out.append(d["video"]["poster"])
        return out

    urls = from_media(data)
    if not urls:
        urls = from_media(data.get("quoted_tweet"))
    if not urls:
        bv = ((data.get("card") or {}).get("binding_values") or {})
        for key in ("photo_image_full_size_large", "thumbnail_image_large", "summary_photo_image_large",
                    "photo_image_full_size", "thumbnail_image"):
            u = ((bv.get(key) or {}).get("image_value") or {}).get("url")
            if u:
                urls.append(u)
                break
    return [u for u in urls if "profile_images" not in u][:X_MAX_PHOTOS]


def _x_large(url: str) -> str:
    if "pbs.twimg.com/media/" in url and "name=" not in url:
        return url + ("&" if "?" in url else "?") + "name=large"
    return url


def fetch_x_post_photos(url: str):
    """Returns (list of image bytes in post order, number of photos in the post)."""
    tid = _x_status_id(url)
    if not tid:
        return [], 0
    data = None
    for attempt in range(1, 4):
        try:
            r = _x_http_get(X_SYNDICATION_URL, params={"id": tid, "token": _x_syndication_token(tid), "lang": "en"})
            if r.status_code == 200:
                data = r.json()
                break
            print(f"[X] embed API HTTP {r.status_code} for {tid}")
            if r.status_code in (400, 404):
                break
        except Exception as e:
            print(f"[X] embed API error {tid}: {type(e).__name__}")
        time.sleep(1.0 * attempt)
    if not data:
        return [], 0

    media = _x_media_urls_from_tweet(data)
    print(f"[X] post {tid}: {len(media)} photo(s)")
    contents = []
    for u in media:
        content = None
        for candidate in (_x_large(u), u):
            try:
                r = _x_http_get(candidate)
                if r.status_code == 200 and r.content:
                    Image.open(io.BytesIO(r.content)).verify()
                    content = r.content
                    break
            except Exception as e:
                print(f"[X] photo fetch failed {candidate[:90]}: {type(e).__name__}")
        if content:
            contents.append(content)
    return contents, len(media)


def compose_photo_layout(contents, output_path: Path) -> bool:
    """
    Keep each photo's aspect ratio, like the post shows them:
    1 -> as is, 2-3 -> one row, 4 -> 2x2, 5-9 -> rows of 3.
    """
    try:
        imgs = [Image.open(io.BytesIO(c)).convert("RGB") for c in contents[:X_MAX_PHOTOS]]
        if not imgs:
            return False
        n = len(imgs)
        if n == 1:
            buf = io.BytesIO()
            imgs[0].save(buf, "JPEG", quality=92)
            return normalize_and_save_img(buf.getvalue(), output_path)
        per_row = n if n <= 3 else (2 if n == 4 else 3)
        rows = [imgs[i:i + per_row] for i in range(0, n, per_row)]
        gap, row_h = 8, 600
        row_imgs = []
        for row in rows:
            scaled = [im.resize((max(1, int(im.width * row_h / im.height)), row_h), Image.LANCZOS) for im in row]
            w = sum(s.width for s in scaled) + gap * (len(scaled) - 1)
            canvas = Image.new("RGB", (w, row_h), "white")
            x = 0
            for s in scaled:
                canvas.paste(s, (x, 0))
                x += s.width + gap
            row_imgs.append(canvas)
        width = max(r.width for r in row_imgs)
        row_imgs = [r if r.width == width else r.resize((width, int(r.height * width / r.width)), Image.LANCZOS)
                    for r in row_imgs]
        height = sum(r.height for r in row_imgs) + gap * (len(row_imgs) - 1)
        out = Image.new("RGB", (width, height), "white")
        y = 0
        for r in row_imgs:
            out.paste(r, (0, y))
            y += r.height + gap
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=92)
        return normalize_and_save_img(buf.getvalue(), output_path)
    except Exception as e:
        print(f"[X LAYOUT ERROR] {e}")
        return False


def download_x_post(url: str, filename: str):
    """Returns (ok, complete)."""
    contents, total = fetch_x_post_photos(url)
    if not contents:
        print("[X] no photo could be downloaded")
        return False, False
    path = TEMP_DIR / filename
    ok = compose_photo_layout(contents, path) and upload_drive_fresh(path, filename)
    print(f"[X RESULT] ok={ok} photos={len(contents)}/{total}")
    return ok, len(contents) == total


def _group_policy_done(url: str) -> bool:
    try:
        entry = load_image_cache().get(normalize_cache_url(url))
        return isinstance(entry, dict) and entry.get("policy") == GROUP_POLICY_TAG
    except Exception:
        return False


def _mark_group_policy_done(url: str):
    try:
        cache = load_image_cache()
        key = normalize_cache_url(url)
        entry = cache.get(key)
        if isinstance(entry, dict):
            entry["policy"] = GROUP_POLICY_TAG
            save_image_cache(cache)
    except Exception as e:
        print(f"[GROUP POLICY CACHE WARN] {e}")


_process_before_group_v70 = process


def process(url: str, password: str = "") -> bool:
    try:
        if is_tangma_url(url):
            print("[MODE] TANGMA (multi-color group image)")
            # Images made by the old single-image flow are rebuilt once.
            if _group_policy_done(url) and check_drive_cached_image(url):
                return True
            filename = f"{md5_text(url)}.jpg"
            ok, complete = download_tangma_product(url, filename)
            if ok:
                remember_image_cache(url, filename)
                if complete:
                    _mark_group_policy_done(url)
                else:
                    print("[TANGMA] some product photos failed to download; will rebuild on next run")
                return True
            print("[TANGMA] group flow failed -> old flow")
        if is_x_status_url(url):
            print("[MODE] X POST (photos of the post)")
            if _group_policy_done(url) and check_drive_cached_image(url):
                return True
            filename = f"{md5_text(url)}.jpg"
            ok, complete = download_x_post(url, filename)
            if ok:
                remember_image_cache(url, filename)
                if complete:
                    _mark_group_policy_done(url)
                return True
            # The generic flow would save the account avatar (logo) -> report failure instead.
            print("[X] could not get the post photos; not falling back to og:image (account logo)")
            return False
        return _process_before_group_v70(url, password)
    except Exception as e:
        print(f"[GROUP V7.0 PROCESS WRAPPER ERROR] {url} -> {e}")
        return False


# Yupoo: replace "top-6 distinct FULL images" with "one image per colour, max 9 (3x3)".
def _yupoo_v4_pick_distinct(items, limit=GROUP_GRID_MAX):
    ordered = sorted(items, key=lambda x: int(x.get("record", {}).get("order", 9999)))
    singles = []
    for item in ordered:
        a = classify_group_photo(item["content"])
        # Items are already FULL per the Yupoo classifier, so lifestyle backgrounds
        # that analyze_group_photo calls DETAIL are still accepted for colour grouping.
        if str(a.get("reason", "")).startswith("ai_close_up"):
            continue
        if a.get("main_lab") is not None and a.get("silhouette"):
            singles.append({**item, "analysis": a})
    reps = group_single_photos_by_color(singles)
    print(f"[YUPOO GROUP] full={len(items)} usable={len(singles)} colour_groups={len(reps)}")
    return reps[:limit]


def compose_variant_grid(contents, output_path: Path) -> bool:
    items = [{"content": c, "analysis": analyze_group_photo(c)} for c in contents[:GROUP_GRID_MAX]]
    return compose_group_grid(items, output_path)


# ===== YUPOO V7.3: AI veto for size charts / tags / close-ups =====
# A size chart (table with rows) has several "regions", so geometry called it a
# COLLAGE and the existing-collage rule (highest priority) saved it instead of the
# model photos. The full-vs-detail AI separates them cleanly (chart p_full=0.00,
# model / real collage photos 0.99-1.00), so it now has the last word.
_yupoo_v4_classify_before_v73 = _yupoo_v4_classify


def _yupoo_ai_says_not_product(content: bytes):
    """Returns the AI result when it says close-up / size chart / tag / logo, else None."""
    ai = _group_ai(content or b"")
    if ai is not None and float(ai.get("p_full", 1.0)) < GROUP_AI_MIN_FULL:
        return ai
    return None


def _yupoo_v4_classify(item: dict) -> str:
    image_class = _yupoo_v4_classify_before_v73(item)
    if image_class in ("COLLAGE", "FULL", "INTACT"):
        ai = _yupoo_ai_says_not_product(item.get("content"))
        if ai is not None:
            print(f"[YUPOO V7.3 AI VETO] order={item.get('record', {}).get('order')} {image_class} -> DETAIL "
                  f"(p_full={float(ai.get('p_full', 0)):.2f} {ai.get('top_prompt')})")
            return "DETAIL"
    return image_class


_yupoo_v68_ai_rescue_eligible_before_v73 = _yupoo_v68_ai_rescue_eligible


def _yupoo_v68_ai_rescue_eligible(item: dict) -> bool:
    if not _yupoo_v68_ai_rescue_eligible_before_v73(item):
        return False
    return _yupoo_ai_says_not_product(item.get("content")) is None


# Model / lifestyle albums: one photo per garment colour (named by AI), page order.
PERSON_PROMPT = "a person wearing a complete outfit"
PERSON_ALBUM_MIN_SHARE = 0.5

try:
    from ai_selector import classify_garment_color as _ai_garment_color
except Exception as _e:
    _ai_garment_color = None
    print(f"[YUPOO COLOR AI WARN] garment colour naming unavailable: {_e}")


def _garment_color_name(content: bytes):
    if _ai_garment_color is None:
        return None
    try:
        res = _ai_garment_color(content)
        return None if res is None else res.get("color")
    except Exception as e:
        print(f"[YUPOO COLOR AI ERROR] {e}")
        return None


def _is_person_photo(content: bytes) -> bool:
    ai = _group_ai(content or b"")
    return bool(ai) and ai.get("top_prompt") == PERSON_PROMPT


def group_person_photos_by_color(items):
    """
    First photo of each AI-named garment colour, in album order. Returns None when
    the colour AI is unavailable so the caller keeps the geometric grouping.
    """
    reps, seen = [], set()
    for item in items:
        name = _garment_color_name(item["content"])
        if name is None:
            return None
        if name not in seen:
            seen.add(name)
            reps.append({**item, "color_name": name})
    return reps


_yupoo_v4_pick_distinct_before_v73 = _yupoo_v4_pick_distinct


def _yupoo_v4_pick_distinct(items, limit=GROUP_GRID_MAX):
    ordered = sorted(items, key=lambda x: int(x.get("record", {}).get("order", 9999)))
    usable = [x for x in ordered if _yupoo_ai_says_not_product(x["content"]) is None]
    persons = sum(1 for x in usable if _is_person_photo(x["content"]))
    if usable and persons / len(usable) >= PERSON_ALBUM_MIN_SHARE:
        reps = group_person_photos_by_color(usable)
        if reps is not None:
            print(f"[YUPOO GROUP] model photos={persons}/{len(usable)} -> colours "
                  f"{[r['color_name'] for r in reps]}")
            return reps[:limit]
    return _yupoo_v4_pick_distinct_before_v73(items, limit)


# ===== SHOPIFY STORE PRODUCT V7.2 (dopekicksworld /products/) =====
# dopekicksworld moved to Shopify (/products/<handle>). The store-domain browser
# fallback then saved the BIGGEST photo on the page (sole / heel / hand-held shots),
# so the supplier could not tell which shoe it was. The store's featured image is
# always the clean side view with the product code, so:
#   1) read the product JSON (/products/<handle>.js), images in store order
#   2) take the featured image if AI agrees it is a side view
#   3) otherwise the best side view among the first few photos
#   4) never fall back to the browser "biggest image" flow
SHOPIFY_HOST_TERMS = ("dopekicksworld.com",)
SHOPIFY_POLICY_TAG = "shopify_v72_featured"  # bump = rebuild cached images once
SHOPIFY_MAX_CHECK = 6          # photos inspected when the featured one is not a side view
SHOPIFY_SIDE_MIN = 0.60        # featured photo accepted at/above this p_side
SHOPIFY_THUMB_WIDTH = 600      # size used for the AI check
SHOPIFY_IMAGE_WIDTH = 1080     # size saved to Drive
SHOPIFY_RETRIES = 2            # retries for network errors / 5xx (not for 429)
SHOPIFY_MIN_INTERVAL = 1.5     # seconds between requests to the same shop host
SHOPIFY_BROWSER_MODE_SEC = 600 # after a 429, use Chrome directly for this shop for this long
SHOPIFY_BLOCK_COOLDOWN = 300   # after Chrome + manual verify also failed, skip that shop (fail fast)
SHOPIFY_ALLOW_VISIBLE_VERIFY = True   # open a Chrome window so the user can verify
SHOPIFY_MANUAL_WAIT_SEC = 300  # how long the verify window waits
SHOPIFY_CHROME_PROFILE_DIR = Path("shopify_chrome_profile")

_shopify_last_request = {}
_shopify_blocked_until = {}
_shopify_browser_until = {}


def _shopify_host_blocked(host: str) -> bool:
    left = _shopify_blocked_until.get(host, 0.0) - time.time()
    if left > 0:
        print(f"[SHOPIFY] {host} is rate limiting this IP; skipping for {int(left)}s more - rerun this row later")
        return True
    return False

try:
    from ai_selector import classify_shoe_view as _ai_shoe_view
except Exception as _e:
    _ai_shoe_view = None
    print(f"[SHOPIFY AI WARN] shoe-view check unavailable: {_e}")


def _host_matches(host: str, terms) -> bool:
    host = (host or "").lower().split(":")[0]
    return any(host == t or host.endswith("." + t) for t in terms)


def _shopify_handle(url: str) -> str:
    try:
        parsed = urlparse(url or "")
        if not _host_matches(parsed.netloc, SHOPIFY_HOST_TERMS):
            return ""
        m = re.search(r"/products/([^/?#.]+)", parsed.path)
        return m.group(1) if m else ""
    except Exception:
        return ""


def is_shopify_product_url(url: str) -> bool:
    return bool(_shopify_handle(url))


def _shopify_http_get(url: str, timeout=(15, 30)):
    return requests.get(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json,*/*"},
                        timeout=timeout)


def _shopify_pace(host: str):
    wait = SHOPIFY_MIN_INTERVAL - (time.time() - _shopify_last_request.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    _shopify_last_request[host] = time.time()


def _shopify_browser_mode(host: str) -> bool:
    return _shopify_browser_until.get(host, 0.0) > time.time()


def _shopify_fetch_product_requests(url: str, handle: str, host: str):
    """Returns (product|None, status): ok / not_found / bad_json / rate_limited / error."""
    api = f"https://{host}/products/{handle}.js"
    for attempt in range(SHOPIFY_RETRIES + 1):
        if attempt:
            time.sleep(2.0 * attempt)
        _shopify_pace(host)
        try:
            r = _shopify_http_get(api)
        except Exception as e:
            print(f"[SHOPIFY] product JSON error {handle}: {type(e).__name__}")
            continue
        if r.status_code == 200:
            try:
                return r.json(), "ok"
            except Exception:
                print(f"[SHOPIFY] product JSON not JSON for {handle}")
                return None, "bad_json"
        if r.status_code == 404:
            print(f"[SHOPIFY] product not found: {handle}")
            return None, "not_found"
        if r.status_code == 429:
            return None, "rate_limited"
        print(f"[SHOPIFY] product JSON HTTP {r.status_code} ({attempt + 1}/{SHOPIFY_RETRIES + 1})")
    return None, "error"


_SHOPIFY_FETCH_JS = r"""
async (path) => {
  try {
    const r = await fetch(path, {headers: {'Accept': 'application/json'}, credentials: 'same-origin'});
    return {status: r.status, text: await r.text()};
  } catch (e) {
    return {status: 0, text: String(e)};
  }
}
"""


def _shopify_open_browser(headless: bool):
    """Installed Google Chrome with its own profile (keeps the verify cookies between runs)."""
    from playwright.sync_api import sync_playwright
    p = sync_playwright().start()
    common = dict(
        headless=headless,
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    try:
        SHOPIFY_CHROME_PROFILE_DIR.mkdir(exist_ok=True)
        try:
            return p, p.chromium.launch_persistent_context(
                user_data_dir=str(SHOPIFY_CHROME_PROFILE_DIR), channel="chrome", **common)
        except Exception as e:
            print(f"[SHOPIFY CHROME UNAVAILABLE] {e} -> Playwright Chromium")
            return p, p.chromium.launch_persistent_context(
                user_data_dir=str(SHOPIFY_CHROME_PROFILE_DIR), **common)
    except Exception:
        try:
            p.stop()
        except Exception:
            pass
        raise


def _shopify_json_in_page(page, handle: str):
    """Product JSON fetched by the page itself (same cookies as the verified browser)."""
    try:
        res = page.evaluate(_SHOPIFY_FETCH_JS, f"/products/{handle}.js") or {}
    except Exception as e:
        return None, f"eval_error:{type(e).__name__}"
    status = int(res.get("status") or 0)
    if status == 200:
        try:
            return json.loads(res.get("text") or ""), "ok"
        except Exception:
            return None, "bad_json"
    if status == 404:
        return None, "not_found"
    return None, f"http_{status}"


def _shopify_browser_attempt(url: str, handle: str, headless: bool):
    """
    Open the product page in Chrome and read the product JSON from inside the page.
    Visible mode: wait (up to SHOPIFY_MANUAL_WAIT_SEC) while the user verifies; the
    runner keeps checking and continues by itself as soon as the shop answers.
    Returns (product|None, reason).
    """
    p = context = None
    mode = "HEADLESS" if headless else "VISIBLE"
    try:
        p, context = _shopify_open_browser(headless)
        page = context.pages[0] if context.pages else context.new_page()
        print(f"[SHOPIFY CHROME {mode}] {url}")
        status = None
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            status = resp.status if resp else None
        except Exception as e:
            print(f"[SHOPIFY CHROME {mode} GOTO WARN] {type(e).__name__}")
        if status == 404:
            return None, "not_found"

        if headless:
            product, why = _shopify_json_in_page(page, handle)
            print(f"[SHOPIFY CHROME HEADLESS] {why}")
            return product, why

        deadline = time.time() + SHOPIFY_MANUAL_WAIT_SEC
        last_reload = time.time()
        announced = False
        why = "timeout"
        while time.time() < deadline:
            if page.is_closed():
                print("[SHOPIFY CHROME VISIBLE] window was closed")
                return None, "window_closed"
            product, why = _shopify_json_in_page(page, handle)
            if product is not None or why in ("not_found", "bad_json"):
                print(f"[SHOPIFY CHROME VISIBLE] {why}")
                return product, why
            if not announced:
                print("=" * 70)
                print(f"[SHOPIFY VERIFY] Chrome window is open for {urlparse(url).netloc}.")
                print("[SHOPIFY VERIFY] If the shop shows a check / captcha, please complete it.")
                print(f"[SHOPIFY VERIFY] The runner continues by itself (waits up to {SHOPIFY_MANUAL_WAIT_SEC}s).")
                print("=" * 70)
                announced = True
            page.wait_for_timeout(5000)
            # A plain rate-limit page never changes by itself: reload it now and then.
            if why == "http_429" and time.time() - last_reload >= 30:
                last_reload = time.time()
                try:
                    page.reload(wait_until="domcontentloaded", timeout=60000)
                except Exception:
                    pass
        return None, "timeout"
    except Exception as e:
        print(f"[SHOPIFY CHROME {mode} ERROR] {e}")
        return None, "browser_error"
    finally:
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        try:
            if p is not None:
                p.stop()
        except Exception:
            pass


def fetch_shopify_product(url: str):
    """
    Product JSON from /products/<handle>.js, or None.
    requests -> (429) Chrome headless -> Chrome window for the user to verify.
    """
    handle = _shopify_handle(url)
    if not handle:
        return None
    host = urlparse(url).netloc.lower()
    if _shopify_host_blocked(host):
        return None

    if not _shopify_browser_mode(host):
        product, status = _shopify_fetch_product_requests(url, handle, host)
        if product is not None:
            return product
        if status != "rate_limited":
            # not_found / bad_json / server or network error: Chrome or verifying won't help.
            return None
        _shopify_browser_until[host] = time.time() + SHOPIFY_BROWSER_MODE_SEC
        print(f"[SHOPIFY] {host} blocks bot requests (429) -> using Chrome for {SHOPIFY_BROWSER_MODE_SEC}s")

    product, why = _shopify_browser_attempt(url, handle, headless=True)
    if product is not None:
        return product
    if why in ("not_found", "bad_json"):
        return None

    if SHOPIFY_ALLOW_VISIBLE_VERIFY:
        print("[SHOPIFY] headless Chrome blocked -> opening a Chrome window for you to verify")
        product, why = _shopify_browser_attempt(url, handle, headless=False)
        if product is not None:
            return product
        if why in ("not_found", "bad_json"):
            return None

    _shopify_blocked_until[host] = time.time() + SHOPIFY_BLOCK_COOLDOWN
    print(f"[SHOPIFY] could not open {host} ({why}) -> pause it for {SHOPIFY_BLOCK_COOLDOWN}s")
    return None


def _shopify_abs(u: str) -> str:
    u = (u or "").strip()
    if u.startswith("//"):
        return "https:" + u
    return u


def _shopify_sized(u: str, width: int) -> str:
    """Shopify CDN resizes with ?width=N (keeps the ?v= cache key)."""
    u = _shopify_abs(u)
    if "cdn.shopify.com" not in u and "/cdn/shop/" not in u:
        return u
    u = re.sub(r"([?&])width=\d+&?", r"\1", u).rstrip("?&")
    return u + ("&" if "?" in u else "?") + f"width={int(width)}"


def shopify_image_urls(product: dict):
    """Product photos in store order (featured first), de-duplicated."""
    out = []

    def add(u):
        u = _shopify_abs(u)
        if u and u.startswith("http") and u not in out:
            out.append(u)

    media = [m for m in (product or {}).get("media") or [] if isinstance(m, dict)]
    media = [m for m in media if (m.get("media_type") or "image") == "image"]
    if media:
        add((product or {}).get("featured_image") or "")
        for m in sorted(media, key=lambda m: int(m.get("position") or 9999)):
            add(m.get("src") or (m.get("preview_image") or {}).get("src") or "")
    else:
        add((product or {}).get("featured_image") or "")
        for im in (product or {}).get("images") or []:
            add(im.get("src") if isinstance(im, dict) else im)
    return out


def _shopify_fetch_image(u: str, width: int):
    try:
        r = requests.get(_shopify_sized(u, width), headers={"User-Agent": HEADERS["User-Agent"]}, timeout=(15, 40))
        if r.status_code == 200 and r.content:
            Image.open(io.BytesIO(r.content)).verify()
            return r.content
        print(f"[SHOPIFY] image HTTP {r.status_code}: {u[:100]}")
    except Exception as e:
        print(f"[SHOPIFY] image fetch failed {u[:100]}: {type(e).__name__}")
    return None


def _shoe_side_score(content: bytes):
    """p_side 0..1, or None when AI is unavailable."""
    if _ai_shoe_view is None:
        return None
    try:
        res = _ai_shoe_view(content)
        return None if res is None else float(res.get("p_side", 0.0))
    except Exception as e:
        print(f"[SHOPIFY AI ERROR] {e}")
        return None


def select_shopify_image(image_urls):
    """
    Returns (index, reason). Featured photo wins unless AI says it is not a side view;
    then the best side view among the first SHOPIFY_MAX_CHECK photos (earliest on ties).
    """
    if not image_urls:
        return None, "no_images"
    scores = []
    for i, u in enumerate(image_urls[:SHOPIFY_MAX_CHECK]):
        thumb = _shopify_fetch_image(u, SHOPIFY_THUMB_WIDTH)
        if thumb is None:
            scores.append(None)
            continue
        s = _shoe_side_score(thumb)
        if s is None:
            # AI unavailable: the store's own order is the best signal.
            return i, "ai_unavailable_first_photo"
        print(f"[SHOPIFY AI] photo #{i + 1} p_side={s:.2f}")
        scores.append(s)
        if i == 0 and s >= SHOPIFY_SIDE_MIN:
            return 0, f"featured_side_view({s:.2f})"
    valid = [(s, i) for i, s in enumerate(scores) if s is not None]
    if not valid:
        return None, "images_unreachable"
    best = max(s for s, _ in valid)
    idx = min(i for s, i in valid if s >= best - 0.05)
    return idx, f"best_side_view(#{idx + 1},{scores[idx]:.2f})"


def download_shopify_product(url: str, filename: str) -> bool:
    product = fetch_shopify_product(url)
    if not product:
        return False
    urls = shopify_image_urls(product)
    print(f"[SHOPIFY] {product.get('title', '')[:70]} | {len(urls)} photo(s)")
    idx, reason = select_shopify_image(urls)
    if idx is None:
        print(f"[SHOPIFY] no usable photo ({reason})")
        return False
    content = _shopify_fetch_image(urls[idx], SHOPIFY_IMAGE_WIDTH)
    if content is None:
        return False
    path = TEMP_DIR / filename
    ok = normalize_and_save_img(content, path) and upload_drive_fresh(path, filename)
    print(f"[SHOPIFY RESULT] ok={ok} photo=#{idx + 1} reason={reason}")
    return ok


def download_shopify_og_image(url: str, filename: str) -> bool:
    """Fallback: og:image of the product page (Shopify sets it to the featured photo)."""
    try:
        host = urlparse(url).netloc.lower()
        if _shopify_host_blocked(host):
            return False
        if _shopify_browser_mode(host):
            print("[SHOPIFY OG] shop blocks bot requests right now -> skip og:image request")
            return False
        _shopify_pace(host)
        r = requests.get(url, headers={**HEADERS, "Accept": "text/html,*/*"}, timeout=(15, 30))
        if r.status_code != 200:
            print(f"[SHOPIFY OG] page HTTP {r.status_code}")
            return False
        og = [c for c in extract_metadata_image_urls_from_html(r.text, r.url) if c["source"] == "og:image"]
        if not og:
            print("[SHOPIFY OG] no og:image on the page")
            return False
        content = _shopify_fetch_image(og[0]["src"], SHOPIFY_IMAGE_WIDTH)
        if content is None:
            return False
        path = TEMP_DIR / filename
        return normalize_and_save_img(content, path) and upload_drive_fresh(path, filename)
    except Exception as e:
        print(f"[SHOPIFY OG ERROR] {e}")
        return False


def _policy_done(url: str, tag: str) -> bool:
    try:
        entry = load_image_cache().get(normalize_cache_url(url))
        return isinstance(entry, dict) and entry.get("policy") == tag
    except Exception:
        return False


def _mark_policy_done(url: str, tag: str):
    try:
        cache = load_image_cache()
        entry = cache.get(normalize_cache_url(url))
        if isinstance(entry, dict):
            entry["policy"] = tag
            save_image_cache(cache)
    except Exception as e:
        print(f"[POLICY CACHE WARN] {e}")


_process_before_shopify_v72 = process


def process(url: str, password: str = "") -> bool:
    try:
        if is_shopify_product_url(url):
            print("[MODE] SHOPIFY PRODUCT (featured side-view photo)")
            # Images saved by the old browser flow (sole/heel shots) are rebuilt once.
            if _policy_done(url, SHOPIFY_POLICY_TAG) and check_drive_cached_image(url):
                return True
            filename = f"{md5_text(url)}.jpg"
            if download_shopify_product(url, filename):
                remember_image_cache(url, filename)
                _mark_policy_done(url, SHOPIFY_POLICY_TAG)
                return True
            # og:image on Shopify is the featured photo -> still the right picture.
            print("[SHOPIFY] product JSON unavailable -> og:image of the page")
            if download_shopify_og_image(url, filename):
                remember_image_cache(url, filename)
                _mark_policy_done(url, SHOPIFY_POLICY_TAG)
                return True
            # The browser fallback picks the biggest photo (sole/heel) -> report failure instead.
            print("[SHOPIFY] failed (site rate limit?) - run this row again later")
            return False
        return _process_before_shopify_v72(url, password)
    except Exception as e:
        print(f"[SHOPIFY V7.2 PROCESS WRAPPER ERROR] {url} -> {e}")
        return False


# ===== META IMAGE V7.4: decode HTML entities, skip brand logos =====
# hypebeast.com writes og:image HTML-encoded ("https&#x3A;&#x2F;&#x2F;..."). The URL was
# used as-is, failed, and the next candidate was the brand-info logo (fixtures/brand/
# Nike.jpeg), so the Sheet showed a Nike swoosh instead of the shoe.
import html as _html_lib

META_POLICY_TAG = "meta_v75"
# Bump = every guarded link's cached image is re-checked once by AI.
_BRAND_LOGO_URL_TERMS = ("/fixtures/brand/", "/brand-logo", "/brands/logo", "/logos/")


def _clean_meta_image_url(u: str) -> str:
    if not u:
        return ""
    u = _html_lib.unescape(str(u)).strip().strip('"').strip("'")
    return u.replace("\\/", "/")


_extract_metadata_image_urls_before_v74 = extract_metadata_image_urls_from_html


def extract_metadata_image_urls_from_html(html: str, base_url: str = ""):
    out = _extract_metadata_image_urls_before_v74(html, base_url)
    for c in out:
        low = c["src"].lower()
        if any(t in low for t in _BRAND_LOGO_URL_TERMS) or ("/brand/" in low and "logo" in low):
            c["score"] -= 800
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def _meta_ai_rejects(content: bytes):
    """AI result when the picture is a logo / close-up / chart (not a product), else None."""
    ai = _group_ai(content)
    if ai is not None and float(ai.get("p_full", 1.0)) < GROUP_AI_MIN_FULL:
        return ai
    return None


def _fetch_candidate_image(img_url: str, referer_url: str):
    try:
        r = requests.get(img_url, headers={**HEADERS, "Referer": referer_url}, timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        if r.status_code != 200 or "text/html" in ctype or not r.content:
            print(f"[META V7.4 SKIP] HTTP {r.status_code} {ctype[:30]} {img_url[:120]}")
            return None
        Image.open(io.BytesIO(r.content)).verify()
        if is_lock_placeholder_image(r.content):
            print(f"[META V7.4 SKIP] placeholder {img_url[:120]}")
            return None
        return r.content
    except Exception as e:
        print(f"[META V7.4 SKIP] {type(e).__name__} {img_url[:120]}")
        return None


def download_metadata_image_from_html(url: str, filename: str) -> bool:
    """
    og:image / twitter:image / JSON-LD / embedded images, best first; candidates the AI
    calls a logo or close-up are skipped instead of being saved.
    """
    try:
        print(f"[META HTML] {url}")
        headers = make_headers_for_url(url)
        headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        ctype = (r.headers.get("Content-Type") or "").lower()
        print(f"[META HTML DEBUG] status={r.status_code} ctype={ctype} size={len(r.content)} final_url={r.url}")
        if r.status_code != 200 or "text/html" not in ctype:
            return False

        candidates = extract_metadata_image_urls_from_html(r.text, r.url)
        print(f"[META IMAGE CANDIDATES] {len(candidates)}")
        for c in candidates[:20]:
            print(f"[META TRY IMAGE] score={int(c['score'])} source={c['source']} url={c['src'][:180]}")
            content = _fetch_candidate_image(c["src"], r.url)
            if content is None:
                continue
            ai = _meta_ai_rejects(content)
            if ai is not None:
                print(f"[META V7.4 AI SKIP] {ai.get('top_prompt')} p_full={float(ai.get('p_full', 0)):.2f} {c['src'][:120]}")
                continue
            path = TEMP_DIR / filename
            if normalize_and_save_img(content, path) and upload_drive(path, filename):
                print(f"[META IMAGE OK] {filename}")
                return True
    except Exception as e:
        print(f"[META IMAGE ERROR] {url} -> {e}")
    return False


# ===== V7.5: AI guard on EVERY page-candidate download =====
# SBD's og:image was a heel-tab close-up (AI p_full=0.01) while the article had clear
# side views (p_full=1.00). All "try candidates from a page" loops (meta HTML, browser
# meta, store pages, SneakerNews) now skip candidates the AI calls a logo / close-up /
# chart, so the next (product) photo is used. Direct image links are not affected.
def _save_candidate_bytes(content: bytes, filename: str, label: str) -> bool:
    ai = _meta_ai_rejects(content)
    if ai is not None:
        print(f"[V7.5 AI SKIP] {label}: {ai.get('top_prompt')} p_full={float(ai.get('p_full', 0)):.2f}")
        return False
    path = TEMP_DIR / filename
    return normalize_and_save_img(content, path) and upload_drive(path, filename)


def download_image_url(img_url: str, referer_url: str, filename: str) -> bool:
    print(f"[TRY DOWNLOAD] {img_url}")
    content = _fetch_candidate_image(img_url, referer_url)
    if content is None:
        return False
    return _save_candidate_bytes(content, filename, img_url[:120])


def download_sneakernews_article_image(url: str, filename: str) -> bool:
    try:
        print(f"[SNEAKERNEWS HTML] {url}")
        headers = make_headers_for_url(url)
        headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        print(f"[SNEAKERNEWS HTML DEBUG] status={r.status_code} size={len(r.content)}")
        if r.status_code != 200:
            return False
        image_urls = extract_sneakernews_images_from_html(r.text)
        print(f"[SNEAKERNEWS IMAGES FOUND] {len(image_urls)}")
        for img_url in image_urls[:20]:
            try:
                ri = requests.get(img_url, headers=make_headers_for_url(img_url), timeout=REQUEST_TIMEOUT)
                ctype = (ri.headers.get("Content-Type") or "").lower()
                if ri.status_code != 200 or "text/html" in ctype or not ri.content:
                    continue
                Image.open(io.BytesIO(ri.content)).verify()
            except Exception:
                continue
            if _save_candidate_bytes(ri.content, filename, img_url[:120]):
                return True
        print("[SNEAKERNEWS HTML IMAGE FAIL] no valid image downloaded")
        return False
    except Exception as e:
        print(f"[SNEAKERNEWS HTML ERROR] {url} -> {e}")
        return False


_sn_save_bytes_before_v75 = _sn_save_bytes


def _sn_save_bytes(body: bytes, filename: str, label: str) -> bool:
    ai = _meta_ai_rejects(body or b"")
    if ai is not None:
        print(f"[V7.5 AI SKIP] {label}: {ai.get('top_prompt')} p_full={float(ai.get('p_full', 0)):.2f}")
        return False
    return _sn_save_bytes_before_v75(body, filename, label)


# ----- cached article images: re-check once, keep good ones, rebuild bad ones -----
def _cached_image_bytes(url: str):
    names = get_cached_filenames_for_url(url)
    for n in names:
        p = TEMP_DIR / n
        if p.exists():
            try:
                return p.read_bytes()
            except Exception:
                pass
    try:
        service = get_drive()
        for n in names:
            fid = find_drive_file(service, n)
            if fid:
                return service.files().get_media(fileId=fid, supportsAllDrives=True).execute()
    except Exception as e:
        print(f"[V7.5 CACHE READ WARN] {e}")
    return None


def _cached_image_verdict(url: str) -> str:
    """'good' (keep), 'bad' (logo/close-up -> rebuild) or 'none' (nothing cached to judge)."""
    if not get_cached_filenames_for_url(url):
        return "none"
    content = _cached_image_bytes(url)
    if not content:
        return "none"
    return "bad" if _meta_ai_rejects(content) is not None else "good"


_SKIP_CACHE_FOR = set()
_check_drive_cached_image_before_v75 = check_drive_cached_image


def check_drive_cached_image(url: str) -> bool:
    """While a bad cached image is being replaced, act as if nothing is cached.
    The old file stays on Drive until the new download overwrites it."""
    if normalize_cache_url(url) in _SKIP_CACHE_FOR:
        return False
    return _check_drive_cached_image_before_v75(url)


# ----- ONE RULE FOR ALL GENERIC FLOWS: guard at the Drive upload -----
# Every flow ends with upload_drive(). For links without a dedicated selector (articles,
# store pages, generic pages, SneakerNews, StockX, browser fallbacks, screenshots...) a
# picture the AI calls a logo / close-up / tag / size chart is NOT uploaded: the download
# step reports failure, so that flow moves on to its next candidate or fallback.
# Dedicated selectors (Yupoo, tangma, X, Shopify) and direct image links are untouched.
_IMG_GUARD = threading.local()


def _image_guard_active() -> bool:
    return bool(getattr(_IMG_GUARD, "active", False))


def _image_guard_applies(url: str) -> bool:
    try:
        if not url or "http" not in url:
            return False
        if is_yupoo(url) or is_tangma_url(url) or is_x_status_url(url) or is_shopify_product_url(url):
            return False
        return not is_direct_image_url(url)
    except Exception:
        return False


def _image_guard_rejects(local_path) -> bool:
    if not _image_guard_active():
        return False
    try:
        content = Path(local_path).read_bytes()
    except Exception:
        return False
    ai = _meta_ai_rejects(content)
    if ai is not None:
        print(f"[IMAGE GUARD] not uploading {Path(local_path).name}: {ai.get('top_prompt')} "
              f"p_full={float(ai.get('p_full', 0)):.2f} -> try next candidate")
        return True
    return False


_upload_drive_before_guard = upload_drive
_upload_drive_fresh_before_guard = upload_drive_fresh


def upload_drive(local_path, filename: str) -> bool:
    if _image_guard_rejects(local_path):
        return False
    return _upload_drive_before_guard(local_path, filename)


def upload_drive_fresh(local_path, filename: str) -> bool:
    # Check BEFORE the old Drive file is deleted.
    if _image_guard_rejects(local_path):
        return False
    return _upload_drive_fresh_before_guard(local_path, filename)


_process_before_meta_v74 = process


def process(url: str, password: str = ""):
    if not _image_guard_applies(url):
        return _process_before_meta_v74(url, password)
    was_active = _image_guard_active()
    _IMG_GUARD.active = True
    try:
        return _process_guarded(url, password)
    finally:
        _IMG_GUARD.active = was_active


def _process_guarded(url: str, password: str = ""):
    try:
        if not _policy_done(url, META_POLICY_TAG):
            verdict = _cached_image_verdict(url)
            if verdict == "good" and check_drive_cached_image(url):
                print("[V7.5 CACHE OK] cached article image is a product photo -> keep")
                _mark_policy_done(url, META_POLICY_TAG)
                return True
            key = normalize_cache_url(url)
            if verdict == "bad":
                print("[V7.5 CACHE BAD] cached image is a logo / close-up -> download again")
                _SKIP_CACHE_FOR.add(key)
            try:
                ok = _process_before_meta_v74(url, password)
            finally:
                _SKIP_CACHE_FOR.discard(key)
            if ok:
                _mark_policy_done(url, META_POLICY_TAG)
            return ok
        return _process_before_meta_v74(url, password)
    except Exception as e:
        print(f"[META V7.5 PROCESS WRAPPER ERROR] {url} -> {e}")
        return False


# ===== RUN PROGRESS + /status (for the Sheet's Auto Retry) =====
# The Sheet's Auto Retry asks "is Python still downloading?" so it keeps inserting
# images while the runner works and stops once the runner is done and nothing is
# missing any more.
_RUN_STATUS_LOCK = threading.Lock()
RUN_STATUS = {
    "running": False, "total": 0, "done": 0, "ok": 0, "fail": 0,
    "current_row": None, "current_url": "", "started_at": None, "finished_at": None,
    "last_summary": None,
}
_run_status_rows = {}


def _run_status_update(**kw):
    with _RUN_STATUS_LOCK:
        RUN_STATUS.update(kw)


def run_status_snapshot() -> dict:
    with _RUN_STATUS_LOCK:
        snap = dict(RUN_STATUS)
    snap["busy"] = RUNNER_BUSY_LOCK.locked() or snap["running"]
    snap["now"] = time.time()
    return snap


_run_jobs_before_status = run_jobs


def run_jobs(jobs):
    jobs = list(jobs or [])
    _run_status_rows.clear()
    for j in jobs:
        _run_status_rows.setdefault(j.get("url"), j.get("row"))
    _run_status_update(running=True, total=len(jobs), done=0, ok=0, fail=0, current_row=None,
                       current_url="", started_at=time.time(), finished_at=None)
    summary = None
    try:
        summary = _run_jobs_before_status(jobs)
        return summary
    finally:
        last = None
        if isinstance(summary, dict):
            last = {k: summary.get(k) for k in ("ok", "fail", "total") if k in summary}
        _run_status_update(running=False, current_row=None, current_url="",
                           finished_at=time.time(), last_summary=last)


_process_before_status = process


def process(url: str, password: str = ""):
    tracking = RUN_STATUS["running"]
    if tracking:
        _run_status_update(current_url=url, current_row=_run_status_rows.get(url))
    result = False
    try:
        result = _process_before_status(url, password)
        return result
    finally:
        if tracking:
            with _RUN_STATUS_LOCK:
                RUN_STATUS["done"] += 1
                RUN_STATUS["ok" if result else "fail"] += 1


@flask_app.route("/status", methods=["GET"])
def api_status():
    token = request.args.get("token") or request.headers.get("X-Runner-Token") or ""
    if token != RUNNER_TOKEN:
        return jsonify({"error": "invalid token"}), 403
    return jsonify(run_status_snapshot()), 200


# ===== V7.6: style-code links + "the Sheet can always find the file" =====
# Rows like ".../victor-solomon-nike-blue-trophies/#IR2074-400" point at ONE colourway in
# a multi-shoe article. Before: the cache key dropped "#IR2074-400", so the row hit the
# article's cache entry, Python said OK, but no file md5(<row url>).jpg existed and the
# Sheet showed "Không insert được URL".
_STYLE_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{3,30}$")


def _style_code_from_url(url: str) -> str:
    try:
        frag = urlparse(url or "").fragment.strip()
    except Exception:
        return ""
    if frag and _STYLE_CODE_RE.match(frag) and re.search(r"\d", frag) and re.search(r"[A-Za-z]", frag):
        return frag.lower()
    return ""


_normalize_cache_url_before_v76 = normalize_cache_url


def normalize_cache_url(url: str) -> str:
    base = _normalize_cache_url_before_v76(url)
    code = _style_code_from_url(url)
    return f"{base}#{code}" if code else base


def _job_style_code() -> str:
    return _style_code_from_url(getattr(_IMG_GUARD, "job_url", "") or "")


def _style_code_boost(src: str) -> float:
    code = _job_style_code()
    if not code or not src:
        return 0.0
    name = src.lower().split("?", 1)[0].rsplit("/", 1)[-1]
    if code not in name:
        return 0.0
    boost = 5000.0
    if not re.search(r"-\d{2,4}x\d{2,4}\.[a-z]+$", name):
        boost += 200.0                        # original, not a WordPress thumbnail
    if re.search(re.escape(code) + r"\.[a-z]+$", name):
        boost += 100.0                        # main photo of that code
    return boost


_extract_metadata_image_urls_before_v76 = extract_metadata_image_urls_from_html


def extract_metadata_image_urls_from_html(html: str, base_url: str = ""):
    out = _extract_metadata_image_urls_before_v76(html, base_url)
    if _job_style_code():
        for c in out:
            c["score"] += _style_code_boost(c["src"])
        out.sort(key=lambda x: x["score"], reverse=True)
    return out


_score_browser_image_url_before_v76 = _score_browser_image_url


def _score_browser_image_url(u, source, width, height):
    score = _score_browser_image_url_before_v76(u, source, width, height)
    if score <= -999000:
        return score
    return score + _style_code_boost(u)


def _expected_sheet_filename(url: str):
    """File name the Sheet's Apps Script looks for (non-Yupoo: md5 of the cell URL)."""
    if not url or is_yupoo(url):
        return None
    return f"{md5_text(url)}.jpg"


def ensure_sheet_file(url: str) -> bool:
    """
    After a successful run, make sure Drive has the exact file the Sheet will look for.
    When the image was stored under another name (shared cache entry, trailing '/',
    style-code row...), copy it to the expected name.
    """
    name = _expected_sheet_filename(url)
    if not name:
        return True
    try:
        service = get_drive()
        if find_drive_file(service, name):
            return True
        for other in get_cached_filenames_for_url(url):
            if other == name:
                continue
            local = TEMP_DIR / other
            if local.exists():
                target = TEMP_DIR / name
                shutil.copyfile(local, target)
                if _upload_drive_before_guard(target, name):
                    remember_image_cache(url, name)
                    print(f"[SHEET FILE] {other} -> {name} (uploaded copy)")
                    return True
            fid = find_drive_file(service, other)
            if fid:
                service.files().copy(
                    fileId=fid, body={"name": name, "parents": [DRIVE_FOLDER_ID]}, supportsAllDrives=True
                ).execute()
                remember_image_cache(url, name)
                print(f"[SHEET FILE] {other} -> {name} (Drive copy)")
                return True
        print(f"[SHEET FILE WARN] Drive has no {name} for {url} - the Sheet will not find this image")
    except Exception as e:
        print(f"[SHEET FILE WARN] {name}: {e}")
    return False


_process_before_v76 = process


def process(url: str, password: str = ""):
    prev_job = getattr(_IMG_GUARD, "job_url", None)
    _IMG_GUARD.job_url = url
    try:
        ok = _process_before_v76(url, password)
    finally:
        _IMG_GUARD.job_url = prev_job
    if ok:
        ensure_sheet_file(url)
    return ok


# ===== DRIVE TRASH PURGE (permanent delete) =====
# Images removed from the tool's Drive folder (by hand or by Apps Script after it
# inserts them into the Sheet) go to the Drive trash and keep using storage for
# 30 days. This permanently deletes trashed IMAGE files of DRIVE_FOLDER_ID only.
DRIVE_PURGE_TRASH = True
DRIVE_PURGE_INTERVAL_SEC = 15 * 60


def purge_drive_folder_trash(service=None) -> int:
    """Permanently delete trashed images of DRIVE_FOLDER_ID. Returns the number deleted."""
    try:
        service = service or get_drive()
        q = f"'{DRIVE_FOLDER_ID}' in parents and trashed=true and mimeType contains 'image/'"
        items, token = [], None
        while True:
            res = service.files().list(
                q=q, fields="nextPageToken,files(id,name,size)", pageSize=1000, pageToken=token,
                supportsAllDrives=True, includeItemsFromAllDrives=True,
            ).execute()
            items.extend(res.get("files", []))
            token = res.get("nextPageToken")
            if not token:
                break
    except Exception as e:
        print(f"[DRIVE PURGE] cannot list trash: {e}")
        return 0
    deleted, freed = 0, 0
    for f in items:
        try:
            service.files().delete(fileId=f["id"], supportsAllDrives=True).execute()
            deleted += 1
            freed += int(f.get("size") or 0)
        except Exception as e:
            if "404" in str(e) or "not found" in str(e).lower():
                deleted += 1          # already gone (emptied meanwhile) -> goal reached
                continue
            print(f"[DRIVE PURGE WARN] {f.get('name')}: {str(e)[:160]}")
    if items:
        print(f"[DRIVE PURGE] permanently deleted {deleted}/{len(items)} trashed image(s), freed {freed / 1e6:.1f} MB")
    return deleted


def start_drive_trash_purger():
    """Purge now, then every DRIVE_PURGE_INTERVAL_SEC in a background thread."""
    if not DRIVE_PURGE_TRASH:
        return None

    def loop():
        while True:
            try:
                purge_drive_folder_trash()
            except Exception as e:
                print(f"[DRIVE PURGE ERROR] {e}")
            time.sleep(DRIVE_PURGE_INTERVAL_SEC)

    t = threading.Thread(target=loop, name="drive-trash-purger", daemon=True)
    t.start()
    return t


# ================= START =================
if __name__ == "__main__":
    print("🚀 Hybrid Runner Started")
    print(f"📂 TEMP_DIR      : {TEMP_DIR.resolve()}")
    print(f"📄 SHEET_ID      : {GOOGLE_SHEET_ID}")
    print(f"📄 SHEET_NAME    : {GOOGLE_SHEET_NAME or '(ACTIVE/DEFAULT)'}")
    print(f"📁 DRIVE_FOLDER  : {DRIVE_FOLDER_ID}")
    print(f"👤 PROFILE DIR   : {YUPOO_PROFILE_DIR.resolve()}")
    print(f"🌐 STORE CACHE   : {STORE_DOMAIN_CACHE_FILE.resolve()} | domains={len(load_store_unlocked_domains())}")
    print(f"🖼  BLOB LIMITS   : max {BLOB_MAX_BYTES//1000} KB / {BLOB_MAX_PIXELS//1000}K px / edge ≤ {MAX_EDGE}px")
    _load_yupoo_ai_cache_from_disk()
    print(f"🧠 AI CLASS CACHE: {YUPOO_AI_CACHE_FILE.resolve()} | cached={len(_YUPOO_AI_CACHE_MEM)}")
    print(f"🧠 AI SELECTOR    : import_ok={AI_SELECTOR_IMPORT_OK} error={AI_SELECTOR_IMPORT_ERROR or '(none)'}")
    print(f"👟 SNEAKERNEWS   : Chrome profile={SNEAKERNEWS_CHROME_PROFILE_DIR.resolve()} | ua_saved={SNEAKERNEWS_UA_FILE.exists()}")

    age = profile_age_days()
    if age is None:
        print("👤 PROFILE STATUS: chưa có profile saved")
    else:
        print(f"👤 PROFILE STATUS: age={age:.1f} days | fresh={profile_is_fresh()}")

    if DRIVE_PURGE_TRASH:
        print(f"🗑  DRIVE TRASH   : images trashed from the folder are deleted permanently "
              f"(now + every {DRIVE_PURGE_INTERVAL_SEC // 60} min)")
        start_drive_trash_purger()

    flask_app.run(host="127.0.0.1", port=PORT, debug=False)