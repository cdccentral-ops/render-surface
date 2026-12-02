"""Drive a local Chrome page. The shell never receives this document."""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

CDP_LOCK = threading.Lock()

CHROME = os.environ.get(
    "CHROME_PATH",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)


class Cdp:
    def __init__(self, url: str) -> None:
        host_port, path = url.split("://", 1)[1].split("/", 1)
        host, port = host_port.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self._buf = b""
        self.seq = 0

    def send(self, method: str, params: dict | None = None, timeout: float = 8) -> dict:
        self.seq += 1
        ident = self.seq
        payload = json.dumps({"id": ident, "method": method, "params": params or {}}).encode()
        mask = os.urandom(4)
        header = bytes([0x81, 0x80 | len(payload)]) if len(payload) < 126 else b"\x81\xfe" + len(payload).to_bytes(2, "big")
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)
        deadline = time.time() + timeout
        while time.time() < deadline:
            message = self._read()
            if message is None:
                continue
            data = json.loads(message)
            if data.get("id") == ident:
                return data
        raise TimeoutError(method)

    def _read(self) -> str | None:
        while len(self._buf) < 2:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("cdp closed")
            self._buf += chunk
        length = self._buf[1] & 0x7F
        offset = 2
        if length == 126:
            while len(self._buf) < 4:
                self._buf += self.sock.recv(4096)
            length = int.from_bytes(self._buf[2:4], "big")
            offset = 4
        elif length == 127:
            while len(self._buf) < 10:
                self._buf += self.sock.recv(4096)
            length = int.from_bytes(self._buf[2:10], "big")
            offset = 10
        while len(self._buf) < offset + length:
            self._buf += self.sock.recv(4096)
        frame = self._buf[offset : offset + length]
        self._buf = self._buf[offset + length :]
        if self._buf and (self._buf[0] & 0x0F) == 0x8:
            return None
        return frame.decode()


class Browser:
    def __init__(self) -> None:
        self.port = 0
        self.proc: subprocess.Popen | None = None
        # The image user has no home directory. Crashpad aborts Chromium without one.
        home = os.environ.get("TEMP", "/tmp")
        os.environ.setdefault("HOME", home)
        os.environ.setdefault("XDG_CONFIG_HOME", home)
        os.environ.setdefault("XDG_CACHE_HOME", home)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        profile = Path(home) / f"render-surface-chrome-{os.getpid()}-{self.port}"
        profile.mkdir(exist_ok=True)
        self.err_path = Path(home) / f"chrome-{self.port}.log"
        self.err_file = open(self.err_path, "ab")
        self.proc = subprocess.Popen(
            [
                CHROME,
                "--headless=new",
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--allow-insecure-localhost",
                "--remote-allow-origins=*",
            ]
            + (["--no-sandbox", "--disable-setuid-sandbox"] if os.environ.get("CHROME_NO_SANDBOX") == "1" else [])
            + ["about:blank"],
            stdout=subprocess.DEVNULL,
            stderr=self.err_file,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1).read()
                print(f"chrome ready port={self.port}", flush=True)
                return
            except OSError:
                time.sleep(0.2)
        detail = self.err_tail()
        self.stop()
        raise RuntimeError(f"chrome did not open a debugging port\n{detail}")

    def err_tail(self) -> str:
        try:
            self.err_file.flush()
            text = self.err_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = [line for line in text.splitlines() if line.strip()]
        return "\n".join(lines[-12:])

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        try:
            self.err_file.close()
        except OSError:
            return

    def new_page(self, url: str) -> Cdp:
        with CDP_LOCK:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/new?{url}", method="PUT")
            tab = json.load(urllib.request.urlopen(req, timeout=10))
            page = Cdp(tab["webSocketDebuggerUrl"])
            page.target_id = tab.get("id", "")
            page.debug_port = self.port
            page.send("Page.enable")
            page.send("Runtime.enable")
            page.send("Page.navigate", {"url": url})
            time.sleep(0.4)
            return page

    def close_page(self, page: Cdp) -> None:
        target = getattr(page, "target_id", "")
        if not target:
            return
        with CDP_LOCK:
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/close/{target}", timeout=3
                ).read()
            except OSError:
                return


def chrome_available() -> bool:
    return Path(CHROME).exists()


def navigate(page: Cdp, url: str) -> None:
    with CDP_LOCK:
        page.send("Page.navigate", {"url": url})
        time.sleep(0.3)


def resize(page: Cdp, width: int, height: int, dpr: float) -> None:
    with CDP_LOCK:
        _resize(page, width, height, dpr)


def _resize(page: Cdp, width: int, height: int, dpr: float) -> None:
    page.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": height, "deviceScaleFactor": dpr, "mobile": width <= 800},
    )


def pointer(page: Cdp, kind: str, x: float, y: float) -> None:
    names = {"pointerdown": "mousePressed", "pointerup": "mouseReleased", "pointermove": "mouseMoved"}
    if kind not in names:
        return
    pressed = kind == "pointerdown"
    with CDP_LOCK:
        if pressed:
            page.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0, "clickCount": 0},
            )
        page.send(
            "Input.dispatchMouseEvent",
            {
                "type": names[kind],
                "x": x,
                "y": y,
                "button": "left",
                "buttons": 1 if pressed else 0,
                "clickCount": 0 if kind == "pointermove" else 1,
            },
        )


def scroll_by(page: Cdp, x: float, y: float, delta_x: float, delta_y: float) -> None:
    expression = (
        "(() => {"
        f"const dx={delta_x:.1f}, dy={delta_y:.1f}, x={x:.1f}, y={y:.1f};"
        "let el=document.elementFromPoint(x, y);"
        "while (el) {"
        "const s=getComputedStyle(el);"
        "const yOk=(s.overflowY==='auto'||s.overflowY==='scroll'||s.overflowY==='overlay')&&el.scrollHeight>el.clientHeight+2;"
        "const xOk=(s.overflowX==='auto'||s.overflowX==='scroll'||s.overflowX==='overlay')&&el.scrollWidth>el.clientWidth+2;"
        "if (yOk || xOk) { if (yOk) el.scrollTop += dy; if (xOk) el.scrollLeft += dx; return; }"
        "el=el.parentElement;"
        "}"
        "window.scrollBy(dx, dy);"
        "})()"
    )
    with CDP_LOCK:
        page.send("Runtime.evaluate", {"expression": expression})


def wheel(page: Cdp, x: float, y: float, delta_y: float, delta_x: float = 0) -> None:
    with CDP_LOCK:
        page.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseWheel", "x": x, "y": y, "deltaX": delta_x, "deltaY": delta_y},
        )


def press(page: Cdp, key: str) -> None:
    with CDP_LOCK:
        page.send("Input.dispatchKeyEvent", {"type": "keyDown", "text": key, "key": key})
        page.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": key})


def screenshot(page: Cdp) -> bytes:
    with CDP_LOCK:
        data = page.send(
            "Page.captureScreenshot",
            {"format": "jpeg", "quality": 55, "optimizeForSpeed": True, "fromSurface": True},
        )
        if data.get("error"):
            data = page.send("Page.captureScreenshot", {"format": "jpeg", "quality": 55})
    payload = (data.get("result") or {}).get("data")
    if not payload:
        raise RuntimeError(data.get("error") or "screenshot failed")
    return base64.b64decode(payload)


def current_url(page: Cdp) -> str:
    with CDP_LOCK:
        data = page.send("Runtime.evaluate", {"expression": "location.href", "returnByValue": True})
    return str((data.get("result") or {}).get("result", {}).get("value") or "")


def page_text(page: Cdp, expression: str) -> str:
    with CDP_LOCK:
        data = page.send("Runtime.evaluate", {"expression": expression, "returnByValue": True})
    return str((data.get("result") or {}).get("result", {}).get("value") or "")
