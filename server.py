#!/usr/bin/env python3
"""Control-surface lab. The public document is the shell. The frame is drawn here."""

from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
import uuid
import urllib.error
import urllib.request
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import browser

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))
TARGET_ORIGIN = os.environ.get("TARGET_ORIGIN", "").rstrip("/")
MAX_SESSIONS = int(os.environ.get("MAX_SESSIONS", "4"))
# session: one Chromium tab per visit. shared: one picture until input.
# markup: sanitized HTML, no Chromium. List files and scripts are not returned.
MODE = os.environ.get("SURFACE_MODE", "session")
SHARED_SECONDS = float(os.environ.get("SHARED_FRAME_SECONDS", "2"))
MARKUP_SECONDS = float(os.environ.get("MARKUP_SECONDS", "5"))
ASSETS = {".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".woff", ".woff2"}
MARKUP_CACHE: dict[str, tuple[float, bytes]] = {}
CHROME: browser.Browser | None = None
SESSIONS: dict[str, dict] = {}
LOCK = threading.Lock()
START = threading.Lock()
SHARED_LOCK = threading.Lock()
SHARED: dict = {"page": None, "path": "", "size": (0, 0), "jpeg": b"", "at": 0.0}
IDLE_SECONDS = 60


def log(message: str) -> None:
    print(message, flush=True)


def _ext(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def _private_ref(value: str) -> bool:
    lower = value.lower().split("?", 1)[0].split("#", 1)[0]
    return (
        lower.endswith((".json", ".js", ".mjs"))
        or "/api/" in lower
        or lower.startswith("javascript:")
    )


def _attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


class _Strip(HTMLParser):
    """Drop scripts and any link that would fetch the catalog."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.skip = False

    def handle_decl(self, decl: str) -> None:
        self.out.append(f"<!{decl}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "iframe"}:
            self.skip = True
            return
        kept = []
        for key, value in attrs:
            if key.lower().startswith("on"):
                continue
            if value and key.lower() in {"href", "src", "action"} and _private_ref(value):
                continue
            kept.append((key, value))
        rendered = "".join(
            f" {key}" if value is None else f' {key}="{_attr(value)}"' for key, value in kept
        )
        self.out.append(f"<{tag}{rendered}>")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "iframe"}:
            self.skip = False
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)

    def handle_entityref(self, name: str) -> None:
        if not self.skip:
            self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if not self.skip:
            self.out.append(f"&#{name};")


def _origin_get(path: str) -> tuple[bytes, str]:
    with urllib.request.urlopen(TARGET_ORIGIN + path, timeout=10) as response:
        ctype = response.headers.get("Content-Type", "application/octet-stream")
        return response.read(), ctype.split(";", 1)[0]


def _markup(path: str) -> bytes:
    now = time.time()
    cached = MARKUP_CACHE.get(path)
    if cached and now - cached[0] < MARKUP_SECONDS:
        return cached[1]
    raw, _ctype = _origin_get(path)
    parser = _Strip()
    parser.feed(raw.decode("utf-8", errors="replace"))
    body = "".join(parser.out).encode("utf-8")
    MARKUP_CACHE[path] = (time.time(), body)
    return body


def _drop(sid: str) -> None:
    session = SESSIONS.pop(sid, None)
    if not session:
        return
    page = session.get("page")
    chrome = _chrome()
    if page is not None and chrome is not None:
        chrome.close_page(page)


def _reap() -> None:
    """Drop idle tabs, then the oldest tab, so a refresh can open a new one."""
    now = time.time()
    stale = [sid for sid, session in SESSIONS.items() if now - session["seen"] > IDLE_SECONDS]
    for sid in stale:
        _drop(sid)
    while len(SESSIONS) >= MAX_SESSIONS:
        oldest = min(SESSIONS, key=lambda sid: SESSIONS[sid]["seen"])
        _drop(oldest)


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _widgets(width: int, height: int) -> list[dict]:
    pad = 24
    return [
        {"id": "count", "label": "Count", "x": pad, "y": 88, "w": min(180, width - pad * 2), "h": 44},
        {"id": "swatch", "label": "Swatch", "x": pad, "y": 144, "w": min(180, width - pad * 2), "h": 56},
        {"id": "csv", "label": "CSV", "x": pad, "y": 216, "w": min(180, width - pad * 2), "h": 44},
        {"id": "xls", "label": "Excel", "x": pad, "y": 272, "w": min(180, width - pad * 2), "h": 44},
    ]


def _hit(session: dict, x: float, y: float) -> str:
    for widget in reversed(_widgets(session["width"], session["height"])):
        if widget["x"] <= x <= widget["x"] + widget["w"] and widget["y"] <= y <= widget["y"] + widget["h"]:
            return widget["id"]
    return ""


def _new_session(width: int, height: int, dpr: float) -> dict:
    now = time.time()
    return {
        "width": max(200, min(width, 1600)),
        "height": max(200, min(height, 2000)),
        "dpr": dpr if dpr > 0 else 1,
        "count": 0,
        "hover": "",
        "log": "Waiting for input",
        "seen": now,
        "page": None,
    }


TARGET = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
  body { margin: 0; background: #0f172a; color: #e2e8f0; font: 16px Segoe UI, sans-serif; }
  button { position: absolute; left: 24px; width: 180px; height: 44px; color: #ecfdf5; background: #1e293b; border: 1px solid #86efac; border-radius: 8px; }
  #swatch { top: 144px; height: 56px; }
  #count { top: 88px; } #csv { top: 216px; } #xls { top: 272px; }
  #log { position: absolute; left: 24px; bottom: 28px; }
</style></head><body>
  <h1 style="margin:16px 24px;font-size:22px">Server frame</h1>
  <button id="count">Count 0</button>
  <button id="swatch">Swatch</button>
  <button id="csv">CSV</button>
  <button id="xls">Excel</button>
  <div id="log">Waiting for input</div>
  <script>
    var clicks = 0;
    document.getElementById("count").onclick = function () {
      clicks += 1; this.textContent = "Count " + clicks; document.getElementById("log").textContent = "Clicked count";
    };
    document.getElementById("csv").onclick = function () { document.body.dataset.download = "csv"; document.getElementById("log").textContent = "Download csv"; };
    document.getElementById("xls").onclick = function () { document.body.dataset.download = "xls"; document.getElementById("log").textContent = "Download xls"; };
    document.getElementById("swatch").onmouseenter = function () { this.style.background = "#166534"; };
  </script>
</body></html>
"""


def _chrome() -> browser.Browser | None:
    global CHROME
    if CHROME is not None:
        return CHROME
    with START:
        if CHROME is not None:
            return CHROME
        if not browser.chrome_available():
            log(f"chrome missing at {browser.CHROME}")
            return None
        try:
            CHROME = browser.Browser()
        except Exception as exc:
            log(f"chrome start failed: {exc}")
            CHROME = None
        return CHROME


def _safe_path(value: str) -> str:
    path = value if value.startswith("/") and not value.startswith("//") else "/"
    if "\\" in path or "://" in path:
        return "/"
    return path[:2000]


def _shared_jpeg(path: str, width: int, height: int) -> bytes:
    """One Chromium page for visitors who have not clicked or scrolled yet."""
    now = time.time()
    with SHARED_LOCK:
        same = SHARED["path"] == path and SHARED["size"] == (width, height)
        if same and SHARED["jpeg"] and now - float(SHARED["at"]) < SHARED_SECONDS:
            return bytes(SHARED["jpeg"])
        chrome = _chrome()
        if chrome is None:
            raise RuntimeError("chrome missing")
        page = SHARED["page"]
        if page is None:
            page = chrome.new_page(TARGET_ORIGIN + path)
            SHARED["page"] = page
        elif not same:
            browser.navigate(page, TARGET_ORIGIN + path)
        if SHARED["size"] != (width, height):
            browser.resize(page, width, height, 1)
        jpeg = browser.screenshot(page)
        SHARED["path"] = path
        SHARED["size"] = (width, height)
        SHARED["jpeg"] = jpeg
        SHARED["at"] = time.time()
        return jpeg


def _promote(session: dict) -> None:
    """Open a private tab on the first click, wheel, or key."""
    if MODE != "shared" or session.get("page") or not TARGET_ORIGIN:
        return
    log(f"promote path={session.get('path') or '/'}")
    _open_page(session)


def _open_page(session: dict) -> None:
    chrome = _chrome()
    if chrome is None:
        return
    try:
        if TARGET_ORIGIN:
            url = TARGET_ORIGIN + session.get("path", "/")
        else:
            url = f"http://127.0.0.1:{PORT}/target.html"
        session["page"] = chrome.new_page(url)
        browser.resize(session["page"], session["width"], session["height"], session["dpr"])
    except Exception as exc:
        print(f"chrome page failed: {exc}", flush=True)
        session["page"] = None


def _public_path(session: dict) -> str:
    if not session.get("page"):
        return session.get("path") or "/"
    href = browser.current_url(session["page"])
    if TARGET_ORIGIN and href.startswith(TARGET_ORIGIN):
        return href[len(TARGET_ORIGIN) :] or "/"
    return session.get("path") or "/"


def _rows(session: dict) -> list[dict]:
    return [
        {"show": "Sample One", "romaji": "Sanpuru", "type": "TV", "anilist_score": 86, "max_players": 2, "clicks": session["count"]},
        {"show": "Sample Two", "romaji": "Sanpuru Tsu", "type": "MOVIE", "anilist_score": 74, "max_players": 4, "clicks": session["count"]},
    ]


def _csv(session: dict) -> bytes:
    rows = _rows(session)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]), lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _xls(session: dict) -> bytes:
    rows = _rows(session)
    keys = list(rows[0])

    def xml(value: object) -> str:
        return _esc("" if value is None else str(value))

    body = "<Row>" + "".join(f'<Cell><Data ss:Type="String">{xml(key)}</Data></Cell>' for key in keys) + "</Row>"
    for row in rows:
        body += "<Row>" + "".join(
            f'<Cell><Data ss:Type="{"Number" if isinstance(row[key], int) else "String"}">{xml(row[key])}</Data></Cell>'
            for key in keys
        ) + "</Row>"
    return (
        '<?xml version="1.0"?>'
        '<?mso-application progid="Excel.Sheet"?>'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
        f"<Worksheet ss:Name=\"Surface\"><Table>{body}</Table></Worksheet></Workbook>"
    ).encode("utf-8")


def _apply(session: dict, event: dict) -> dict | None:
    kind = event.get("type") or ""
    if MODE == "shared" and kind in ("pointerdown", "wheel", "key"):
        _promote(session)
    if kind == "surface":
        session["width"] = max(200, min(int(event.get("width") or session["width"]), 2560))
        session["height"] = max(200, min(int(event.get("height") or session["height"]), 1440))
        dpr = float(event.get("dpr") or 1)
        session["dpr"] = 1 if dpr <= 0 else min(dpr, 1)
        session["log"] = f"Surface {session['width']}×{session['height']} @ {session['dpr']:g}x"
        if session.get("page"):
            browser.resize(session["page"], session["width"], session["height"], session["dpr"])
        return None
    x = float(event.get("x") or 0)
    y = float(event.get("y") or 0)
    page = session.get("page")
    if page and kind == "key":
        browser.press(page, str(event.get("key") or ""))
        session["log"] = f"Key {event.get('key') or ''}"
        session["seen"] = time.time()
        session["path"] = _public_path(session)
        return {"path": session["path"]}
    if page and kind == "scroll":
        browser.scroll_by(
            page,
            x,
            y,
            float(event.get("deltaX") or 0),
            float(event.get("deltaY") or 0),
        )
        session["seen"] = time.time()
        return None
    if page and kind == "wheel":
        browser.wheel(page, x, y, float(event.get("deltaY") or 0), float(event.get("deltaX") or 0))
        session["seen"] = time.time()
        return None
    if page and kind.startswith("pointer"):
        browser.pointer(page, kind, x, y)
        if TARGET_ORIGIN:
            session["seen"] = time.time()
            if kind == "pointerup":
                session["path"] = _public_path(session)
                log(f"click -> {session['path']}")
                return {"path": session["path"]}
            return None
        session["log"] = browser.page_text(page, "document.getElementById('log').textContent")
        if kind == "pointerup":
            kind_name = browser.page_text(page, "document.body.dataset.download || ''")
            if kind_name in ("csv", "xls"):
                browser.page_text(page, "document.body.dataset.download = ''")
                name = "surface-lab.csv" if kind_name == "csv" else "surface-lab.xls"
                session["seen"] = time.time()
                return {"download": kind_name, "filename": name}
            session["seen"] = time.time()
            return None
        session["seen"] = time.time()
        return None
    target = _hit(session, x, y)
    if kind == "pointermove":
        session["hover"] = target
        session["log"] = f"Move {int(x)},{int(y)} {target or 'page'}"
    elif kind == "pointerdown":
        if target == "count":
            session["count"] += 1
        session["log"] = f"Down {int(x)},{int(y)} {target or 'page'}"
    elif kind == "pointerup":
        session["log"] = f"Up {int(x)},{int(y)} {target or 'page'}"
        session["seen"] = time.time()
        if target in ("csv", "xls"):
            session["log"] = f"Download {target}"
            name = "surface-lab.csv" if target == "csv" else "surface-lab.xls"
            return {"download": target, "filename": name}
        return None
    elif kind == "wheel":
        session["log"] = f"Wheel {int(event.get('deltaY') or 0)} at {int(x)},{int(y)}"
    elif kind == "key":
        session["log"] = f"Key {event.get('key') or ''}"
    else:
        session["log"] = kind or "ignored"
    session["seen"] = time.time()
    return None


def _frame(session: dict) -> str:
    width = session["width"]
    height = session["height"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#0f172a"/>',
        f'<text x="24" y="42" fill="#e2e8f0" font-family="Segoe UI, sans-serif" font-size="22">Server frame</text>',
        f'<text x="24" y="68" fill="#94a3b8" font-family="Segoe UI, sans-serif" font-size="14">Count {session["count"]}</text>',
    ]
    for widget in _widgets(width, height):
        hot = session["hover"] == widget["id"]
        fill = "#166534" if hot else "#1e293b"
        parts.append(
            f'<rect x="{widget["x"]}" y="{widget["y"]}" width="{widget["w"]}" height="{widget["h"]}" rx="8" fill="{fill}" stroke="#86efac"/>'
        )
        parts.append(
            f'<text x="{widget["x"] + 16}" y="{widget["y"] + 30}" fill="#ecfdf5" font-family="Segoe UI, sans-serif" font-size="16">{_esc(widget["label"])}</text>'
        )
    parts.append(
        f'<text x="24" y="{height - 28}" fill="#cbd5e1" font-family="Segoe UI, sans-serif" font-size="14">{_esc(session["log"])}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>Surface lab</title>
  <style>
    html, body { margin: 0; height: 100%; overflow: hidden; background: #111; overscroll-behavior: none; touch-action: none; }
    body { color: #e5e7eb; font: 14px/1.4 Segoe UI, sans-serif; }
    main, .device { width: 100%; height: 100%; height: 100dvh; }
    .surface { position: relative; width: 100%; height: 100%; background: #000; overflow: hidden; touch-action: none; }
    .surface img { width: 100%; height: 100%; object-fit: fill; display: block; pointer-events: none; user-select: none; will-change: transform; }
    .pad { position: absolute; inset: 0; touch-action: none; }
    #status { position: absolute; left: 16px; top: 16px; z-index: 2; color: #d1d5db; }
  </style>
</head>
<body>
  <main>
    <div class="device">
      <div class="surface" id="surface">
        <img id="frame" alt="">
        <p id="status"></p>
        <div class="pad" id="pad"></div>
      </div>
    </div>
  </main>
  <script>
    var surface = document.getElementById("surface");
    var frame = document.getElementById("frame");
    var pad = document.getElementById("pad");
    var session = "";
    var box = { width: 390, height: 700, dpr: 1 };
    var frameToken = 0;
    var frameBusy = false;

    function pictureRect() {
      var bounds = frame.getBoundingClientRect();
      var imageWidth = frame.naturalWidth || box.width;
      var imageHeight = frame.naturalHeight || box.height;
      var scale = Math.min(bounds.width / imageWidth, bounds.height / imageHeight);
      var width = imageWidth * scale;
      var height = imageHeight * scale;
      return {
        left: bounds.left + (bounds.width - width) / 2,
        top: bounds.top + (bounds.height - height) / 2,
        width: width,
        height: height,
        imageWidth: imageWidth,
        imageHeight: imageHeight
      };
    }

    function remotePoint(event) {
      var rect = pictureRect();
      var point = event.touches ? event.touches[0] : event;
      var x = (point.clientX - rect.left) * (rect.imageWidth / rect.width);
      var y = (point.clientY - rect.top) * (rect.imageHeight / rect.height);
      return { x: Math.round(x), y: Math.round(y) };
    }

    function send(body) {
      if (!session) return;
      fetch("/api/session/" + session + "/input", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ width: box.width, height: box.height, dpr: box.dpr }, body))
      }).then(function (response) { return response.json(); }).then(function (data) {
        if (data && data.path) {
          var here = location.pathname + location.search;
          if (data.path !== here) history.replaceState(null, "", data.path);
        }
        if (!data || !data.download) return;
        fetch("/api/session/" + session + "/export." + data.download).then(function (file) {
          return file.blob();
        }).then(function (blob) {
          var url = URL.createObjectURL(blob);
          var link = document.createElement("a");
          link.href = url;
          link.download = data.filename || "surface-lab.csv";
          link.click();
          URL.revokeObjectURL(url);
        });
      });
    }

    function viewSize() {
      var viewport = window.visualViewport;
      if (!viewport) return { width: window.innerWidth, height: window.innerHeight };
      return { width: viewport.width, height: viewport.height };
    }

    function measure() {
      var size = viewSize();
      document.documentElement.style.height = size.height + "px";
      document.body.style.height = size.height + "px";
      window.scrollTo(0, 0);
      box = { width: Math.max(200, Math.round(size.width)), height: Math.max(200, Math.round(size.height)), dpr: 1 };
      send({ type: "surface" });
      paint();
    }

    var queuedAck = null;
    function paint(ack) {
      if (!session) return;
      if (!ack && (finger || pan.x || pan.y)) return;
      if (frameBusy) {
        if (ack) queuedAck = ack;
        return;
      }
      frameBusy = true;
      var token = ++frameToken;
      fetch("/api/session/" + session + "/frame?t=" + token).then(function (response) {
        if (!response.ok) throw new Error("frame");
        return response.blob();
      }).then(function (blob) {
        if (token !== frameToken) return;
        var next = URL.createObjectURL(blob);
        var previous = frame.dataset.objectUrl || "";
        frame.dataset.objectUrl = next;
        frame.src = next;
        if (previous) URL.revokeObjectURL(previous);
        if (ack) {
          pan.x -= ack.x;
          pan.y -= ack.y;
          showPan();
        }
        document.getElementById("status").textContent = "";
      }).catch(function () {
        document.getElementById("status").textContent = "The picture did not load. Refresh.";
      }).then(function () {
        frameBusy = false;
        if (queuedAck) {
          var nextAck = queuedAck;
          queuedAck = null;
          paint(nextAck);
        }
      });
    }

    fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ path: location.pathname + location.search }, box))
    }).then(function (response) { return response.json(); }).then(function (data) {
      if (!data.id) {
        document.getElementById("status").textContent = "This page is full. Refresh in a moment.";
        return;
      }
      if (!data.ready) {
        document.getElementById("status").textContent = "The picture browser did not start. Refresh.";
        return;
      }
      session = data.id;
      measure();
      setInterval(paint, 350);
    }).catch(function () {
      document.getElementById("status").textContent = "The page did not start. Refresh.";
    });

    ["pointerdown", "pointerup"].forEach(function (type) {
      pad.addEventListener(type, function (event) {
        if (event.pointerType === "touch") return;
        var point = remotePoint(event);
        send({ type: type, x: point.x, y: point.y, button: event.button });
      });
    });
    var lastMove = 0;
    pad.addEventListener("pointermove", function (event) {
      if (event.pointerType === "touch") return;
      var now = Date.now();
      if (now - lastMove < 80) return;
      lastMove = now;
      var point = remotePoint(event);
      send({ type: "pointermove", x: point.x, y: point.y, button: event.button });
    });
    var finger = null;
    var pan = { x: 0, y: 0 };
    function showPan() {
      frame.style.transform = "translate3d(" + pan.x + "px," + pan.y + "px,0)";
    }
    function settlePan() {
      if (!pan.x && !pan.y) return;
      var screenX = pan.x;
      var screenY = pan.y;
      var rect = pictureRect();
      var sx = rect.width ? rect.imageWidth / rect.width : 1;
      var sy = rect.height ? rect.imageHeight / rect.height : 1;
      var point = remotePoint({ touches: [{ clientX: finger.x, clientY: finger.y }] });
      fetch("/api/session/" + session + "/input", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          type: "scroll",
          x: point.x,
          y: point.y,
          deltaX: Math.round(-screenX * sx),
          deltaY: Math.round(-screenY * sy),
          width: box.width,
          height: box.height,
          dpr: 1
        })
      }).then(function () {
        paint({ x: screenX, y: screenY });
      });
    }
    pad.addEventListener("touchstart", function (event) {
      var touch = event.changedTouches[0];
      finger = { x: touch.clientX, y: touch.clientY, moved: false };
    }, { passive: true });
    pad.addEventListener("touchmove", function (event) {
      if (!finger) return;
      var touch = event.changedTouches[0];
      var dx = touch.clientX - finger.x;
      var dy = touch.clientY - finger.y;
      if (Math.abs(dx) + Math.abs(dy) < 2) return;
      event.preventDefault();
      finger.moved = true;
      finger.x = touch.clientX;
      finger.y = touch.clientY;
      pan.x += dx;
      pan.y += dy;
      showPan();
    }, { passive: false });
    pad.addEventListener("touchend", function (event) {
      if (!finger) return;
      var dragged = finger.moved;
      if (dragged) {
        settlePan();
        finger = null;
        return;
      }
      finger = null;
      var touch = event.changedTouches[0];
      var point = remotePoint({ touches: [touch] });
      send({ type: "pointerdown", x: point.x, y: point.y, button: 0 });
      send({ type: "pointerup", x: point.x, y: point.y, button: 0 });
    });
    var wheelBag = { dx: 0, dy: 0, x: 0, y: 0, timer: 0 };
    pad.addEventListener("wheel", function (event) {
      event.preventDefault();
      var point = remotePoint(event);
      wheelBag.dx += event.deltaX || 0;
      wheelBag.dy += event.deltaY || 0;
      wheelBag.x = point.x;
      wheelBag.y = point.y;
      if (wheelBag.timer) return;
      wheelBag.timer = setTimeout(function () {
        wheelBag.timer = 0;
        var dx = Math.round(wheelBag.dx);
        var dy = Math.round(wheelBag.dy);
        var x = wheelBag.x;
        var y = wheelBag.y;
        wheelBag.dx = 0;
        wheelBag.dy = 0;
        fetch("/api/session/" + session + "/input", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type: "scroll", x: x, y: y, deltaX: dx, deltaY: dy, width: box.width, height: box.height, dpr: 1 })
        }).then(function () { paint(); });
      }, 40);
    }, { passive: false });
    window.addEventListener("keydown", function (event) {
      send({ type: "key", key: event.key });
    });
    window.addEventListener("resize", measure);
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", measure);
    }
  </script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except json.JSONDecodeError:
            return {}

    def _bytes(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if MODE == "markup" and TARGET_ORIGIN and not path.startswith("/api/session"):
            if path.startswith("/api/") or _ext(path) in {".json", ".js", ".mjs"}:
                self.send_error(404)
                return
            try:
                if _ext(path) in ASSETS:
                    body, ctype = _origin_get(path)
                    self._bytes(200, ctype, body)
                    return
                self._bytes(200, "text/html; charset=utf-8", _markup(path))
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                log(f"markup failed path={path} {exc}")
                self.send_error(502)
            return
        if path == "/target.html":
            body = TARGET.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/session/") and path.endswith("/url"):
            session_id = path.split("/")[3]
            with LOCK:
                session = SESSIONS.get(session_id)
            if not session:
                self._json(404, {"error": "no session"})
                return
            self._json(200, {"path": session.get("path") or "/"})
            return
        if not path.startswith("/api/") and (path in ("/", "/shell.html") or TARGET_ORIGIN):
            body = SHELL.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/session/") and (path.endswith("/frame") or path.endswith("/frame.svg")):
            session_id = path.split("/")[3]
            with LOCK:
                session = SESSIONS.get(session_id)
            if not session:
                self.send_error(404)
                return
            session["seen"] = time.time()
            if session.get("page"):
                body = browser.screenshot(session["page"])
                mime = "image/jpeg"
            elif MODE == "shared" and TARGET_ORIGIN:
                body = _shared_jpeg(session.get("path") or "/", session["width"], session["height"])
                mime = "image/jpeg"
            else:
                body = _frame(session).encode()
                mime = "image/svg+xml"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/session/") and (path.endswith("/export.csv") or path.endswith("/export.xls")):
            session_id = path.split("/")[3]
            with LOCK:
                session = SESSIONS.get(session_id)
            if not session:
                self.send_error(404)
                return
            excel = path.endswith("/export.xls")
            body = _xls(session) if excel else _csv(session)
            name = "surface-lab.xls" if excel else "surface-lab.csv"
            mime = "application/vnd.ms-excel" if excel else "text/csv; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/session":
            payload = self._read()
            with LOCK:
                _reap()
            session_id = uuid.uuid4().hex
            session = _new_session(int(payload.get("width") or 390), int(payload.get("height") or 700), float(payload.get("dpr") or 1))
            session["path"] = _safe_path(str(payload.get("path") or "/"))
            _open_page(session)
            with LOCK:
                _reap()
                SESSIONS[session_id] = session
            log(f"session {session_id} path={session['path']} page={'yes' if session.get('page') else 'no'}")
            self._json(200, {"id": session_id, "ready": bool(session.get("page"))})
            return
        if path.startswith("/api/session/") and path.endswith("/input"):
            session_id = path.split("/")[3]
            with LOCK:
                session = SESSIONS.get(session_id)
                if not session:
                    self._json(404, {"error": "no session"})
                    return
                command = _apply(session, self._read()) or {}
            self._json(200, {"ok": True, **command})
            return
        self.send_error(404)


def main() -> None:
    log(f"surface mode={MODE}")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
