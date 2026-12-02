"""
Simulated environment for testing yupoo_runner without network, Google or GPU.

- Synthetic product photos drawn with PIL (composite / single / close-up / chart / tag ...).
- FakeDrive: minimal Google Drive v3 files() service.
- FakeTangmaServer: fake requests.Session serving a tangma product page and its
  images with scripted behaviours (ok / timeout / 404 / bad bytes / 500).
- FakeClock: deterministic time for the per-link time budget.
"""

import io
import re
import threading
from urllib.parse import urlsplit, unquote_to_bytes

import requests
from PIL import Image, ImageDraw

BG_GREY = (209, 209, 209)      # tangma studio background
BG_WHITE = (255, 255, 255)

WHITE = (246, 246, 246)
YELLOW = (226, 178, 30)
BLACK = (22, 22, 22)
NAVY = (28, 38, 78)
GREY = (150, 150, 150)
RED = (190, 30, 40)
GREEN = (30, 140, 60)
BLUE = (30, 70, 200)
PINK = (235, 120, 170)
BROWN = (120, 75, 40)
ORANGE = (240, 120, 20)
PURPLE = (110, 40, 150)


def to_jpeg(img: Image.Image, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _shorts(draw, x0, y0, w, h, color):
    draw.rectangle((x0, y0, x0 + w, y0 + int(h * 0.15)), fill=color)
    draw.polygon([
        (x0, y0 + int(h * 0.15)), (x0 + w, y0 + int(h * 0.15)),
        (x0 + int(w * 1.04), y0 + h), (x0 + int(w * 0.55), y0 + h),
        (x0 + int(w * 0.5), y0 + int(h * 0.45)), (x0 + int(w * 0.45), y0 + h),
        (x0 - int(w * 0.04), y0 + h),
    ], fill=color)


def _tshirt(draw, x0, y0, w, h, color):
    # wide sleeves + boxy body: silhouette clearly different from shorts
    draw.polygon([
        (x0 + int(w * 0.30), y0), (x0 + int(w * 0.70), y0),
        (x0 + w, y0 + int(h * 0.22)), (x0 + int(w * 0.85), y0 + int(h * 0.38)),
        (x0 + int(w * 0.78), y0 + int(h * 0.30)), (x0 + int(w * 0.78), y0 + h),
        (x0 + int(w * 0.22), y0 + h), (x0 + int(w * 0.22), y0 + int(h * 0.30)),
        (x0 + int(w * 0.15), y0 + int(h * 0.38)), (x0, y0 + int(h * 0.22)),
    ], fill=color)


def product(color, bg=BG_GREY, size=(800, 800), shape="shorts", logo=None) -> bytes:
    """One complete product centred with margin (tangma studio shot)."""
    W, H = size
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    w, h = int(W * 0.50), int(H * 0.62)
    x0, y0 = (W - w) // 2, (H - h) // 2
    (_tshirt if shape == "tshirt" else _shorts)(d, x0, y0, w, h, color)
    if logo:
        d.ellipse((x0 + int(w * 0.6), y0 + int(h * 0.6), x0 + int(w * 0.75), y0 + int(h * 0.72)), fill=logo)
    return to_jpeg(img)


def two_tone_product(c1, c2, bg=BG_GREY) -> bytes:
    """Single garment in two colours (must NOT be taken as a composite)."""
    img = Image.new("RGB", (800, 800), bg)
    d = ImageDraw.Draw(img)
    _shorts(d, 200, 150, 400, 500, c1)
    mask = Image.new("L", (800, 800), 0)
    ImageDraw.Draw(mask).rectangle((400, 0, 800, 800), fill=255)
    over = Image.new("RGB", (800, 800), bg)
    _shorts(ImageDraw.Draw(over), 200, 150, 400, 500, c2)
    img.paste(over, (0, 0), mask)
    return to_jpeg(img)


def composite(colors=(WHITE, YELLOW, BLACK), bg=BG_GREY, touch_edges=False) -> bytes:
    """Several colourways of the same item in one shot (overlapping, like tangma)."""
    img = Image.new("RGB", (800, 800), bg)
    d = ImageDraw.Draw(img)
    n = len(colors)
    w = 300
    start = 0 if touch_edges else 60
    span = (800 - 2 * start - w) // max(1, n - 1)
    for i, c in enumerate(colors):
        _shorts(d, start + i * span, 220, w, 380, c)
    return to_jpeg(img)


def closeup_fabric(color=BLACK, bg=(230, 230, 230)) -> bytes:
    """Fabric filling the frame (touches left, right and bottom)."""
    img = Image.new("RGB", (800, 533), bg)
    ImageDraw.Draw(img).rectangle((0, 180, 800, 533), fill=color)
    return to_jpeg(img)


def size_chart() -> bytes:
    """Table spanning the full width on white."""
    img = Image.new("RGB", (800, 385), BG_WHITE)
    d = ImageDraw.Draw(img)
    for y in range(20, 380, 60):
        d.rectangle((0, y, 799, y + 8), fill=(40, 40, 40))
    for x in range(0, 800, 110):
        d.rectangle((x, 20, x + 6, 368), fill=(40, 40, 40))
    return to_jpeg(img)


def hang_tag() -> bytes:
    """Tag/strap spanning the full height."""
    img = Image.new("RGB", (800, 533), (235, 235, 235))
    ImageDraw.Draw(img).rectangle((330, 0, 470, 533), fill=BLACK)
    return to_jpeg(img)


def logo_patch_on_white() -> bytes:
    """Close-up photo of a logo patch pasted on white: geometry thinks it's a product."""
    img = Image.new("RGB", (800, 800), BG_WHITE)
    d = ImageDraw.Draw(img)
    d.rectangle((60, 120, 740, 680), fill=BLACK)
    d.ellipse((220, 250, 580, 550), fill=(20, 90, 90))
    return to_jpeg(img)


def lifestyle_hanger(color=BLACK, bg=(70, 70, 70)) -> bytes:
    """Garment on a hanger, cut by top and bottom edges, dark room: geometry says DETAIL."""
    img = Image.new("RGB", (800, 800), bg)
    _shorts(ImageDraw.Draw(img), 230, 0, 340, 800, color)
    return to_jpeg(img)


def empty(bg=BG_GREY) -> bytes:
    return to_jpeg(Image.new("RGB", (800, 800), bg))


def tiny() -> bytes:
    return to_jpeg(Image.new("RGB", (150, 150), RED))


def solid_tile(color, size=(800, 800)) -> bytes:
    """Plain product-like tile for grid placement checks."""
    img = Image.new("RGB", size, BG_WHITE)
    ImageDraw.Draw(img).rectangle((150, 150, 650, 650), fill=color)
    return to_jpeg(img)


# ---------------------------------------------------------------- Google Drive
class _Exec:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeDrive:
    """files().list/create/update/delete with an in-memory name->id table."""

    def __init__(self, existing=None, fail_delete=False, fail_list=False):
        self.by_name = dict(existing or {})
        self.calls = []
        self.fail_delete = fail_delete
        self.fail_list = fail_list
        self._next = 1000

    def files(self):
        return self

    trash = None            # list of {"id","name","size","mimeType"} in the Drive trash
    trash_page_size = 1000

    def list(self, q="", pageToken=None, **kw):
        def run():
            self.calls.append(("list", q))
            if self.fail_list:
                raise RuntimeError("drive list failed")
            if "trashed=true" in q:
                items = [t for t in (self.trash or [])
                         if "mimeType contains 'image/'" not in q or t.get("mimeType", "").startswith("image/")]
                start = int(pageToken or 0)
                page = items[start:start + self.trash_page_size]
                nxt = start + self.trash_page_size
                out = {"files": [dict(t) for t in page]}
                if nxt < len(items):
                    out["nextPageToken"] = str(nxt)
                return out
            m = re.search(r"name = '((?:[^'\\]|\\.)*)'", q)
            name = m.group(1).replace("\\'", "'") if m else ""
            fid = self.by_name.get(name)
            return {"files": [{"id": fid, "name": name}] if fid else []}
        return _Exec(run)

    def delete(self, fileId=None, **kw):
        def run():
            self.calls.append(("delete", fileId))
            if self.fail_delete is True or (isinstance(self.fail_delete, set) and fileId in self.fail_delete):
                raise RuntimeError("403 insufficientFilePermissions")
            if self.trash:
                self.trash = [t for t in self.trash if t["id"] != fileId]
            for n, i in list(self.by_name.items()):
                if i == fileId:
                    del self.by_name[n]
            return {}
        return _Exec(run)

    def create(self, body=None, media_body=None, **kw):
        def run():
            self._next += 1
            fid = f"id{self._next}"
            self.by_name[body["name"]] = fid
            self.calls.append(("create", body["name"]))
            return {"id": fid, "name": body["name"]}
        return _Exec(run)

    def update(self, fileId=None, media_body=None, **kw):
        def run():
            self.calls.append(("update", fileId))
            return {"id": fileId}
        return _Exec(run)

    def copy(self, fileId=None, body=None, **kw):
        def run():
            if fileId not in self.by_name.values():
                raise RuntimeError("404 File not found")
            self._next += 1
            fid = f"id{self._next}"
            self.by_name[body["name"]] = fid
            self.calls.append(("copy", fileId, body["name"]))
            return {"id": fid}
        return _Exec(run)

    def ops(self):
        return [c[0] for c in self.calls if c[0] != "list"]


# ---------------------------------------------------------------- tangma server
class _Resp:
    def __init__(self, status, content):
        self.status_code = status
        self.content = content


class FakeTangmaServer:
    """
    Acts as requests.Session for yupoo_runner._tangma_session().

    page(url, image_paths) registers a product page whose HTML lists the images.
    image(path, content, behaviour) registers an image. behaviour is a list consumed
    one item per request (last item repeats): "ok", "timeout", "connect", "404",
    "500", "bad" (non-image bytes). The image is served at the utf-8 quoted URL,
    or only at the gb18030 quoted URL when gbk_only=True.
    """

    BASE = "https://tangma2088.com"

    def __init__(self):
        self.pages = {}
        self.images = {}          # raw path -> dict
        self.requests = []        # (url, kind)
        self.page_behaviour = {}
        self.on_request = None    # optional callback, e.g. advance a FakeClock
        self._lock = threading.Lock()

    # -- setup
    def page(self, page_url, image_paths, behaviour=("ok",), extra_html=""):
        tags = "\n".join(
            f'<img width="160" height="120" data-original="{p}" class="lazyload" alt="" />'
            for p in image_paths
        )
        html = (
            '<html><head><meta charset="gb2312"></head><body>'
            '<img src="upfile/images/logo_1.gif" alt="logo" />'
            f"{extra_html}{tags}</body></html>"
        )
        self.pages[page_url] = html.encode("gb18030")
        self.page_behaviour[page_url] = list(behaviour)

    def image(self, path, content, behaviour=("ok",), gbk_only=False):
        self.images[path] = {"content": content, "behaviour": list(behaviour), "gbk_only": gbk_only}

    # -- session API
    headers = {}

    def mount(self, *a, **k):
        pass

    def _next(self, lst):
        return lst.pop(0) if len(lst) > 1 else lst[0]

    def _act(self, behaviour, content):
        if behaviour == "ok":
            return _Resp(200, content)
        if behaviour == "timeout":
            raise requests.exceptions.ReadTimeout("Read timed out. (read timeout=40)")
        if behaviour == "connect":
            raise requests.exceptions.ConnectionError("connection reset")
        if behaviour == "404":
            return _Resp(404, b"not found")
        if behaviour == "500":
            return _Resp(500, b"err")
        if behaviour == "bad":
            return _Resp(200, b"<html>not an image</html>")
        raise AssertionError(behaviour)

    def get(self, url, headers=None, timeout=None):
        with self._lock:
            if self.on_request:
                self.on_request(url)
            if url in self.pages:
                self.requests.append((url, "page"))
                return self._act(self._next(self.page_behaviour[url]), self.pages[url])

            parts = urlsplit(url)
            raw = unquote_to_bytes(parts.path)
            for path, spec in self.images.items():
                utf8_match = raw == path.encode("utf-8")
                gbk_match = raw == path.encode("gb18030")
                if not (utf8_match or gbk_match):
                    continue
                enc = "utf-8" if utf8_match else "gb18030"
                self.requests.append((path, enc))
                if spec["gbk_only"] and enc == "utf-8" and path.encode("utf-8") != path.encode("gb18030"):
                    return _Resp(404, b"not found")
                return self._act(self._next(spec["behaviour"]), spec["content"])
            self.requests.append((url, "unknown"))
            return _Resp(404, b"not found")

    def count(self, path):
        return sum(1 for p, _ in self.requests if p == path)


class FakeClock:
    """Replaces the `time` module inside yupoo_runner: time() advances only via tick/auto."""

    def __init__(self, start=1_000_000.0, auto=0.0):
        self.now = start
        self.auto = auto
        self.sleeps = []

    def time(self):
        self.now += self.auto
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)

    def tick(self, s):
        self.now += s
