"""Read-only terminal, loopback dashboard and native quota widget."""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .runtime import StopRun
from .usage import Monitor

ASSETS = Path(__file__).resolve().parent / "web"
MIME = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}


def window_name(minutes, lang="en"):
    if minutes % 1440 == 0:
        return str(minutes // 1440) + ("일" if lang == "ko" else "d")
    if minutes % 60 == 0:
        return str(minutes // 60) + ("시간" if lang == "ko" else "h")
    return str(minutes) + ("분" if lang == "ko" else "m")


def terminal(snapshot, lang):
    ko = lang == "ko"
    print(
        ("DEMO · " if snapshot["demo"] else "")
        + "Foundry Quota  "
        + str(snapshot["connected"])
        + "/"
        + str(snapshot["total"])
        + (" 연결" if ko else " connected")
    )
    for p in snapshot["profiles"]:
        if p["status"] != "ok":
            print(f"{p['label']} · {p['status']} {p.get('same_as', '')}")
            continue
        for group in p["groups"]:
            print(f"{p['label']} · {group['family']}")
            for w in group["windows"]:
                left = "—" if w["left"] is None else f"{w['left']:g}%"
                reset = (
                    dt.datetime.fromtimestamp(w["reset"]).astimezone().strftime("%b %d %H:%M %Z")
                    if w["reset"]
                    else "—"
                )
                msg = (
                    f"  {window_name(w['minutes'], lang):>4}  {left:>7} "
                    + ("남음  초기화 " if ko else "left  resets ")
                    + reset
                )
                if "per_day" in w:
                    msg += f"  ·  {w['per_day']:g}" + (" %p/일" if ko else " pp/day")
                print(msg)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "Foundry"
    sys_version = ""

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def _reply(self, code, body=b"", mime="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    def do_GET(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if (
            self.headers.get_all("Host") != [host]
            or self.headers.get("Origin", "http://" + host) != "http://" + host
            or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")
        ):
            self._reply(403)
            return
        path = urlsplit(self.path)
        if path.scheme or path.netloc:
            self._reply(400)
        elif path.path == "/api/usage":
            self._reply(200, json.dumps(self.server.monitor.latest).encode(), "application/json")
        elif path.path in {"/", "/widget", "/style.css", "/view.js"}:
            f = ASSETS / ("index.html" if path.path in {"/", "/widget"} else path.path[1:])
            self._reply(200, f.read_bytes(), MIME[f.suffix])
        elif path.path == "/favicon.ico":
            self._reply(204)
        else:
            self._reply(404)

    do_HEAD = do_GET

    def do_POST(self):
        self._reply(405)

    do_PUT = do_DELETE = do_OPTIONS = do_PATCH = do_POST


class Dashboard(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, monitor, port=0):
        if type(port) is not int or not 0 <= port <= 65535:
            raise StopRun("Port must be between 0 and 65535")
        if monitor.latest is None:
            raise StopRun("No sample loaded")
        self.monitor = monitor
        super().__init__(("127.0.0.1", port), Handler)


def serve(monitor, port, lang):
    done = threading.Event()
    with Dashboard(monitor, port) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"{url}/?lang={lang}\n{url}/widget?lang={lang}\nCtrl+C to stop", flush=True)
        poller = threading.Thread(target=monitor.run, args=(done,), daemon=True)
        poller.start()
        try:
            server.serve_forever()
        finally:
            done.set()


def widget(monitor, lang):
    try:
        import tkinter as tk
    except ImportError as ex:
        raise StopRun("Tk unavailable. Use quota --serve and open /widget") from ex
    try:
        root = tk.Tk()
    except tk.TclError as ex:
        raise StopRun("A graphical desktop is required. Use quota --serve and open /widget") from ex
    root.title("Foundry Quota")
    root.configure(bg="#142126")
    root.attributes("-topmost", True)
    root.resizable(True, True)
    root.minsize(315, 130)
    ko = lang == "ko"
    title = tk.Frame(root, bg="#142126")
    title.pack(fill="x", padx=14, pady=(11, 6))
    tk.Label(
        title,
        text=("DEMO   " if monitor.fake else "") + ("잔여 한도" if ko else "Quota left"),
        font=("TkDefaultFont", 11, "bold"),
        bg="#142126",
        fg="#fcfaf1",
    ).pack(side="left")
    info = tk.Label(title, bg="#142126", fg="#9bb4b2")
    info.pack(side="right")
    view = tk.Canvas(root, bg="#142126", highlightthickness=0, width=360, height=180)
    view.pack(expand=True, fill="both")
    bar = tk.Scrollbar(root, command=view.yview)
    view.configure(yscrollcommand=bar.set)

    def scroll(e):
        view.yview_scroll(1 if e.delta < 0 else -1, "units")

    view.bind("<MouseWheel>", scroll)
    view.bind("<Button-4>", lambda _: view.yview_scroll(-1, "units"))
    view.bind("<Button-5>", lambda _: view.yview_scroll(1, "units"))
    done = threading.Event()
    threading.Thread(target=monitor.run, args=(done,), daemon=True).start()
    last = None

    def update():
        nonlocal last
        data = monitor.latest
        stamp = dt.datetime.fromtimestamp(data["updated"]).strftime("%H:%M:%S")
        stale = time.time() - data["updated"] > monitor.interval + 60
        info.configure(text=f"{data['connected']}/{data['total']}   " + ("STALE" if stale else stamp))
        size = (data["updated"], view.winfo_width(), view.winfo_height(), stale)
        if size != last:
            last = size
            height = paint_widget(view, data, lang, stale)
            view.configure(height=min(540, height), scrollregion=(0, 0, view.winfo_width(), height))
            if height > view.winfo_height():
                bar.place(relx=1, rely=0.15, relheight=0.85, anchor="ne", width=10)
            else:
                bar.place_forget()
        root.after(800, update)

    root.after(50, update)
    root.bind("<Escape>", lambda _: root.destroy())
    try:
        root.mainloop()
    finally:
        done.set()


def paint_widget(view, snapshot, lang, stale=False):
    width = max(310, view.winfo_width()) - 19

    def text(x, y, label, color="#ecf3ed", anchor="w", **opts):
        available = opts.pop("width", None)
        item = view.create_text(x, y, anchor=anchor, text=label, fill=color, **opts)
        if available:
            # Truncate by actual rendered width, including mixed CJK and Latin text.
            for end in range(len(label) - 1, 0, -1):
                box = view.bbox(item)
                if not box or box[2] - box[0] <= available:
                    break
                view.itemconfigure(item, text=label[:end] + "…")

    y = 3
    for p in snapshot["profiles"]:
        color = "#41d8ae" if p["kind"] == "codex" else "#b2a7ff"
        for group in p["groups"] or [None]:
            view.create_line(14, y, width, y, fill="#2c3d41")
            y += 16
            name = p["label"] + ((" · " + group["family"]) if group and len(p["groups"]) > 1 else "")
            text(14, y, name[:30] + ("…" if len(name) > 30 else ""), color, width=width - 105)
            text(
                width,
                y,
                p.get("same_as") or (p["status"] if p["status"] != "ok" else p["kind"].upper()),
                "#adc1c2",
                "e",
                width=85,
            )
            y += 24
            if not group:
                continue
            for w in group["windows"]:
                left = None if stale or (w["reset"] and w["reset"] <= time.time()) else w["left"]
                text(14, y, window_name(w["minutes"], lang), "#becacb")
                view.create_rectangle(68, y - 3, width - 121, y + 3, fill="#33464c", outline="")
                if left is not None:
                    view.create_rectangle(
                        68,
                        y - 3,
                        68 + (width - 189) * left / 100,
                        y + 3,
                        fill=color if left >= 20 else "#ffac78",
                        outline="",
                    )
                text(width - 70, y, "—" if left is None else f"{left:.0f}%", "#f9f9ef", "e")
                label = dt.datetime.fromtimestamp(w["reset"]).strftime("%d %H:%M") if w["reset"] else "—"
                text(width, y, label, "#adc1c2", "e")
                y += 20
            y += 3
    return y + 6


def main(args, config):
    if (not args.serve and args.port) or (args.json and (args.widget or args.serve)):
        raise StopRun("Use --port with --serve, or --json by itself")
    monitor = Monitor(config, fake=args.demo)
    snapshot = monitor.collect()
    if args.serve:
        serve(monitor, args.port, args.lang)
    elif args.widget:
        widget(monitor, args.lang)
    elif args.json:
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    else:
        terminal(snapshot, args.lang)
    return 0 if snapshot["total"] == snapshot["connected"] or args.widget or args.serve else 1
