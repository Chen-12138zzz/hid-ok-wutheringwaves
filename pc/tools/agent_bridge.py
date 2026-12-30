"""Local observation/HID bridge used for one supervised farming session.

The bridge keeps the ESP32 heartbeat alive between agent decisions. All keyboard and
mouse output goes through HumanizedController with the game foreground guard enabled.
It exposes only atomic input and its own screenshots on loopback.
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import time
from typing import Any

import cv2

from pc.capture import create_capturer
from pc.capture.window_utils import enable_dpi_awareness, get_cursor_pos
from pc.hid import HidTransport, HumanizedConfig, HumanizedController, MouseButton
from pc.safety import ForegroundGuard

ROOT = Path(__file__).resolve().parents[2]
SHOTS = ROOT / "captures" / "agent"


class Live:
    def __init__(self) -> None:
        enable_dpi_awareness()
        cfg = HumanizedConfig.from_yaml(ROOT / "pc" / "config" / "hardware.yaml")
        guard = ForegroundGuard(allowed_processes=("Client-Win64-Shipping.exe",))
        self.transport = HidTransport(
            port=cfg.serial.port,
            baudrate=cfg.serial.baudrate,
            heartbeat_interval_ms=cfg.serial.heartbeat_interval_ms,
            guard_fn=guard,
        )
        self.ctrl = HumanizedController(transport=self.transport, config=cfg)
        self.lock = threading.Lock()
        self.capturer = None

    def connect(self) -> None:
        pong = self.transport.connect(start_heartbeat=True)
        print(f"CONNECTED port={self.transport.port} proto={pong.proto_ver} "
              f"estop={pong.estop_locked} watchdog={pong.watchdog_tripped}", flush=True)

    def _capturer(self):
        if self.capturer is None:
            self.capturer = create_capturer("auto", target_fps=30)
            self.capturer.start()
        return self.capturer

    def shot(self, name: str, wait_s: float = 2.0) -> dict[str, Any]:
        SHOTS.mkdir(parents=True, exist_ok=True)
        safe = "".join(c for c in name if c.isalnum() or c in "-_")[:80] or "shot"
        deadline = time.monotonic() + wait_s
        last_exc = None
        while time.monotonic() < deadline:
            try:
                img = self._capturer().grab()
            except Exception as exc:  # recreate capture after mode switch
                last_exc = exc
                try:
                    self.capturer.stop()
                except Exception:
                    pass
                self.capturer = None
                img = None
            if img is not None:
                h, w = img.shape[:2]
                path = SHOTS / f"{time.strftime('%H%M%S')}_{safe}.png"
                cv2.imencode(".png", img)[1].tofile(str(path))
                return {"path": str(path), "width": w, "height": h,
                        "mean": [round(float(x), 1) for x in img.mean(axis=(0, 1))]}
            time.sleep(0.15)
        raise RuntimeError(f"capture unavailable after {wait_s}s: {last_exc!r}")

    def _abs_cursor(self, x: int, y: int, tolerance_px: int = 5, max_attempts: int = 10) -> tuple[int, int]:
        pos = get_cursor_pos()
        if pos is None:
            raise RuntimeError("cursor position unavailable")
        cx, cy = pos
        gx = gy = 1.0
        for _ in range(max_attempts):
            ex, ey = x - cx, y - cy
            if abs(ex) <= tolerance_px and abs(ey) <= tolerance_px:
                return cx, cy
            dx = int(round(ex / gx)) or (1 if ex > 0 else -1)
            dy = int(round(ey / gy)) or (1 if ey > 0 else -1)
            ok, _ = self.ctrl.mouse_move_smooth(dx, dy)
            if not ok:
                raise RuntimeError("mouse_move blocked/failed")
            time.sleep(0.06)
            nxt = get_cursor_pos()
            if nxt is None:
                return cx, cy
            nx, ny = nxt
            adx, ady = nx - cx, ny - cy
            if abs(dx) >= 12 and abs(adx) >= 4 and adx * dx > 0:
                gx = max(0.25, min(4.0, adx / dx))
            if abs(dy) >= 12 and abs(ady) >= 4 and ady * dy > 0:
                gy = max(0.25, min(4.0, ady / dy))
            cx, cy = nx, ny
        if abs(x - cx) > tolerance_px * 2 or abs(y - cy) > tolerance_px * 2:
            raise RuntimeError(f"cursor failed to converge: at {cx},{cy}, want {x},{y}")
        return cx, cy

    def act(self, a: dict[str, Any]) -> Any:
        name = a["type"]
        if name == "tap":
            return self.ctrl.key_tap(str(a["key"]), hold_ms=a.get("hold_ms"))
        if name == "hold":
            return self.ctrl.key_hold(str(a["key"]), float(a["duration_ms"]))
        if name == "down":
            return self.transport.key_down(str(a["key"]))
        if name == "up":
            return self.transport.key_up(str(a["key"]))
        if name == "click":
            return self.ctrl.mouse_click(int(a.get("button", MouseButton.LEFT)), hold_ms=a.get("hold_ms"),
                                         allow_micro_jitter=bool(a.get("jitter", False)))
        if name == "wheel":
            return self.ctrl.mouse_wheel_smooth(int(a["steps"]))
        if name == "move":
            return self.ctrl.mouse_move_smooth(int(a["dx"]), int(a.get("dy", 0)),
                                               duration_ms=a.get("duration_ms"))
        if name == "move_abs":
            return self._abs_cursor(int(a["x"]), int(a["y"]))
        if name == "click_abs":
            p = self._abs_cursor(int(a["x"]), int(a["y"]))
            time.sleep(0.07)
            ok, hold = self.ctrl.mouse_click(int(a.get("button", MouseButton.LEFT)), hold_ms=a.get("hold_ms"),
                                             allow_micro_jitter=False)
            return {"pos": p, "ok": ok, "hold": hold}
        if name == "release":
            self.transport.release_all()
            return True
        if name == "sleep":
            time.sleep(min(float(a.get("seconds", 0)), 60.0))
            return True
        raise ValueError(f"unknown action {name}")

    def run(self, actions: list[dict[str, Any]]) -> list[Any]:
        out = []
        try:
            for a in actions:
                out.append(self.act(a))
        finally:
            self.transport.release_all()
        return out

    def close(self) -> None:
        self.ctrl.release_all()
        try:
            if self.capturer is not None:
                self.capturer.stop()
        finally:
            self.transport.close(send_release=True)


def serve(port: int) -> None:
    live = Live()
    live.connect()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print("HTTP", fmt % args, flush=True)

        def _reply(self, payload: dict[str, Any], status: int = 200) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/status":
                self._reply({"connected": live.transport.is_connected, "port": live.transport.port,
                             "cursor": get_cursor_pos(),
                             "pong": str(live.transport.last_pong), "nack": str(live.transport.last_nack)})
                return
            self._reply({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
                with live.lock:
                    if self.path == "/shot":
                        self._reply({"ok": True, **live.shot(req.get("name", "shot"), float(req.get("wait", 2)))})
                    elif self.path == "/run":
                        self._reply({"ok": True, "result": live.run(req["actions"])})
                    elif self.path == "/quit":
                        self._reply({"ok": True})
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                    else:
                        self._reply({"error": "not found"}, 404)
            except Exception as exc:
                self._reply({"ok": False, "error": repr(exc)}, 500)

    server = HTTPServer(("127.0.0.1", port), Handler)
    try:
        print(f"READY http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
    finally:
        live.close()
        print("STOPPED_RELEASED", flush=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8791)
    serve(ap.parse_args().port)
