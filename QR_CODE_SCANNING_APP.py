#!/usr/bin/env python3
"""
QR Code Scanner — Hardcore Edition
Works on Windows, Mac, Linux.
No pyzbar DLL issues — uses opencv-python as primary engine.
"""

import tkinter as tk
from tkinter import filedialog, messagebox
import threading
import re
import urllib.parse
import webbrowser
import subprocess
import sys
import os
from pathlib import Path
from datetime import datetime

# ─── Dependency Auto-Installer ───────────────────────────────────────────────

def install(pkg):
    print(f"[*] Installing {pkg} ...")
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", pkg, "-q"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )

# Pillow
try:
    from PIL import Image, ImageTk, ImageEnhance, ImageFilter
except ImportError:
    install("Pillow")
    from PIL import Image, ImageTk, ImageEnhance, ImageFilter

# OpenCV  — primary QR engine, pure Python wheel, NO DLL needed on Windows
try:
    import cv2
    import numpy as np
    CV2 = True
except ImportError:
    install("opencv-python")          # full wheel includes all native libs
    try:
        import cv2
        import numpy as np
        CV2 = True
    except ImportError:
        CV2 = False

# pyzbar — secondary engine, OPTIONAL (Windows needs libzbar DLL)
PYZBAR = False
try:
    from pyzbar.pyzbar import decode as _pyzbar_decode
    # Quick sanity-check: if the DLL is missing this will raise OSError/FileNotFoundError
    _pyzbar_decode(Image.new("RGB", (1, 1)))
    PYZBAR = True
except Exception:
    # Don't install / fail silently — opencv is sufficient
    pass

if not CV2 and not PYZBAR:
    messagebox.showerror("Missing library",
        "Could not load opencv-python.\n\n"
        "Run:  pip install opencv-python Pillow\nthen restart the app.")
    sys.exit(1)


# ─── QR Decode Engine ────────────────────────────────────────────────────────

def _cv2_decode(img_cv):
    """Try every opencv strategy and return (data_str, 'opencv-*') or None."""
    det = cv2.QRCodeDetector()
    strategies = []

    # 1. original colour
    strategies.append(("opencv-color", img_cv))

    # 2. grayscale
    gray = cv2.cvtColor(img_cv, cv2.COLOR_BGR2GRAY)
    strategies.append(("opencv-gray", gray))

    # 3. Otsu threshold
    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    strategies.append(("opencv-otsu", thresh))

    # 4. adaptive threshold
    adapt = cv2.adaptiveThreshold(gray, 255,
                                   cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, 11, 2)
    strategies.append(("opencv-adaptive", adapt))

    # 5. 2× upscale (helps small/blurry QR)
    up = cv2.resize(img_cv, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    strategies.append(("opencv-2x", up))

    # 6. 2× upscale + threshold
    up_g = cv2.cvtColor(up, cv2.COLOR_BGR2GRAY)
    _, up_t = cv2.threshold(up_g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    strategies.append(("opencv-2x-otsu", up_t))

    # 7. sharpened
    kernel = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]])
    sharp = cv2.filter2D(img_cv, -1, kernel)
    strategies.append(("opencv-sharp", sharp))

    for name, frame in strategies:
        try:
            data, bbox, _ = det.detectAndDecode(frame)
            if data:
                return data, name
        except Exception:
            pass

    # 8. WeChatQRCode detector (available in opencv-contrib; skip if missing)
    try:
        wechat = cv2.wechat_qrcode_WeChatQRCode()
        texts, _ = wechat.detectAndDecode(img_cv)
        if texts and texts[0]:
            return texts[0], "opencv-wechat"
    except Exception:
        pass

    return None, None


def decode_qr(image_path: str) -> dict:
    """
    Multi-engine QR decoder.
    Primary: opencv  |  Fallback: pyzbar (if DLL present)
    Returns a result dict.
    """
    results = []

    # ── OpenCV engine ──
    if CV2:
        try:
            img_cv = cv2.imread(image_path)
            if img_cv is None:
                # cv2.imread fails on some unicode paths — fallback via PIL
                pil = Image.open(image_path).convert("RGB")
                img_cv = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)

            data, engine = _cv2_decode(img_cv)
            if data:
                results.append((engine, data, "QRCODE"))
        except Exception as e:
            pass  # try next engine

    # ── pyzbar engine (fallback) ──
    if PYZBAR and not results:
        try:
            pil = Image.open(image_path).convert("RGB")
            decoded = _pyzbar_decode(pil)
            if decoded:
                raw = decoded[0].data.decode("utf-8", errors="replace")
                results.append(("pyzbar", raw, str(decoded[0].type)))

            # enhanced attempt
            if not results:
                gray = pil.convert("L")
                enh  = ImageEnhance.Contrast(gray).enhance(2.5)
                decoded = _pyzbar_decode(enh)
                if decoded:
                    raw = decoded[0].data.decode("utf-8", errors="replace")
                    results.append(("pyzbar-enhanced", raw, str(decoded[0].type)))
        except Exception:
            pass

    if not results:
        return {
            "success": False,
            "error": (
                "No QR code detected in this image.\n\n"
                "Tips:\n"
                "  • Make sure the full QR is visible\n"
                "  • Use a clear, well-lit, high-contrast image\n"
                "  • Try a higher-resolution scan"
            )
        }

    engine, raw, sym_type = results[0]
    parsed = parse_qr_data(raw)
    parsed.update({
        "raw":          raw,
        "symbol_type":  sym_type,
        "engine":       engine,
        "success":      True,
        "file":         os.path.basename(image_path),
        "scanned_at":   datetime.now().strftime("%Y-%m-%d  %H:%M:%S"),
        "char_count":   len(raw),
        "byte_count":   len(raw.encode("utf-8")),
    })
    return parsed


# ─── Smart QR Data Parser ─────────────────────────────────────────────────────

def parse_qr_data(raw: str) -> dict:
    """Detect QR content type and extract all structured fields."""

    def g(pattern, text=raw):
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        return m.group(1).strip() if m else ""

    # ── Wi-Fi ──────────────────────────────────────────────────────────────────
    if raw.upper().startswith("WIFI:"):
        ssid    = g(r"S:([^;]*)") or g(r"SSID:([^;]*)")
        pwd     = g(r"P:([^;]*)") or g(r"PASSWORD:([^;]*)")
        sec     = g(r"T:([^;]*)") or "Unknown"
        hidden  = "Yes" if re.search(r"H:true", raw, re.I) else "No"
        return {
            "type": "Wi-Fi Credentials", "icon": "📶",
            "fields": [
                ("Network (SSID)",  ssid),
                ("Password",        pwd),
                ("Security type",   sec),
                ("Hidden network",  hidden),
            ]
        }

    # ── vCard / Contact ────────────────────────────────────────────────────────
    if raw.upper().startswith("BEGIN:VCARD"):
        fields = []
        for label, pat in [
            ("Full name",      r"\nFN:(.*)"),
            ("Job title",      r"\nTITLE:(.*)"),
            ("Organization",   r"\nORG:(.*)"),
            ("Website",        r"\nURL:(.*)"),
            ("Birthday",       r"\nBDAY:(.*)"),
            ("Note",           r"\nNOTE:(.*)"),
            ("vCard version",  r"\nVERSION:(.*)"),
        ]:
            v = g(pat)
            if v: fields.append((label, v))
        for t in re.findall(r"TEL[^:]*:(.*)",   raw): fields.append(("Phone", t.strip()))
        for e in re.findall(r"EMAIL[^:]*:(.*)",  raw): fields.append(("Email", e.strip()))
        adr = g(r"\nADR[^:]*:(.*)")
        if adr: fields.append(("Address", re.sub(r";+", ", ", adr).strip(", ")))
        return {"type": "Contact / vCard", "icon": "👤", "fields": fields}

    # ── Calendar Event ─────────────────────────────────────────────────────────
    if raw.upper().startswith("BEGIN:VEVENT"):
        def fmt_dt(s):
            s = s.strip()
            if len(s) >= 15: return f"{s[:4]}-{s[4:6]}-{s[6:8]}  {s[9:11]}:{s[11:13]}"
            if len(s) >= 8:  return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
            return s
        fields = []
        for label, pat in [("Event title","SUMMARY"),("Organizer","ORGANIZER"),
                            ("Location","LOCATION"),("Description","DESCRIPTION"),("URL","URL")]:
            v = g(rf"\n{pat}[^:]*:(.*)")
            if v: fields.append((label, v.replace("mailto:","")))
        st = g(r"\nDTSTART[^:]*:(.*)")
        en = g(r"\nDTEND[^:]*:(.*)")
        if st: fields.insert(1, ("Start", fmt_dt(st)))
        if en: fields.insert(2, ("End",   fmt_dt(en)))
        return {"type": "Calendar Event", "icon": "📅", "fields": fields}

    # ── SMS ────────────────────────────────────────────────────────────────────
    if re.match(r"^smsto?:", raw, re.I):
        body = re.sub(r"^smsto?:", "", raw, flags=re.I).split(":", 1)
        fields = [("Recipient", body[0])]
        if len(body) > 1 and body[1]: fields.append(("Message", body[1]))
        return {"type": "SMS Message", "icon": "💬", "fields": fields}

    # ── Email (mailto:) ────────────────────────────────────────────────────────
    if raw.lower().startswith("mailto:"):
        p = urllib.parse.urlparse(raw)
        params = urllib.parse.parse_qs(p.query)
        fields = [("Address", p.path)]
        for k in ("subject", "body", "cc", "bcc"):
            if k in params: fields.append((k.capitalize(), params[k][0]))
        return {"type": "Email", "icon": "📧", "fields": fields}

    # ── Phone ──────────────────────────────────────────────────────────────────
    if raw.lower().startswith("tel:"):
        return {"type": "Phone Number", "icon": "📞",
                "fields": [("Number", raw[4:].strip())]}

    # ── Geo Location ───────────────────────────────────────────────────────────
    if re.match(r"^geo:", raw, re.I):
        coords = re.sub(r"^geo:", "", raw, flags=re.I)
        pts = coords.split(",")
        fields = []
        if len(pts) >= 1: fields.append(("Latitude",  pts[0]))
        if len(pts) >= 2: fields.append(("Longitude", pts[1].split(";")[0]))
        if len(pts) >= 3: fields.append(("Altitude",  pts[2]))
        fields.append(("Google Maps", f"https://maps.google.com/?q={coords}"))
        return {"type": "GPS Location", "icon": "📍", "fields": fields}

    # ── Cryptocurrency ─────────────────────────────────────────────────────────
    if re.match(r"^(bitcoin|ethereum|litecoin|monero):", raw, re.I):
        coin  = raw.split(":")[0].capitalize()
        rest  = raw.split(":", 1)[1]
        addr  = rest.split("?")[0]
        amt   = re.search(r"amount=([^&]*)", rest)
        label = re.search(r"label=([^&]*)",  rest)
        fields = [("Coin", coin), ("Wallet address", addr)]
        if amt:   fields.append(("Amount", urllib.parse.unquote(amt.group(1))))
        if label: fields.append(("Label",  urllib.parse.unquote(label.group(1))))
        return {"type": "Cryptocurrency", "icon": "₿", "fields": fields}

    # ── URL ────────────────────────────────────────────────────────────────────
    if re.match(r"^https?://", raw, re.I):
        try:
            p = urllib.parse.urlparse(raw)
            fields = [("Full URL",  raw),
                      ("Domain",    p.netloc),
                      ("Protocol",  p.scheme.upper())]
            if p.path and p.path != "/": fields.append(("Path",     p.path))
            if p.query:                  fields.append(("Query",    p.query))
            if p.fragment:               fields.append(("Fragment", p.fragment))
            services = {
                "wa.me": "WhatsApp",    "youtube.com": "YouTube",
                "youtu.be": "YouTube",  "github.com": "GitHub",
                "maps.google": "Google Maps", "spotify.com": "Spotify",
                "instagram.com": "Instagram", "twitter.com": "X / Twitter",
                "x.com": "X / Twitter", "facebook.com": "Facebook",
                "linkedin.com": "LinkedIn", "tiktok.com": "TikTok",
            }
            for key, name in services.items():
                if key in p.netloc:
                    fields.append(("Service", name))
                    break
            # WhatsApp: extract phone + message
            if "wa.me" in p.netloc:
                phone = p.path.strip("/")
                if phone: fields.append(("Phone number", "+" + phone))
                wa_msg = urllib.parse.parse_qs(p.query).get("text", [""])[0]
                if wa_msg: fields.append(("Message text", wa_msg))
        except Exception:
            fields = [("URL", raw)]
        return {"type": "URL / Web Link", "icon": "🌐", "fields": fields}

    # ── Machine / Industrial / Asset data ──────────────────────────────────────
    if re.search(r"\b(MACHINE|EQUIPMENT|DEPARTMENT|SERIAL|ASSET|MODEL NO|ITEM NO)\b",
                 raw, re.I):
        fields = []
        title_m = re.search(r"={3,}\s*(.*?)\s*={3,}", raw)
        title   = title_m.group(1).strip() if title_m else "Device / Machine Info"
        seen = set()
        for line in raw.splitlines():
            m = re.match(r"\s*([A-Z][A-Z0-9 /\-\.]+?)\s*:\s*(.+)", line)
            if m:
                k = m.group(1).strip()
                v = m.group(2).strip()
                if k and v and k not in seen:
                    fields.append((k.title(), v))
                    seen.add(k)
        # extract any embedded URLs
        for url in re.findall(r"https?://\S+", raw):
            label = "WhatsApp link" if "wa.me" in url else "Embedded URL"
            fields.append((label, url))
        return {"type": f"Machine / Asset Data", "icon": "🏭",
                "fields": fields, "_title": title}

    # ── JSON ───────────────────────────────────────────────────────────────────
    stripped = raw.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        import json
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                fields = [(str(k), str(v)) for k, v in obj.items()]
            else:
                fields = [(f"Item {i}", str(v)) for i, v in enumerate(obj)]
            return {"type": "JSON Data", "icon": "🗂️", "fields": fields}
        except Exception:
            pass

    # ── Key=Value or Key:Value structured text ─────────────────────────────────
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    kv = [l for l in lines if re.match(r"[A-Za-z][A-Za-z0-9 _\-]{1,30}[:=].+", l)]
    if len(kv) >= 2:
        fields = []
        for l in kv:
            sep = ":" if ":" in l else "="
            parts = l.split(sep, 1)
            fields.append((parts[0].strip().title(), parts[1].strip()))
        return {"type": "Structured Data", "icon": "📋", "fields": fields}

    # ── Plain email address ────────────────────────────────────────────────────
    if re.match(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$", raw.strip()):
        return {"type": "Email Address", "icon": "📧",
                "fields": [("Address", raw.strip())]}

    # ── Plain phone number ────────────────────────────────────────────────────
    if re.match(r"^\+?[\d\s\-\(\)]{7,20}$", raw.strip()):
        return {"type": "Phone Number", "icon": "📞",
                "fields": [("Number", raw.strip())]}

    # ── Fallback: plain text ───────────────────────────────────────────────────
    return {
        "type": "Plain Text", "icon": "📝",
        "fields": [
            ("Content",    raw),
            ("Characters", str(len(raw))),
            ("Lines",      str(len(raw.splitlines()))),
            ("Encoding",   "UTF-8"),
        ]
    }


# ─── GUI Application ──────────────────────────────────────────────────────────

class QRScannerApp(tk.Tk):
    # Colour palette
    BG      = "#0f0f0f"
    PANEL   = "#1a1a1a"
    BORDER  = "#2a2a2a"
    ACCENT  = "#00ff88"
    ACCENT2 = "#0ea5e9"
    TEXT    = "#e8e8e8"
    MUTED   = "#777777"
    SUCCESS = "#22c55e"
    ERROR   = "#ef4444"
    MONO    = ("Courier New", 9)

    def __init__(self):
        super().__init__()
        self.title("QR Scanner — Hardcore Edition")
        self.configure(bg=self.BG)
        self.geometry("960x720")
        self.minsize(780, 560)
        self.current_image_path = None
        self.current_result     = None
        self._build_ui()

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        # ── Header ──
        hdr = tk.Frame(self, bg=self.BG)
        hdr.pack(fill="x", padx=18, pady=(14, 0))

        tk.Label(hdr, text="▣  QR SCANNER",
                 font=("Courier New", 15, "bold"),
                 fg=self.ACCENT, bg=self.BG).pack(side="left")
        tk.Label(hdr, text="hardcore edition",
                 font=("Courier New", 8),
                 fg=self.MUTED, bg=self.BG).pack(side="left", padx=(8, 0), pady=(5, 0))

        self.lbl_engine = tk.Label(hdr, text="", font=self.MONO,
                                   fg="#444", bg=self.BG)
        self.lbl_engine.pack(side="right")

        tk.Frame(self, bg=self.BORDER, height=1).pack(fill="x", pady=(10, 0))

        # ── Paned layout ──
        pane = tk.PanedWindow(self, orient="horizontal", bg=self.BG,
                              sashwidth=5, sashpad=0, borderwidth=0,
                              sashrelief="flat")
        pane.pack(fill="both", expand=True)

        left  = tk.Frame(pane, bg=self.BG, width=310)
        right = tk.Frame(pane, bg=self.BG)
        pane.add(left,  minsize=260)
        pane.add(right, minsize=400)

        self._build_left(left)
        self._build_right(right)

    # ── Left panel ───────────────────────────────────────────────────────────

    def _build_left(self, p):
        p.pack_propagate(False)

        tk.Label(p, text="INPUT IMAGE", font=("Courier New", 8, "bold"),
                 fg=self.MUTED, bg=self.BG).pack(anchor="w", padx=16, pady=(12, 6))

        # Drop / upload zone
        self.drop_frame = tk.Frame(p, bg=self.PANEL,
                                   highlightthickness=1,
                                   highlightbackground=self.BORDER,
                                   cursor="hand2")
        self.drop_frame.pack(fill="x", padx=16)

        self.drop_lbl = tk.Label(self.drop_frame,
                                 text="▣\n\nCLICK TO UPLOAD\nQR CODE IMAGE",
                                 font=("Courier New", 11, "bold"),
                                 fg="#333", bg=self.PANEL,
                                 justify="center", pady=40)
        self.drop_lbl.pack(fill="both")
        tk.Label(self.drop_frame, text="PNG · JPG · WEBP · BMP · GIF",
                 font=("Courier New", 8), fg="#333", bg=self.PANEL).pack(pady=(0, 14))

        for w in (self.drop_frame, self.drop_lbl):
            w.bind("<Button-1>", lambda e: self._browse())
            w.bind("<Enter>",    lambda e: self.drop_frame.configure(highlightbackground=self.ACCENT))
            w.bind("<Leave>",    lambda e: self.drop_frame.configure(highlightbackground=self.BORDER))

        # Preview canvas (hidden until image loaded)
        self.canvas = tk.Canvas(p, bg="#111", bd=0,
                                highlightthickness=1,
                                highlightbackground=self.BORDER,
                                height=200)

        # Buttons
        bf = tk.Frame(p, bg=self.BG)
        bf.pack(fill="x", padx=16, pady=(10, 0))

        self.btn_scan = tk.Button(bf, text="▣  SCAN / DECODE",
                                  font=("Courier New", 9, "bold"),
                                  bg=self.ACCENT, fg="#000",
                                  activebackground="#00cc66",
                                  relief="flat", cursor="hand2",
                                  pady=9, command=self._scan)
        self.btn_scan.pack(fill="x", pady=(0, 5))

        tk.Button(bf, text="✕  CLEAR / NEW",
                  font=("Courier New", 9, "bold"),
                  bg=self.BORDER, fg=self.MUTED,
                  activebackground="#333",
                  relief="flat", cursor="hand2",
                  pady=7, command=self._clear).pack(fill="x", pady=(0, 5))

        tk.Button(bf, text="EXIT",
                  font=("Courier New", 9, "bold"),
                  bg="#1a0000", fg=self.ERROR,
                  activebackground=self.ERROR, activeforeground="#000",
                  relief="flat", cursor="hand2",
                  pady=7, command=self.destroy).pack(fill="x")

        # Status label
        self.status_var = tk.StringVar(value="Upload a QR code image to begin")
        tk.Label(p, textvariable=self.status_var,
                 font=("Courier New", 8), fg=self.MUTED, bg=self.BG,
                 wraplength=270, justify="left").pack(anchor="w", padx=16, pady=(10, 0))

        # Library status
        libs = []
        if CV2:    libs.append(f"opencv {cv2.__version__}")
        if PYZBAR: libs.append("pyzbar")
        lib_txt = "  engines: " + " · ".join(libs) if libs else "  ⚠ no decode engine"
        tk.Label(p, text=lib_txt,
                 font=("Courier New", 7), fg="#333", bg=self.BG).pack(anchor="w", padx=16, pady=(4, 0))

    # ── Right panel ──────────────────────────────────────────────────────────

    def _build_right(self, p):
        # Header row
        hdr = tk.Frame(p, bg=self.BG)
        hdr.pack(fill="x", padx=16, pady=(12, 4))

        tk.Label(hdr, text="EXTRACTED DATA",
                 font=("Courier New", 8, "bold"),
                 fg=self.MUTED, bg=self.BG).pack(side="left")

        self.lbl_type = tk.Label(hdr, text="",
                                 font=("Courier New", 9, "bold"),
                                 fg=self.ACCENT, bg=self.BG)
        self.lbl_type.pack(side="left", padx=(8, 0))

        tk.Button(hdr, text="⬛ COPY ALL",
                  font=("Courier New", 8), bg=self.BORDER, fg=self.MUTED,
                  relief="flat", cursor="hand2", pady=4, padx=8,
                  activebackground=self.ACCENT, activeforeground="#000",
                  command=self._copy_all).pack(side="right")

        tk.Button(hdr, text="⬛ SAVE TXT",
                  font=("Courier New", 8), bg=self.BORDER, fg=self.MUTED,
                  relief="flat", cursor="hand2", pady=4, padx=8,
                  activebackground=self.ACCENT, activeforeground="#000",
                  command=self._save_result).pack(side="right", padx=(0, 4))

        # Scrollable result area
        outer = tk.Frame(p, bg=self.BORDER, bd=0)
        outer.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        self.rcanvas = tk.Canvas(outer, bg=self.PANEL, bd=0,
                                 highlightthickness=0)
        vsb = tk.Scrollbar(outer, orient="vertical",
                           command=self.rcanvas.yview,
                           bg=self.PANEL, troughcolor=self.PANEL)
        self.rcanvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.rcanvas.pack(side="left", fill="both", expand=True)

        self.rframe = tk.Frame(self.rcanvas, bg=self.PANEL)
        self._cwin  = self.rcanvas.create_window((0, 0), window=self.rframe, anchor="nw")

        self.rframe.bind("<Configure>",  lambda e: self.rcanvas.configure(
            scrollregion=self.rcanvas.bbox("all")))
        self.rcanvas.bind("<Configure>", lambda e: self.rcanvas.itemconfig(
            self._cwin, width=e.width))
        self.rcanvas.bind("<MouseWheel>", lambda e: self.rcanvas.yview_scroll(
            int(-1 * (e.delta / 120)), "units"))
        self.rcanvas.bind("<Button-4>",  lambda e: self.rcanvas.yview_scroll(-1, "units"))
        self.rcanvas.bind("<Button-5>",  lambda e: self.rcanvas.yview_scroll(1,  "units"))

        # Placeholder
        self.placeholder = tk.Label(
            self.rframe,
            text="[ NO DATA YET ]\n\nUpload a QR code image\nand press  SCAN / DECODE",
            font=("Courier New", 11), fg="#2a2a2a",
            bg=self.PANEL, justify="center")
        self.placeholder.pack(expand=True, pady=100)

    # ── File operations ───────────────────────────────────────────────────────

    def _browse(self):
        path = filedialog.askopenfilename(
            title="Select QR Code Image",
            filetypes=[
                ("Image files", "*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tiff *.tif"),
                ("All files",   "*.*"),
            ]
        )
        if path:
            self._load_image(path)

    def _load_image(self, path: str):
        self.current_image_path = path
        self._clear_results()
        self.status_var.set(f"Loaded:  {os.path.basename(path)}")

        try:
            img = Image.open(path)
            img.thumbnail((280, 210), Image.LANCZOS)
            self._tk_img = ImageTk.PhotoImage(img)

            self.drop_frame.pack_forget()
            self.canvas.pack(fill="x", padx=16, pady=(0, 4))
            self.canvas.configure(height=img.height + 10)
            self.canvas.delete("all")
            cw = self.canvas.winfo_reqwidth() or 280
            self.canvas.create_image(cw // 2, (img.height // 2) + 5,
                                     image=self._tk_img, anchor="center")
        except Exception as ex:
            self.status_var.set(f"Preview error: {ex}")

        # Auto-scan immediately on load
        self._scan()

    def _clear(self):
        self.current_image_path = None
        self.current_result     = None
        self._clear_results()
        self.canvas.pack_forget()
        self.drop_frame.pack(fill="x", padx=16)
        self.status_var.set("Upload a QR code image to begin")
        self.lbl_type.config(text="")
        self.lbl_engine.config(text="")

    # ── Scanning ─────────────────────────────────────────────────────────────

    def _scan(self):
        if not self.current_image_path:
            self._browse()
            return
        self.status_var.set("⬛  Scanning …")
        self.btn_scan.configure(state="disabled", text="SCANNING …")
        self._clear_results()
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        try:
            result = decode_qr(self.current_image_path)
        except Exception as ex:
            result = {"success": False, "error": str(ex)}
        self.after(0, lambda: self._display_result(result))

    # ── Display results ───────────────────────────────────────────────────────

    def _display_result(self, result: dict):
        self.btn_scan.configure(state="normal", text="▣  SCAN / DECODE")
        self._clear_results()

        if not result.get("success"):
            self._show_error(result.get("error", "Unknown error"))
            self.status_var.set("✕  No QR code found")
            return

        self.current_result = result
        qtype = result.get("type", "Unknown")
        icon  = result.get("icon", "")
        self.status_var.set(f"✓  Decoded — {qtype}")
        self.lbl_type.config(text=f"[ {icon} {qtype.upper()} ]")
        self.lbl_engine.config(text=f"engine: {result.get('engine','')}  |  "
                                     f"{result.get('char_count',0)} chars  "
                                     f"{result.get('byte_count',0)} bytes")

        # ── Meta strip ──
        meta = tk.Frame(self.rframe, bg="#111")
        meta.pack(fill="x", pady=(0, 2))
        for k, v in [
            ("TYPE",    qtype),
            ("FORMAT",  result.get("symbol_type", "QRCODE")),
            ("FILE",    result.get("file", "")),
            ("SCANNED", result.get("scanned_at", "")),
        ]:
            row = tk.Frame(meta, bg="#111")
            row.pack(fill="x", padx=14, pady=1)
            tk.Label(row, text=f"{k:<10}", font=("Courier New", 8, "bold"),
                     fg="#444", bg="#111", width=10, anchor="w").pack(side="left")
            tk.Label(row, text=v, font=("Courier New", 8),
                     fg="#888", bg="#111", anchor="w").pack(side="left")

        self._divider()

        # ── Fields ──
        fields = result.get("fields", [])
        if fields:
            tk.Label(self.rframe,
                     text=f"EXTRACTED FIELDS  ({len(fields)} found)",
                     font=("Courier New", 8, "bold"),
                     fg=self.MUTED, bg=self.PANEL, anchor="w").pack(
                     fill="x", padx=14, pady=(10, 6))

            for key, value in fields:
                self._add_field(key, value)

        self._divider()

        # ── Raw data ──
        raw = result.get("raw", "")
        rh  = tk.Frame(self.rframe, bg=self.PANEL)
        rh.pack(fill="x", padx=14, pady=(8, 4))
        tk.Label(rh, text="RAW QR DATA",
                 font=("Courier New", 8, "bold"),
                 fg=self.MUTED, bg=self.PANEL).pack(side="left")
        tk.Label(rh, text=f"{len(raw)} chars · {len(raw.encode())} bytes",
                 font=("Courier New", 8), fg="#3a3a3a", bg=self.PANEL).pack(side="right")

        raw_box = tk.Text(self.rframe,
                          font=("Courier New", 9),
                          fg=self.ACCENT, bg="#0a0a0a",
                          relief="flat", bd=0, padx=10, pady=8,
                          wrap="word",
                          height=min(14, max(3, raw.count("\n") + 3)),
                          highlightthickness=1,
                          highlightbackground=self.BORDER,
                          selectbackground=self.ACCENT,
                          selectforeground="#000")
        raw_box.insert("1.0", raw)
        raw_box.configure(state="disabled")
        raw_box.pack(fill="x", padx=14, pady=(0, 4))

        self._divider()

        # ── Action buttons ──
        self._add_actions(result)

        self.rcanvas.yview_moveto(0)
        self.placeholder.pack_forget()

    def _add_field(self, key: str, value: str):
        row = tk.Frame(self.rframe, bg=self.PANEL)
        row.pack(fill="x", padx=14, pady=2)

        tk.Label(row, text=key,
                 font=("Courier New", 8, "bold"),
                 fg=self.MUTED, bg=self.PANEL,
                 width=20, anchor="w").pack(side="left")

        tk.Label(row, text="│",
                 font=("Courier New", 9),
                 fg=self.BORDER, bg=self.PANEL).pack(side="left", padx=(0, 8))

        is_url = re.match(r"^https?://", value)
        fg     = self.ACCENT2 if is_url else self.TEXT
        lbl    = tk.Label(row, text=value,
                          font=("Courier New", 9),
                          fg=fg, bg=self.PANEL,
                          anchor="w", wraplength=400,
                          justify="left",
                          cursor="hand2" if is_url else "")
        lbl.pack(side="left", fill="x", expand=True)
        if is_url:
            lbl.bind("<Button-1>", lambda e, u=value: webbrowser.open(u))

        # per-field copy button
        tk.Button(row, text="⬛",
                  font=("Courier New", 7),
                  bg=self.PANEL, fg="#333",
                  activebackground=self.ACCENT, activeforeground="#000",
                  relief="flat", bd=0, cursor="hand2",
                  pady=0, padx=4,
                  command=lambda v=value: self._copy(v)).pack(side="right")

    def _add_actions(self, result: dict):
        raw  = result.get("raw", "")
        urls = re.findall(r"https?://\S+", raw)
        wa   = next((u for u in urls if "wa.me" in u), None)

        outer = tk.Frame(self.rframe, bg=self.PANEL)
        outer.pack(fill="x", padx=14, pady=(8, 16))
        tk.Label(outer, text="ACTIONS",
                 font=("Courier New", 8, "bold"),
                 fg=self.MUTED, bg=self.PANEL).pack(anchor="w", pady=(0, 6))

        row = tk.Frame(outer, bg=self.PANEL)
        row.pack(fill="x")

        def abtn(text, cmd, color=None):
            tk.Button(row, text=text, command=cmd,
                      font=("Courier New", 8, "bold"),
                      bg=color or self.BORDER,
                      fg=self.TEXT if color else self.MUTED,
                      activebackground=self.ACCENT, activeforeground="#000",
                      relief="flat", bd=0, cursor="hand2",
                      pady=7, padx=10).pack(side="left", padx=(0, 5))

        abtn("⬛ COPY RAW",  lambda: self._copy(raw))
        if urls:
            abtn("⬛ OPEN URL",  lambda u=urls[0]: webbrowser.open(u))
        if wa:
            abtn("⬛ WHATSAPP", lambda u=wa: webbrowser.open(u), color=self.SUCCESS)
        abtn("⬛ SAVE TXT",  self._save_result)

    def _show_error(self, message: str):
        self.placeholder.pack_forget()
        tk.Label(self.rframe, text="✕  DECODE FAILED",
                 font=("Courier New", 12, "bold"),
                 fg=self.ERROR, bg=self.PANEL).pack(pady=(30, 10))
        tk.Label(self.rframe, text=message,
                 font=("Courier New", 9),
                 fg="#888", bg=self.PANEL,
                 wraplength=400, justify="left").pack(padx=20)
        self._divider()
        tk.Button(self.rframe, text="⬛ TRY ANOTHER FILE",
                  font=("Courier New", 9, "bold"),
                  bg=self.BORDER, fg=self.MUTED,
                  activebackground=self.ACCENT, activeforeground="#000",
                  relief="flat", cursor="hand2",
                  pady=7, command=self._browse).pack(pady=10)

    def _divider(self):
        tk.Frame(self.rframe, bg=self.BORDER, height=1).pack(fill="x", pady=3)

    def _clear_results(self):
        for w in self.rframe.winfo_children():
            if w is not self.placeholder:
                w.destroy()
        self.placeholder.pack(expand=True, pady=100)

    # ── Utilities ─────────────────────────────────────────────────────────────

    def _copy(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status_var.set(f"Copied!  {text[:50]}{'…' if len(text)>50 else ''}")

    def _copy_all(self):
        if not self.current_result:
            return
        r = self.current_result
        lines = [
            "=" * 52,
            "  QR SCANNER — RESULT",
            "=" * 52,
            f"{'Type':<16}: {r.get('type','')}",
            f"{'Format':<16}: {r.get('symbol_type','')}",
            f"{'Engine':<16}: {r.get('engine','')}",
            f"{'File':<16}: {r.get('file','')}",
            f"{'Scanned at':<16}: {r.get('scanned_at','')}",
            f"{'Size':<16}: {r.get('char_count',0)} chars  /  {r.get('byte_count',0)} bytes",
            "",
            "EXTRACTED FIELDS:",
            "-" * 52,
        ]
        for k, v in r.get("fields", []):
            lines.append(f"  {k:<22}: {v}")
        lines += ["", "RAW DATA:", "-" * 52, r.get("raw", ""), "=" * 52]
        self._copy("\n".join(lines))

    def _save_result(self):
        if not self.current_result:
            messagebox.showinfo("Nothing to save", "Scan a QR code first.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")],
            initialfile=f"qr_result_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        )
        if not path:
            return
        r = self.current_result
        lines = [
            "=" * 52,
            "  QR SCANNER — RESULT",
            "=" * 52,
            f"{'Type':<16}: {r.get('type','')}",
            f"{'Format':<16}: {r.get('symbol_type','')}",
            f"{'Engine':<16}: {r.get('engine','')}",
            f"{'File':<16}: {r.get('file','')}",
            f"{'Scanned at':<16}: {r.get('scanned_at','')}",
            "",
            "EXTRACTED FIELDS:",
            "-" * 52,
        ]
        for k, v in r.get("fields", []):
            lines.append(f"  {k:<22}: {v}")
        lines += ["", "RAW DATA:", "-" * 52, r.get("raw", ""), "=" * 52]
        Path(path).write_text("\n".join(lines), encoding="utf-8")
        self.status_var.set(f"Saved:  {os.path.basename(path)}")
        messagebox.showinfo("Saved", f"Result saved to:\n{path}")


# ─── Entry point ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = QRScannerApp()
    app.mainloop()