import db
"""CaptionStudio Pro: captions + auto-cuts + b-roll. Runs on your own computer."""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
import urllib.request

from flask import Flask, abort, jsonify, redirect, render_template, request, send_from_directory
import cloud_storage

START_TIME = time.time()
from werkzeug.utils import secure_filename

import ai_editor
import broll
import cuts as cutlib
import motion_graphics as mg
import styles as stylelib
import hinglish
from fonts_util import FONTS_DIR, font_index, user_families

BASE = Path(__file__).resolve().parent
WORK = BASE / "work"
WORK.mkdir(exist_ok=True)

# Launch background Smart Storage Janitor thread (runs every 30 mins)
# Auto-cleans expired temporary files and enforces disk quota so disk never fills up
cloud_storage.start_janitor_thread(WORK, interval_seconds=1800)
DATA_DIR = BASE / "data"
DATA_DIR.mkdir(exist_ok=True)
PROJECTS_DIR = DATA_DIR / "projects"
PROJECTS_DIR.mkdir(exist_ok=True)
USERS_DIR = DATA_DIR / "users"
USERS_DIR.mkdir(exist_ok=True)

# Restore device credits and accounts from cloud storage if available on cold start
if cloud_storage.storage.is_enabled():
    for _fname in ("device_credits.json", "redeemed_coupons.json", "razorpay_payments.json"):
        try:
            cloud_storage.storage.download_file(_fname, DATA_DIR / _fname)
        except Exception:
            pass

def load_device_credits_data():
    db_res = db.db_load_device_credits_data()
    if db_res is not None:
        return db_res
    dev_file = DATA_DIR / "device_credits.json"
    if not dev_file.exists() and cloud_storage.storage.is_enabled():
        try:
            cloud_storage.storage.download_file("device_credits.json", dev_file)
        except Exception:
            pass
    if dev_file.exists():
        try:
            return json.loads(dev_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}

def save_device_credits_data(dev_data):
    if db.db_save_device_credits_data(dev_data):
        return
    dev_file = DATA_DIR / "device_credits.json"
    try:
        dev_file.write_text(json.dumps(dev_data, indent=2), encoding="utf-8")
        if cloud_storage.storage.is_enabled():
            cloud_storage.storage.upload_file(dev_file, "device_credits.json")
    except Exception:
        pass

def load_redeemed_coupons():
    db_res = db.db_load_redeemed_coupons()
    if db_res is not None:
        return db_res
    data_red = DATA_DIR / "redeemed_coupons.json"
    work_red = WORK / "redeemed_coupons.json"
    if not data_red.exists() and cloud_storage.storage.is_enabled():
        try:
            cloud_storage.storage.download_file("redeemed_coupons.json", data_red)
        except Exception:
            pass
    merged = {}
    for p in (data_red, work_red):
        if p.exists():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    merged.update(loaded)
            except Exception:
                pass
    return merged

def save_redeemed_coupons(redeemed):
    if db.db_save_redeemed_coupons(redeemed):
        return
    data_red = DATA_DIR / "redeemed_coupons.json"
    try:
        data_red.write_text(json.dumps(redeemed, indent=2), encoding="utf-8")
        if cloud_storage.storage.is_enabled():
            cloud_storage.storage.upload_file(data_red, "redeemed_coupons.json")
    except Exception:
        pass

def load_razorpay_payments():
    db_res = db.db_load_razorpay_payments()
    if db_res is not None:
        return db_res
    pay_file = DATA_DIR / "razorpay_payments.json"
    if not pay_file.exists() and cloud_storage.storage.is_enabled():
        try:
            cloud_storage.storage.download_file("razorpay_payments.json", pay_file)
        except Exception:
            pass
    if pay_file.exists():
        try:
            loaded = json.loads(pay_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                return loaded
        except Exception:
            pass
    return []

def save_razorpay_payments(payments_data):
    if db.db_save_razorpay_payments(payments_data):
        return
    pay_file = DATA_DIR / "razorpay_payments.json"
    try:
        pay_file.write_text(json.dumps(payments_data, indent=2), encoding="utf-8")
        if cloud_storage.storage.is_enabled():
            cloud_storage.storage.upload_file(pay_file, "razorpay_payments.json")
    except Exception:
        pass

def has_verified_credit_proof(user_email="", user_id="", device_id="", user_profile=None, dev_data=None):
    email_norm = (user_email or "").strip().lower()
    uid_norm = (user_id or (re.sub(r"\W", "_", email_norm) if email_norm else "")).strip()
    dev_norm = (device_id or "").strip()

    if isinstance(user_profile, dict) and user_profile.get("has_paid"):
        return True
    if isinstance(dev_data, dict):
        for k in filter(None, [email_norm, dev_norm]):
            rec = dev_data.get(k)
            if isinstance(rec, dict) and rec.get("has_paid"):
                return True

    for p in load_razorpay_payments():
        p_email = (p.get("email") or "").strip().lower()
        p_dev = (p.get("device_id") or "").strip()
        if (email_norm and p_email == email_norm) or (dev_norm and p_dev == dev_norm):
            return True

    red_data = load_redeemed_coupons()
    for rk, rv in red_data.items():
        if isinstance(rv, dict):
            r_email = (rv.get("email") or "").strip().lower()
            r_uid = (rv.get("user_id") or "").strip()
            r_dev = (rv.get("device_id") or "").strip()
            if (email_norm and r_email == email_norm) or (uid_norm and r_uid == uid_norm) or (dev_norm and r_dev == dev_norm):
                return True
        if (uid_norm and rk.startswith(f"{uid_norm}:")) or (email_norm and rk.startswith(f"{email_norm}:")) or (dev_norm and rk.startswith(f"{dev_norm}:")):
            return True
    return False

def save_user_profile(user_id, u_data):
    if db.db_save_user_profile(user_id, u_data):
        return
    u_file = USERS_DIR / f"{user_id}.json"
    try:
        u_file.write_text(json.dumps(u_data, indent=2), encoding="utf-8")
        if cloud_storage.storage.is_enabled():
            cloud_storage.storage.upload_file(u_file, f"users/{user_id}.json")
    except Exception:
        pass

def load_user_profile(user_id):
    db_res = db.db_load_user_profile(user_id)
    if db_res is not None:
        return db_res
    u_file = USERS_DIR / f"{user_id}.json"
    if not u_file.exists() and cloud_storage.storage.is_enabled():
        cloud_storage.storage.download_file(f"users/{user_id}.json", u_file)
    if u_file.exists():
        try:
            return json.loads(u_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}
CONFIG = BASE / "config.json"
ALLOWED = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp", ".ts", ".flv", ".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"}
ALLOWED_AUDIO = {".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"}

import sys
NODE_DIR = r"C:\Users\NIKHIL\AppData\Local\Programs\nodejs"
if os.path.exists(NODE_DIR) and NODE_DIR not in os.environ.get("PATH", ""):
    os.environ["PATH"] = NODE_DIR + os.pathsep + os.environ.get("PATH", "")

try:
    import mask as mask_lib
except Exception as _me:
    print("Warning: mask_lib import error:", _me)
    mask_lib = None

REMOTION_DIR = BASE / "remotion_pack"
REMOTION_PY = REMOTION_DIR / "python"
if str(REMOTION_PY) not in sys.path:
    sys.path.append(str(REMOTION_PY))

try:
    import premium_render
    import palette as palette_lib
    import director as director_lib
except Exception as _e:
    print("Warning: Remotion python modules import error:", _e)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1500 * 1024 * 1024

try:
    from preset_maker_routes import bp as preset_maker_bp
    app.register_blueprint(preset_maker_bp)
except Exception as _e:
    print("Warning: preset_maker_routes import error:", _e)


@app.errorhandler(413)
def request_entity_too_large(e):
    return jsonify(error="Video file is too large for server upload limit. Please use a file under 500MB."), 413

JOBS = {}
EXPORT_LOCK = threading.Semaphore(1)


# ------------------------------------------------------------------ helpers
def ffmpeg_path():
    cand = BASE / "ffmpeg.exe"
    if cand.exists():
        return str(cand)
    p = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ffprobe_path():
    p = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")
    if p:
        return p
    f = ffmpeg_path()
    if f:
        cand = Path(f).with_name("ffprobe" + Path(f).suffix)
        if cand.exists():
            return str(cand)
        cand2 = Path(f).with_name("ffprobe.exe")
        if cand2.exists():
            return str(cand2)
    return None


def module_ok(name):
    try:
        __import__(name)
        return True
    except Exception:
        return False


def has_ass_filter():
    f = ffmpeg_path()
    if not f:
        return False
    try:
        r = subprocess.run([f, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=2)
        return " ass " in r.stdout
    except Exception:
        return False


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def pexels_key():
    return os.environ.get("PEXELS_API_KEY") or load_config().get("pexels_key", "")


def coverr_key():
    return os.environ.get("COVERR_API_KEY") or load_config().get("coverr_key", "") or broll.DEFAULT_COVERR_KEY


def probe(path):
    fp = ffprobe_path()
    if fp:
        try:
            out = subprocess.run([fp, "-v", "error", "-show_entries",
                                  "stream=index,codec_type,width,height,r_frame_rate:stream_tags=rotate:"
                                  "stream_side_data=rotation:format=duration", "-of", "json", str(path)],
                                 capture_output=True, text=True, check=True).stdout
            data = json.loads(out)
            v = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
            if not v:
                # Audio-only or non-video container fallback
                dur = float(data.get("format", {}).get("duration") or 10.0)
                return {"width": 1080, "height": 1920, "fps": 30.0, "duration": round(dur, 3), "has_audio": True}
            w, h = int(v["width"]), int(v["height"])
            rot = v.get("tags", {}).get("rotate")
            if rot is None and v.get("side_data_list"):
                rot = v["side_data_list"][0].get("rotation")
            if rot is not None and abs(int(float(rot))) in (90, 270):
                w, h = h, w
            try:
                n, d = v.get("r_frame_rate", "30/1").split("/")
                fps = float(n) / float(d)
            except Exception:
                fps = 30.0
            if not 5 <= fps <= 120:
                fps = 30.0
            return {"width": w, "height": h, "fps": round(min(fps, 60), 3),
                    "duration": float(data.get("format", {}).get("duration") or 0),
                    "has_audio": any(s.get("codec_type") == "audio" for s in data["streams"])}
        except Exception:
            pass

    # Fallback to ffmpeg -i parsing
    f = ffmpeg_path()
    if not f:
        raise RuntimeError("FFmpeg is not installed.")
    res = subprocess.run([f, "-hide_banner", "-i", str(path)], capture_output=True, text=True, errors="replace")
    text = res.stderr or res.stdout
    dur_m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", text)
    duration = 0.0
    if dur_m:
        h_val, m_val, s_val = float(dur_m.group(1)), float(dur_m.group(2)), float(dur_m.group(3))
        duration = h_val * 3600 + m_val * 60 + s_val
    v_m = re.search(r"Stream.*?Video:.*?,\s*(\d{2,5})x(\d{2,5})", text)
    has_audio = bool(re.search(r"Stream.*?Audio:", text))
    if not v_m:
        # Audio-only fallback
        return {"width": 1080, "height": 1920, "fps": 30.0,
                "duration": round(duration or 10.0, 3), "has_audio": has_audio or True}
    w, h = int(v_m.group(1)), int(v_m.group(2))
    fps_m = re.search(r"([\d.]+)\s*fps", text)
    fps = float(fps_m.group(1)) if fps_m else 30.0
    if not (5 <= fps <= 120):
        fps = 30.0
    rot_m = re.search(r"rotate\s*:\s*(-?\d+)", text)
    if rot_m and abs(int(rot_m.group(1))) in (90, 270):
        w, h = h, w
    return {"width": w, "height": h, "fps": round(min(fps, 60), 3),
            "duration": round(duration, 3), "has_audio": has_audio}


def out_dims(w, h, max_short=1080):
    s = min(w, h)
    if s > max_short:
        f = max_short / s
        w, h = int(w * f), int(h * f)
    return max(2, w // 2 * 2), max(2, h // 2 * 2)


def out_dims_aspect(w, h, aspect, max_short=1080):
    """Compute output dimensions with optional aspect ratio override."""
    if aspect and aspect != "original":
        parts = aspect.split(":")
        if len(parts) == 2:
            aw, ah = int(parts[0]), int(parts[1])
            # Scale to fit within max_short on the short side
            if aw > ah:  # landscape
                new_h = min(h, max_short)
                new_w = int(new_h * aw / ah)
            else:  # portrait or square
                new_w = min(w, max_short)
                new_h = int(new_w * ah / aw)
            return max(2, new_w // 2 * 2), max(2, new_h // 2 * 2)
    return out_dims(w, h, max_short)


def safe_name(name):
    name = Path(str(name)).name
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name) or not (WORK / name).exists():
        raise FileNotFoundError("Video not found. Upload it again.")
    return name


def err(msg, code=400):
    return jsonify(error=msg), code


def run_ffmpeg(args, job, duration, base=0.0, span=100.0):
    cmd = [ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", *args]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.Popen(cmd, cwd=str(WORK), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         creationflags=flags)
    errs = []
    t = threading.Thread(target=lambda: errs.append(p.stderr.read()), daemon=True)
    t.start()
    for line in p.stdout:
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                sec = int(line.split("=")[1]) / 1_000_000
                job["progress"] = round(base + span * min(1.0, sec / max(duration, 0.1)), 1)
            except ValueError:
                pass
    p.wait()
    t.join(timeout=2)
    if p.returncode != 0:
        raise RuntimeError("FFmpeg failed: " + (errs[0] if errs else "")[-1200:])


# ------------------------------------------------------------------ pages & assets
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/editor-preview")
def editor_preview():
    return render_template("index.html")


@app.get("/layout_test.html")
def layout_test_page():
    return send_from_directory(BASE, "layout_test.html")


@app.get("/duo_presets.json")
def duo_presets_json():
    return send_from_directory(BASE / "static" / "duo_presets", "duo_presets.json")


@app.get("/fonts/<path:name>")
def font_file(name):
    return send_from_directory(FONTS_DIR, name)


_FONTS_CSS_CACHE = None
_FONTLIST_CACHE = None


@app.get("/fonts.css")
def fonts_css():
    global _FONTS_CSS_CACHE
    if _FONTS_CSS_CACHE is not None:
        return _FONTS_CSS_CACHE, 200, {"Content-Type": "text/css"}
    from PIL import ImageFont
    css = []
    for p in sorted(FONTS_DIR.glob("*")):
        if p.suffix.lower() not in (".ttf", ".otf"):
            continue
        try:
            family, style = ImageFont.truetype(str(p), 20).getname()
        except Exception:
            continue
        names = {family}
        if style and style.lower() not in ("regular", "normal", "book"):
            names = {f"{family} {style}"}
        for n in names:
            css.append(f"@font-face{{font-family:'{n}';src:url('/fonts/{p.name}');font-display:swap}}")
        # Direct family aliases for Poppins, Playfair Display, and Montserrat weights/styles
        low = p.name.lower()
        if "poppins" in low:
            if "extrabolditalic" in low or "800-italic" in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:800;font-style:italic;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "extrabold" in low or "-800." in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:800;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "semibold" in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:600;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "medium" in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:500;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "-700." in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "-900." in low or "black" in low:
                css.append(f"@font-face{{font-family:'Poppins';font-weight:900;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "bodonimoda" in low:
            css.append(f"@font-face{{font-family:'Bodoni Moda';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "cormorantgaramond-700-italic" in low:
            css.append(f"@font-face{{font-family:'Cormorant Garamond';font-weight:700;font-style:italic;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "dmserifdisplay-400-italic" in low:
            css.append(f"@font-face{{font-family:'DM Serif Display';font-weight:400;font-style:italic;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "playfairdisplay" in low:
            if "600-italic" in low:
                css.append(f"@font-face{{font-family:'Playfair Display';font-weight:600;font-style:italic;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "700-italic" in low:
                css.append(f"@font-face{{font-family:'Playfair Display';font-weight:700;font-style:italic;src:url('/fonts/{p.name}');font-display:swap}}")
            elif "-700." in low:
                css.append(f"@font-face{{font-family:'Playfair Display';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "montserrat-900" in low:
            css.append(f"@font-face{{font-family:'Montserrat';font-weight:900;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "cinzel-700" in low:
            css.append(f"@font-face{{font-family:'Cinzel';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "anton" in low:
            css.append(f"@font-face{{font-family:'Anton';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "yellowtail" in low:
            css.append(f"@font-face{{font-family:'Yellowtail';font-weight:400;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "greatvibes" in low:
            css.append(f"@font-face{{font-family:'Great Vibes';font-weight:400;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
        elif "spacemono" in low:
            css.append(f"@font-face{{font-family:'Space Mono';font-weight:700;font-style:normal;src:url('/fonts/{p.name}');font-display:swap}}")
    _FONTS_CSS_CACHE = "\n".join(css)
    return _FONTS_CSS_CACHE, 200, {"Content-Type": "text/css"}


@app.post("/api/upload_font")
def upload_font():
    if "file" not in request.files:
        return err("No font file provided.")
    f = request.files["file"]
    if not f.filename:
        return err("No selected file.")
    ext = Path(f.filename).suffix.lower()
    if ext not in (".ttf", ".otf", ".woff", ".woff2"):
        return err("Supported font formats: .ttf, .otf, .woff, .woff2")
    fname = secure_filename(f.filename)
    dest = FONTS_DIR / fname
    f.save(dest)
    global _FONTS_CSS_CACHE, _FONTLIST_CACHE
    _FONTS_CSS_CACHE = None
    _FONTLIST_CACHE = None
    from PIL import ImageFont
    family = dest.stem
    try:
        family, _ = ImageFont.truetype(str(dest), 20).getname()
    except Exception:
        pass
    sync_fonts()
    return jsonify(success=True, family=family, filename=fname, url=f"/fonts/{fname}")


@app.get("/api/ping")
@app.get("/ping")
@app.get("/healthz")
def ping():
    uptime = int(time.time() - START_TIME)
    return jsonify(
        status="alive",
        uptime_sec=uptime,
        message="CaptionStudio Pro server is awake and ready!",
        timestamp=int(time.time())
    ), 200, {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0"
    }


def _start_keep_alive_daemon():
    def _pinger():
        time.sleep(15)  # initial wait for server to start
        while True:
            try:
                from datetime import datetime, timezone, timedelta
                now_ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
                # Active only between 8:00 AM (08:00) and 11:00 PM (23:00) IST
                if 8 <= now_ist.hour < 23:
                    target_urls = []
                    render_url = os.environ.get("RENDER_EXTERNAL_URL")
                    if render_url:
                        target_urls.append(f"{render_url.rstrip('/')}/api/ping")
                    custom_url = os.environ.get("PING_URL") or os.environ.get("PUBLIC_URL") or os.environ.get("APP_URL")
                    if custom_url:
                        target_urls.append(f"{custom_url.rstrip('/')}/api/ping")

                    port = os.environ.get("PORT", "5000")
                    target_urls.append(f"http://127.0.0.1:{port}/api/ping")

                    for url in target_urls:
                        try:
                            req = urllib.request.Request(
                                url,
                                headers={"User-Agent": "CaptionStudio-KeepAlive/1.0"}
                            )
                            with urllib.request.urlopen(req, timeout=15) as resp:
                                if resp.status == 200:
                                    break
                        except Exception:
                            pass
            except Exception:
                pass

            # Sleep 10 minutes (600s), well before Render's 15m inactivity threshold
            time.sleep(600)

    t = threading.Thread(target=_pinger, name="ScheduledKeepAliveDaemon", daemon=True)
    t.start()


_start_keep_alive_daemon()


LAST_MASK_ERROR = None

@app.get("/api/status")
def status():
    ff = bool(ffmpeg_path())
    ass_ok = ff and has_ass_filter()
    has_whisper = module_ok("faster_whisper")
    has_sr = module_ok("speech_recognition")
    speech_ok = has_whisper or has_sr
    
    mp_info = "not_checked"
    try:
        import mediapipe as mp
        mp_info = f"ok_{mp.__version__}"
    except Exception as e:
        mp_info = f"error_{e}"

    cv_info = "not_checked"
    try:
        import cv2
        cv_info = f"ok_{cv2.__version__}"
    except Exception as e:
        cv_info = f"error_{e}"

    seg_info = "no_mask_lib"
    if mask_lib:
        try:
            fn = mask_lib.get_segmenter()
            seg_info = "ready" if fn else f"failed_{getattr(mask_lib, 'LAST_INIT_ERROR', 'unknown')}"
        except Exception as e:
            seg_info = f"error_{e}"

    return jsonify(
        build="2026-10-26_v6_pipe_fix",
        ffmpeg=ff,
        ass=ass_ok,
        whisper=speech_ok,
        server_whisper=has_whisper,
        server_sr=has_sr,
        pexels=bool(pexels_key()),
        fonts=user_families(),
        mediapipe=mp_info,
        opencv=cv_info,
        segmenter=seg_info,
        last_mask_error=str(LAST_MASK_ERROR)
    )


@app.get("/api/presets")
def presets():
    all_presets = stylelib.load_presets()
    default_style = all_presets[0] if all_presets else stylelib.DEFAULT_STYLE
    return jsonify(presets=all_presets, default=default_style)


REMOTION_PRESET_META = [
    # --- 1. HIGH-CONTRAST BOX & BADGES ---
    {
        "id": "yellow_box", "name": "Yellow Box Pop", "category": "remotion",
        "desc": "The viral short-form signature: bright canary yellow box popping on active words",
        "colors": ["#FFE600", "#111111"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#FFE600"
    },
    {
        "id": "box_pop", "name": "Box Pop Classic", "category": "remotion",
        "desc": "Clean white subtitle with pop-in highlighted yellow box",
        "colors": ["#FFE600", "#111111"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#FFE600"
    },
    {
        "id": "arcade_mix", "name": "Arcade 8-Bit", "category": "remotion",
        "desc": "Chunky arcade 8-bit display with 3D extrusion and neon magenta highlight",
        "colors": ["#FF007F", "#00F0FF"], "bigFont": "Bungee", "smallFont": "Bungee",
        "layout": "line", "anim": "bounce", "glow": "#FF007F"
    },
    {
        "id": "feed_mix", "name": "Feed Mix Frosted", "category": "remotion",
        "desc": "Modern frosted glassmorphic social pill container with neon cyan active word",
        "colors": ["#38BDF8", "#FFFFFF"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#38BDF8"
    },
    {
        "id": "elevate_mix", "name": "Elevate SaaS Indigo", "category": "remotion",
        "desc": "High-end tech SaaS aesthetic: rounded indigo pill tracking smoothly across words",
        "colors": ["#6366F1", "#FFFFFF"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "slide", "glow": "#6366F1"
    },
    {
        "id": "ca_split", "name": "CA Split Contrast", "category": "remotion",
        "desc": "High-contrast dual tone split box inversion",
        "colors": ["#FFE600", "#000000"], "bigFont": "Anton", "smallFont": "Anton",
        "layout": "line", "anim": "pop", "glow": "#FFE600"
    },

    # --- 2. SPATIAL & BEHIND-PERSON DEPTH MASKING ---
    {
        "id": "ca_cutout", "name": "CA Cutout (Depth)", "category": "remotion",
        "desc": "Giant condensed punch rendered strictly behind the speaker torso with sunset gradient",
        "behindPerson": True,
        "colors": ["#FF5500", "#D81E0A"], "bigFont": "Anton", "smallFont": "Poppins",
        "layout": "scatter", "anim": "pop", "glow": "#FF5500"
    },
    {
        "id": "orange_pop", "name": "Orange Pop Behind", "category": "remotion",
        "desc": "Fiery textured 3D pop behind the speaker", "behindPerson": True,
        "colors": ["#FF6A00", "#D81E0A"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "scatter", "anim": "pop", "glow": "#FF6A00"
    },
    {
        "id": "dimension_story", "name": "Dimension Story Duo", "category": "remotion",
        "desc": "Dual-layer hierarchy: giant key word behind speaker plus readable subtitle in foreground",
        "behindPerson": True,
        "colors": ["#FFFFFF", "#E2E8F0"], "bigFont": "Poppins", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#FFFFFF"
    },
    {
        "id": "spatial_red", "name": "Spatial Crimson", "category": "remotion",
        "desc": "Cinematic crimson uppercase text cutting behind speaker's shoulders",
        "behindPerson": True,
        "colors": ["#FF2A2A", "#880000"], "bigFont": "Bebas Neue", "smallFont": "Bebas Neue",
        "layout": "line", "anim": "slide", "glow": "#FF2A2A"
    },
    {
        "id": "spatial_white", "name": "Spatial Pure White", "category": "remotion",
        "desc": "Clean, high-fashion monochrome typography occluded naturally by human subject",
        "behindPerson": True,
        "colors": ["#FFFFFF", "#CCCCCC"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#FFFFFF"
    },
    {
        "id": "spatial_yellow", "name": "Spatial Golden Glow", "category": "remotion",
        "desc": "Warm electric yellow with ambient backlighting behind the subject",
        "behindPerson": True,
        "colors": ["#FFE600", "#FF9900"], "bigFont": "Montserrat", "smallFont": "Poppins",
        "layout": "stack", "anim": "pop", "glow": "#FFE600"
    },

    # --- 3. NEON & AURA GLOW ---
    {
        "id": "ml_aura", "name": "ML Neon Aura", "category": "remotion",
        "desc": "Multi-layer Gaussian radial bloom with electric cyan halo flaring on active syllables",
        "colors": ["#00FFCC", "#38BDF8"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#00FFCC"
    },
    {
        "id": "ml_halo", "name": "ML Radiant Halo", "category": "remotion",
        "desc": "Pulsing violet and coral halo expanding behind spoken words",
        "colors": ["#E056FD", "#FF7675"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#E056FD"
    },
    {
        "id": "afterglow_mix", "name": "Afterglow Sunset", "category": "remotion",
        "desc": "Warm dusk gradient (amber gold to intense hot pink) with persistent afterglow",
        "colors": ["#FFA502", "#FF4757"], "bigFont": "Montserrat", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#FF4757"
    },
    {
        "id": "bloom_mix", "name": "Emerald Bloom", "category": "remotion",
        "desc": "High-intensity overexposure bloom in electric emerald tones",
        "colors": ["#10B981", "#6EE7B7"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#10B981"
    },
    {
        "id": "neon_duo", "name": "Neon Duo Script", "category": "remotion",
        "desc": "Glowing magenta-purple gradient with cursive subtitle",
        "colors": ["#C21E9E", "#6A1FB0"], "bigFont": "Poppins", "smallFont": "Great Vibes",
        "layout": "stack", "anim": "pop", "glow": "#FF6EC7"
    },
    {
        "id": "teal_gloss", "name": "Teal Gloss Gradient", "category": "remotion",
        "desc": "Ultra glossy cyan-teal gradient with italic subtitle",
        "colors": ["#22D3C8", "#0B5E6B"], "bigFont": "Poppins", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#22D3C8"
    },
    {
        "id": "ice_blue", "name": "Ice Blue Neon", "category": "remotion",
        "desc": "Frosty sky-blue neon aura with high contrast typography",
        "colors": ["#7DE3FF", "#38BDF8"], "bigFont": "Montserrat", "smallFont": "Montserrat",
        "layout": "line", "anim": "fade", "glow": "#38BDF8"
    },
    {
        "id": "clean_cyan", "name": "Clean Cyan Flare", "category": "remotion",
        "desc": "Modern aesthetic sans with electric cyan word pops",
        "colors": ["#19E3FF", "#FFFFFF"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "fade", "glow": "#19E3FF"
    },

    # --- 4. EDITORIAL & SWISS MINIMALIST ---
    {
        "id": "ml_swiss", "name": "ML Swiss Minimalist", "category": "remotion",
        "desc": "The gold standard of typography: refined sans-serif, restrained opacity wipe, zero tacky bounce",
        "colors": ["#FFFFFF", "#94A3B8"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#FFFFFF"
    },
    {
        "id": "ghostline", "name": "Ghostline Baseline", "category": "remotion",
        "desc": "Architectural baseline guide with muted ghost text illuminating on speech delivery",
        "colors": ["#FFFFFF", "rgba(255,255,255,0.4)"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#FFFFFF"
    },
    {
        "id": "monument", "name": "Monument Serif Gold", "category": "remotion",
        "desc": "Cinematic wide-tracked serif all-caps with subtle gold leaf shimmer",
        "colors": ["#F6E05E", "#D69E2E"], "bigFont": "Playfair Display", "smallFont": "Playfair Display",
        "layout": "line", "anim": "fade", "glow": "#F6E05E"
    },
    {
        "id": "golden_hour", "name": "Golden Hour Italic", "category": "remotion",
        "desc": "Luxurious editorial Playfair italic serif with warm amber karaoke wipe",
        "colors": ["#FFEAA7", "#D4AC0D"], "bigFont": "Playfair Display", "smallFont": "Playfair Display",
        "layout": "line", "anim": "slide", "glow": "#FFEAA7"
    },
    {
        "id": "gold_luxury", "name": "Gold Luxury Serif", "category": "remotion",
        "desc": "Polished metallic gold italic serif for finance & luxury",
        "colors": ["#F9EBA8", "#D4A62A"], "bigFont": "Playfair Display", "smallFont": "Inter",
        "layout": "stack", "anim": "slide", "glow": "#D4A62A"
    },
    {
        "id": "darkroom_mix", "name": "Darkroom Film Leader", "category": "remotion",
        "desc": "Typewriter film leader with warm crimson halation and cinema bar",
        "colors": ["#FF4D4D", "#990000"], "bigFont": "Space Mono", "smallFont": "Space Mono",
        "layout": "line", "anim": "type", "glow": "#FF4D4D"
    },
    {
        "id": "magenta_estate", "name": "Magenta Luxe Estate", "category": "remotion",
        "desc": "Real estate luxury: deep royal magenta paired with champagne gold",
        "colors": ["#F5D77F", "#9B1B67"], "bigFont": "Playfair Display", "smallFont": "Playfair Display",
        "layout": "line", "anim": "slide", "glow": "#F5D77F"
    },
    {
        "id": "agent_story", "name": "Agent Story Podcast", "category": "remotion",
        "desc": "Documentary storytelling subtitle with warm amber karaoke fill",
        "colors": ["#F59E0B", "#FFFFFF"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#F59E0B"
    },

    # --- 5. DYNAMIC SVG ACCENTS ---
    {
        "id": "focusline", "name": "Focusline SVG Brackets", "category": "remotion",
        "desc": "High-tech animated SVG geometric brackets snapping and hugging active spoken words",
        "colors": ["#A3E635", "#FFFFFF"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "line", "anim": "pop", "glow": "#A3E635"
    },
    {
        "id": "sketch_mix", "name": "Sketch Hand Underline", "category": "remotion",
        "desc": "Organic marker text paired with an animated hand-drawn SVG pencil squiggle",
        "colors": ["#FEEA00", "#FFFFFF"], "bigFont": "Permanent Marker", "smallFont": "Permanent Marker",
        "layout": "line", "anim": "pop", "glow": "#FEEA00"
    },
    {
        "id": "marker_highlight", "name": "Marker Highlighter", "category": "remotion",
        "desc": "Handwritten permanent marker underline with organic pop",
        "colors": ["#FFE600", "#FFFFFF"], "bigFont": "Permanent Marker", "smallFont": "Permanent Marker",
        "layout": "line", "anim": "pop", "glow": "#FFE600"
    },
    {
        "id": "chalk_mix", "name": "Chalkboard Sketch Box", "category": "remotion",
        "desc": "Dusty chalkboard rough textures with an animated rough-edged chalk box",
        "colors": ["#FDE047", "#FFFFFF"], "bigFont": "Permanent Marker", "smallFont": "Permanent Marker",
        "layout": "line", "anim": "bounce", "glow": "#FDE047"
    },
    {
        "id": "sunburst", "name": "Sunburst Ray Explosion", "category": "remotion",
        "desc": "SVG radial sparkle and ray burst bursting outward on major punchline keywords",
        "colors": ["#FF9900", "#FF4500"], "bigFont": "Bebas Neue", "smallFont": "Bebas Neue",
        "layout": "stack", "anim": "bounce", "glow": "#FFD700"
    },
    {
        "id": "blueprint_mix", "name": "Blueprint CAD Crosshairs", "category": "remotion",
        "desc": "Technical engineering monospace with SVG targeting reticles and grid coordinates",
        "colors": ["#38BDF8", "#0F172A"], "bigFont": "Space Mono", "smallFont": "Space Mono",
        "layout": "line", "anim": "type", "glow": "#38BDF8"
    },
    {
        "id": "reach_counter", "name": "Reach Metric Badge", "category": "remotion",
        "desc": "Floating statistic card with rolling odometer counter and SVG trend graph",
        "colors": ["#10B981", "#FFFFFF"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "slide", "glow": "#10B981"
    },
    {
        "id": "terminal_type", "name": "Terminal Typewriter", "category": "remotion",
        "desc": "Matrix hacker monospace typewriter with phosphor green",
        "colors": ["#3CFF7A", "#000000"], "bigFont": "Space Mono", "smallFont": "Space Mono",
        "layout": "line", "anim": "type", "glow": "#3CFF7A"
    },

    # --- 6. KINETIC TYPOGRAPHY ---
    {
        "id": "dyn_stretch", "name": "Dynamic Stretch Elastic", "category": "remotion",
        "desc": "Elastic animation physics: words squash on impact and stretch vertically as spoken",
        "colors": ["#FF5252", "#FFFFFF"], "bigFont": "Anton", "smallFont": "Anton",
        "layout": "line", "anim": "pop", "glow": "#FF5252"
    },
    {
        "id": "stack_mix", "name": "Stack Conveyor Shuffle", "category": "remotion",
        "desc": "Multi-layer card stack pushing previous speech lines upward with kinetic momentum",
        "colors": ["#FFE600", "#FF6B6B"], "bigFont": "Poppins", "smallFont": "Poppins",
        "layout": "stack", "anim": "slide", "glow": "#FFE600"
    },
    {
        "id": "riso_mix", "name": "Risograph Halftone Snap", "category": "remotion",
        "desc": "Analog print misregistration: fluorescent pink and teal layers snapping together",
        "colors": ["#FF2D78", "#00C2CB"], "bigFont": "Bungee", "smallFont": "Bungee",
        "layout": "line", "anim": "bounce", "glow": "#FF2D78"
    },
    {
        "id": "overclock_mix", "name": "Overclock RGB Glitch", "category": "remotion",
        "desc": "Cybernetic RGB chromatic aberration split with high-frequency digital jitter",
        "colors": ["#00FF66", "#000000"], "bigFont": "Anton", "smallFont": "Anton",
        "layout": "line", "anim": "glitch", "glow": "#00FF66"
    },
    {
        "id": "glitch_rgb", "name": "Glitch Chromatic RGB", "category": "remotion",
        "desc": "Futuristic cyberpunk RGB chromatic aberration split",
        "colors": ["#FF2D55", "#00F0FF"], "bigFont": "Anton", "smallFont": "Anton",
        "layout": "line", "anim": "glitch", "glow": "#FF2D55"
    },
    {
        "id": "prism_mix", "name": "Prism Holographic Shimmer", "category": "remotion",
        "desc": "Rotating iridescent light spectrum refraction gliding smoothly across typography",
        "colors": ["#80EEFF", "#FFB6C1"], "bigFont": "Montserrat", "smallFont": "Montserrat",
        "layout": "line", "anim": "fade", "glow": "#80EEFF"
    },
    {
        "id": "hype_yellow", "name": "Hype Yellow Outline", "category": "remotion",
        "desc": "Heavy stroked energetic text with vibrant yellow highlight",
        "colors": ["#FFE600", "#000000"], "bigFont": "Anton", "smallFont": "Anton",
        "layout": "line", "anim": "pop", "glow": "#FFE600"
    },
    {
        "id": "fire_gradient", "name": "Fire Kinetic Gradient", "category": "remotion",
        "desc": "Blazing flame gradient headline with warm ambient glow",
        "colors": ["#FFE259", "#E01E1E"], "bigFont": "Bebas Neue", "smallFont": "Bebas Neue",
        "layout": "stack", "anim": "bounce", "glow": "#FF5A00"
    },
    {
        "id": "retro_sunset", "name": "Retro Sunset Synth", "category": "remotion",
        "desc": "80s synthwave extruded typography with sunset pink and orange",
        "colors": ["#FF4FA3", "#FF9A3C"], "bigFont": "Bungee", "smallFont": "Bungee",
        "layout": "stack", "anim": "bounce", "glow": "#FF4FA3"
    },
    {
        "id": "comic_pow", "name": "Comic Pow Cartoon", "category": "remotion",
        "desc": "Dynamic comic book tilted pop with heavy cartoon outline",
        "colors": ["#FFD400", "#000000"], "bigFont": "Bangers", "smallFont": "Bangers",
        "layout": "stack", "anim": "bounce", "glow": "#FFD400"
    },
    {
        "id": "mono_echo", "name": "Mono Echo 3D", "category": "remotion",
        "desc": "Bold black silhouette 3D echo typography",
        "colors": ["#0A0A0A", "#FFFFFF"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "echo", "anim": "pop", "glow": "#333333"
    },
    {
        "id": "wipe_italic", "name": "Wipe Italic Clean", "category": "remotion",
        "desc": "Dynamic karaoke wipe for bright/clean clips",
        "colors": ["#4DA3FF", "#111111"], "bigFont": "Inter", "smallFont": "Inter",
        "layout": "line", "anim": "fade", "glow": "#4DA3FF"
    },
    # --- 6. CURATED MULTI-COLOR BLENDS WITH BEHIND-PERSON DEPTH ---
    {
        "id": "moonshot_hyper_blend", "name": "Moonshot Sunset Mix 🔥", "category": "multicolor",
        "desc": "Molten fire & gold liquid gradient with behind-the-person depth and screen video blend",
        "behindPerson": True, "blendMode": "screen_25", "glowBloom": True,
        "colors": ["#FFE600", "#FF5E00", "#FF007F"], "bigFont": "Anton", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#FF5E00"
    },
    {
        "id": "cyber_aurora_blend", "name": "Cyber Aurora Mix 🌌", "category": "multicolor",
        "desc": "Electric cyan & neon violet fluid blend with atmospheric screen video glow",
        "behindPerson": True, "blendMode": "screen_25", "glowBloom": True,
        "colors": ["#00F0FF", "#7B2CBF", "#FF007F"], "bigFont": "Poppins", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#00F0FF"
    },
    {
        "id": "toxic_acid_blend", "name": "Toxic Acid Neon ⚡", "category": "multicolor",
        "desc": "Hyper-charged acid lime & bright aqua blend punching behind speaker shoulders",
        "behindPerson": True, "blendMode": "screen_25", "glowBloom": True,
        "colors": ["#39FF14", "#00F5D4", "#0066FF"], "bigFont": "Poppins", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#39FF14"
    },
    {
        "id": "liquid_gold_blend", "name": "24K Liquid Gold & Luxe 👑", "category": "multicolor",
        "desc": "Documentary 24K liquid gold with warm ambient rim light and clean lower dialogue",
        "behindPerson": True, "blendMode": "screen_25", "glowBloom": True,
        "colors": ["#FFF6BD", "#F59E0B", "#B45309"], "bigFont": "Anton", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#F59E0B"
    },
    {
        "id": "lavender_aura_blend", "name": "Lavender Dream Blend 🪻", "category": "multicolor",
        "desc": "Pastel lilac, orchid & deep violet blend with pure optical screen mode and atmospheric glow",
        "behindPerson": True, "blendMode": "screen_25", "glowBloom": True,
        "colors": ["#F3E8FF", "#C084FC", "#9333EA"], "bigFont": "Poppins", "smallFont": "Inter",
        "layout": "stack", "anim": "pop", "glow": "#C084FC"
    },
]

REMOTION_PRESET_IDS = {p["id"] for p in REMOTION_PRESET_META}


def is_remotion_available():
    try:
        remotion_bin = REMOTION_DIR / "node_modules" / ".bin" / ("remotion.cmd" if sys.platform == "win32" else "remotion")
        if remotion_bin.exists():
            return True
        import shutil
        if shutil.which("remotion"):
            return True
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        return bool(npx and (REMOTION_DIR / "package.json").exists() and (REMOTION_DIR / "node_modules").exists())
    except Exception:
        return False


@app.get("/api/remotion/presets")
def get_remotion_presets():
    return jsonify(presets=stylelib.PRESETS)


@app.post("/api/palette/extract")
def extract_palette():
    d = request.get_json(force=True) or {}
    filename = d.get("filename")
    if not filename:
        return err("No video filename provided.")
    try:
        src = WORK / safe_name(filename)
        if not src.exists():
            return err("Video file not found.", 404)
        info = probe(src)
        duration = float(info.get("duration", 10.0))
        palettes = palette_lib.extract(ffmpeg_path(), src, duration)
        return jsonify(palettes=palettes)
    except Exception as e:
        print("Palette extraction error:", e)
        return jsonify(palettes=[
            {"name": "Match video", "c1": "#FF6A00", "c2": "#D81E0A", "text": "#FFFFFF"},
            {"name": "Contrast pop", "c1": "#22D3C8", "c2": "#0B5E6B", "text": "#FFFFFF"},
            {"name": "Clean light", "c1": "#FFE600", "c2": "#4DA3FF", "text": "#FFFFFF"}
        ])


@app.post("/api/director/plan")
def director_plan():
    d = request.get_json(force=True) or {}
    words = d.get("words", [])
    duration = float(d.get("duration", 10.0))
    if not words and d.get("captions"):
        for c in d.get("captions", []):
            try:
                for w in stylelib.caption_words(c):
                    if isinstance(w, dict):
                        words.append({"t": str(w.get("t", "")), "s": round(float(w.get("s", 0)), 3), "e": round(float(w.get("e", 0)), 3)})
                    elif isinstance(w, (list, tuple)) and len(w) >= 3:
                        words.append({"t": str(w[2]), "s": round(float(w[0]), 3), "e": round(float(w[1]), 3)})
            except Exception:
                pass
    try:
        events = director_lib.plan_graphics(words, duration)
        return jsonify(graphics=events)
    except Exception as e:
        print("Director plan fallback error:", e)
        return jsonify(graphics=director_lib.fallback_plan(words, duration))


@app.get("/api/fontlist")
def fontlist():
    global _FONTLIST_CACHE
    if _FONTLIST_CACHE is not None:
        return jsonify(fonts=_FONTLIST_CACHE)
    names = set(user_families())
    idx = font_index()
    for k in idx:
        pass
    names |= {"Arial", "Arial Black", "Impact", "Georgia", "Verdana", "Tahoma", "Trebuchet MS",
              "Segoe Script", "Segoe UI Black", "Bahnschrift", "Courier New"}
    # names that exist as files in the fonts folder (family + style)
    from PIL import ImageFont
    for p in FONTS_DIR.glob("*"):
        if p.suffix.lower() in (".ttf", ".otf"):
            try:
                fam, sty = ImageFont.truetype(str(p), 20).getname()
                names.add(fam if sty.lower() in ("regular", "normal", "book") else f"{fam} {sty}")
            except Exception:
                pass
    _FONTLIST_CACHE = sorted(names)
    return jsonify(fonts=_FONTLIST_CACHE)


# ------------------------------------------------------------------ AI Director & Motion Graphics
@app.post("/api/ai/analyze")
def ai_analyze():
    d = request.get_json(force=True)
    filename = d.get("filename")
    if not filename:
        return err("Choose a video first.")
    try:
        src = WORK / safe_name(filename)
        info = probe(src)
        captions = d.get("captions", [])
        plan = ai_editor.generate_editing_plan(src, captions, info["duration"], info, ffmpeg=ffmpeg_path())
        return jsonify(plan)
    except Exception as e:
        return err(f"AI Analysis error: {e}", 500)


@app.get("/api/graphics/templates")
def graphics_templates():
    return jsonify(templates=mg.TEMPLATES)


@app.post("/api/graphics/preview-card")
def graphics_preview_card():
    d = request.get_json(force=True)
    card_id = f"prev_{uuid.uuid4().hex[:8]}"
    card_path = WORK / f"{card_id}.png"
    w, h = mg.render_graphic_card(d, card_path, target_width=d.get("videoWidth", 720))
    return jsonify(url=f"/preview-card/{card_path.name}", width=w, height=h)


@app.get("/preview-card/<filename>")
def serve_preview_card(filename):
    return send_from_directory(WORK, filename)


@app.get("/work/<path:filename>")
@app.get("/video/<path:filename>")
def serve_video(filename):
    safe = safe_name(filename)
    local_f = WORK / safe
    if local_f.exists():
        return send_from_directory(WORK, safe, conditional=True)
    if cloud_storage.storage.is_enabled():
        cloud_url = cloud_storage.storage.upload_file(local_f, cloud_key=safe)
        if cloud_url:
            return redirect(cloud_url)
    abort(404)


# ------------------------------------------------------------------ Auth & Project Save/Load
@app.post("/api/auth/google")
def auth_google():
    d = request.get_json(force=True)
    email = (d.get("email") or "").strip().lower()
    
    # Strictly require a valid email address (prevents name-only exploit)
    if not email or "@" not in email or "." not in email:
        return jsonify(ok=False, error="A valid Gmail / Email address is required to sign in."), 400

    name = (d.get("name") or "").strip() or email.split("@")[0]
    user_id = re.sub(r"\W", "_", email)
    picture = d.get("picture") or f"https://api.dicebear.com/7.x/bottts/svg?seed={user_id}"

    user_data = {
        "id": user_id,
        "email": email,
        "name": name,
        "picture": picture,
        "created_at": time.time(),
        "last_login": time.time()
    }
    existing = load_user_profile(user_id)
    if existing:
        user_data["created_at"] = existing.get("created_at", user_data["created_at"])

    dev_data = load_device_credits_data()
    device_id = (d.get("device_id") or "").strip()
    client_c = d.get("client_credits")
    client_credits_val = int(client_c) if (isinstance(client_c, (int, float)) and client_c > 0) else 0

    email_rec = dev_data.get(email) if isinstance(dev_data.get(email), dict) else None
    dev_rec = dev_data.get(device_id) if (device_id and isinstance(dev_data.get(device_id), dict)) else None

    # Credits tied directly to Gmail account, merging guest device credits if redeemed before login
    credits_candidates = [
        existing.get("credits") if isinstance(existing, dict) else None,
        email_rec.get("credits") if email_rec else None,
        dev_rec.get("credits") if dev_rec else None,
        client_credits_val if client_credits_val > 0 else None,
    ]
    valid_credits = [int(c) for c in credits_candidates if isinstance(c, (int, float)) and c >= 0]

    merged_used = max(
        existing.get("used", 0) if isinstance(existing, dict) else 0,
        email_rec.get("used", 0) if isinstance(email_rec, dict) else 0,
        dev_rec.get("used", 0) if isinstance(dev_rec, dict) else 0,
    )

    if not valid_credits or max(valid_credits) == 0:
        # Every Gmail account gets exactly 1 free credit on signup if they have not used it yet!
        merged_credits = 1 if (merged_used == 0) else 0
    else:
        merged_credits = max(valid_credits)

    has_legit = bool(
        existing.get("has_paid") or
        (email_rec and email_rec.get("has_paid")) or
        (dev_rec and dev_rec.get("has_paid")) or
        (merged_credits > 1) or
        has_verified_credit_proof(user_email=email, user_id=user_id, device_id=device_id, dev_data=dev_data)
    )
    expires_candidates = [
        x for x in (
            email_rec.get("expires_at") if isinstance(email_rec, dict) else None,
            existing.get("expires_at") if isinstance(existing, dict) else None,
        ) if isinstance(x, (int, float))
    ]
    merged_expires = max(expires_candidates) if expires_candidates else None
    if merged_expires and time.time() > merged_expires:
        merged_credits = 0

    created_at_val = (email_rec.get("created_at") if isinstance(email_rec, dict) else None) or user_data["created_at"]
    user_record = {
        "credits": merged_credits,
        "used": merged_used,
        "email": email,
        "name": name,
        "created_at": created_at_val,
        "last_login": time.time(),
        "has_paid": has_legit or (merged_credits > 0),
    }
    if merged_expires:
        user_record["expires_at"] = merged_expires

    dev_data[email] = dict(user_record)
    save_device_credits_data(dev_data)

    user_data.update(user_record)
    save_user_profile(user_id, user_data)

    resp = jsonify(
        ok=True,
        user=user_data,
        credits=merged_credits,
        used=merged_used,
        expires_at=merged_expires,
        has_paid=bool(user_record.get("has_paid")),
    )
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


@app.post("/api/project/save")
def project_save():
    d = request.get_json(force=True)
    name = (d.get("name") or "").strip() or "My Caption Project"
    pid = d.get("id") or f"proj_{uuid.uuid4().hex[:8]}"
    d["id"] = pid
    d["name"] = name
    d["updated"] = time.time()
    p_file = PROJECTS_DIR / f"{pid}.json"
    p_file.write_text(json.dumps(d, indent=2), encoding="utf-8")
    return jsonify(ok=True, id=pid, name=name)


@app.get("/api/project/list")
def project_list():
    user_id = request.args.get("user_id")
    projs = []
    for p in PROJECTS_DIR.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            # If user_id requested, filter to user
            if user_id and data.get("user_id") and data.get("user_id") != user_id:
                continue
            projs.append({
                "id": data.get("id", p.stem),
                "name": data.get("name", p.stem),
                "filename": data.get("filename"),
                "lines": len(data.get("captions", [])),
                "updated": data.get("updated", p.stat().st_mtime)
            })
        except Exception:
            pass
    projs.sort(key=lambda x: -x["updated"])
    return jsonify(projects=projs)


@app.get("/api/project/<pid>")
def project_load(pid):
    p_file = PROJECTS_DIR / f"{pid}.json"
    if not p_file.exists():
        return err("Project not found.", 404)
    return jsonify(json.loads(p_file.read_text(encoding="utf-8")))


@app.delete("/api/project/<pid>")
def project_delete(pid):
    p_file = PROJECTS_DIR / f"{pid}.json"
    if p_file.exists():
        try:
            p_file.unlink()
            return jsonify(ok=True)
        except Exception as e:
            return err(str(e), 500)
    return err("Project not found.", 404)


# ------------------------------------------------------------------ Instagram VIP Coupon & Credits
COUPONS_FILE = WORK / "coupons.json"
DEFAULT_COUPONS = {
    # Creator & Owner Codes (Unlimited 100 Credits)
    "NIKHILNOTTA1": {"credits": 100, "unlimited": True},
    "NIKHIL604": {"credits": 100, "unlimited": True},
    "PRO100": {"credits": 100, "unlimited": True},
    # Checkout Discount Coupons
    "KEIX 15": {"discount": True, "discount_pack10": 5, "discount_pack50": 10},
    "KEIX15": {"discount": True, "discount_pack10": 5, "discount_pack50": 10},
    "FAIZAN 30": {"discount": True, "discount_pack10": 5, "discount_pack50": 10},
    "FAIZAN30": {"discount": True, "discount_pack10": 5, "discount_pack50": 10},
    # 10 Exclusive Single-Use Codes (max 1 use total each, 2 free credits each)
    "VAULT4A": {"credits": 2, "max_uses": 1},
    "ZINE9K": {"credits": 2, "max_uses": 1},
    "HUD3M8": {"credits": 2, "max_uses": 1},
    "MINT6P": {"credits": 2, "max_uses": 1},
    "APEX2R": {"credits": 2, "max_uses": 1},
    "CLIP7W": {"credits": 2, "max_uses": 1},
    "NEON5D": {"credits": 2, "max_uses": 1},
    "GOLD8N": {"credits": 2, "max_uses": 1},
    "FRAME3T": {"credits": 2, "max_uses": 1},
    "SPARK9J": {"credits": 2, "max_uses": 1},
}


def load_coupons():
    db_res = db.db_load_coupons()
    if db_res is not None:
        return db_res
    merged = dict(DEFAULT_COUPONS)
    if COUPONS_FILE.exists():
        try:
            merged.update(json.loads(COUPONS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return merged



@app.post("/api/credits/check")
def check_device_credits():
    """Checks server-side export credits strictly connected to user's Gmail."""
    d = request.get_json(force=True) or {}
    user_email = (d.get("email") or "").strip().lower()
    device_id = (d.get("device_id") or "").strip()

    if not user_email:
        # Check if guest device has redeemed coupon credits
        data = load_device_credits_data()
        dev_rec = data.get(device_id) if (device_id and isinstance(data.get(device_id), dict)) else {}
        dev_credits = dev_rec.get("credits", 0) if isinstance(dev_rec.get("credits"), (int, float)) else 0
        resp0 = jsonify(credits=dev_credits, used=dev_rec.get("used", 0), has_paid=bool(dev_rec.get("has_paid")))
        resp0.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return resp0

    user_id = re.sub(r"\W", "_", user_email)
    user_profile = load_user_profile(user_id) or {}
    user_file = USERS_DIR / f"{user_id}.json"
    data = load_device_credits_data()
    email_rec = data.get(user_email) if isinstance(data.get(user_email), dict) else {}
    dev_rec = data.get(device_id) if (device_id and isinstance(data.get(device_id), dict)) else {}

    # Authoritative balance comes directly from user's Gmail profile / database / device
    credits_val = user_profile.get("credits")
    if credits_val is None:
        credits_val = email_rec.get("credits")
    if credits_val is None:
        credits_val = dev_rec.get("credits")

    used_count = max(
        int(user_profile.get("used", 0) or 0),
        int(email_rec.get("used", 0) or 0),
        int(dev_rec.get("used", 0) or 0)
    )

    if credits_val is None:
        # Brand new Gmail user: gets 1 free starter credit if unused!
        credits_val = 1 if (used_count == 0) else 0

    try:
        credits_val = max(0, int(credits_val))
    except (ValueError, TypeError):
        credits_val = 0

    has_paid = bool(user_profile.get("has_paid") or email_rec.get("has_paid") or dev_rec.get("has_paid") or credits_val > 1)
    expires_at = user_profile.get("expires_at") or email_rec.get("expires_at")

    if expires_at and time.time() > expires_at:
        credits_val = 0

    record = {
        "credits": credits_val,
        "used": used_count,
        "email": user_email,
        "has_paid": has_paid,
        "last_check": time.time(),
    }
    if expires_at:
        record["expires_at"] = expires_at

    data[user_email] = {**email_rec, **record}
    if device_id:
        data[device_id] = {**dev_rec, **record}
    save_device_credits_data(data)

    user_profile.update(record)
    save_user_profile(user_id, user_profile)

    resp = jsonify(credits=credits_val, used=used_count, expires_at=expires_at, has_paid=has_paid)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


@app.post("/api/credits/deduct")
def api_credits_deduct():
    """Atomically deducts 1 credit after video export completes, verified by export_id."""
    d = request.get_json(force=True) or {}
    export_id = (d.get("export_id") or "").strip()
    user_email = (d.get("email") or "").strip().lower()
    device_id = (d.get("device_id") or "").strip()
    user_name = (d.get("name") or "").strip()

    if not export_id:
        return jsonify(ok=False, error="export_id is required"), 400

    # 1. Try PostgreSQL atomic transaction with export_id idempotency
    db_res = db.db_deduct_export_credit(export_id, user_email, device_id)
    if db_res is not None:
        success, remaining, msg = db_res
        if not success:
            return jsonify(ok=False, error=msg), 400
        return jsonify(ok=True, remaining_credits=remaining, message=msg)

    # 2. File-based fallback
    return consume_device_credit()


@app.post("/api/credits/consume")
def consume_device_credit():
    """Deducts 1 credit directly from user's Gmail upon video export."""
    d = request.get_json(force=True) or {}
    user_email = (d.get("email") or "").strip().lower()
    user_name = (d.get("name") or "").strip()

    if not user_email:
        return jsonify(ok=False, error="Must be signed in with Gmail to export"), 401

    user_id = re.sub(r"\W", "_", user_email)
    user_profile = load_user_profile(user_id) or {}
    data = load_device_credits_data()
    email_rec = data.get(user_email) if isinstance(data.get(user_email), dict) else {}

    cur_credits = user_profile.get("credits")
    if cur_credits is None:
        cur_credits = email_rec.get("credits", 0)
    try:
        cur_credits = max(0, int(cur_credits))
    except (ValueError, TypeError):
        cur_credits = 0

    new_credits = max(0, cur_credits - 1)
    new_used = int(user_profile.get("used", email_rec.get("used", 0))) + 1

    user_profile["credits"] = new_credits
    user_profile["used"] = new_used
    user_profile["email"] = user_email
    user_profile["last_export"] = time.time()
    if user_name: user_profile["name"] = user_name
    save_user_profile(user_id, user_profile)

    data[user_email] = {
        **email_rec,
        "credits": new_credits,
        "used": new_used,
        "email": user_email,
        "last_export": time.time()
    }
    if user_name: data[user_email]["name"] = user_name
    save_device_credits_data(data)

    return jsonify(ok=True, remaining_credits=new_credits)


@app.post("/api/credits/sync")
def sync_device_credits():
    """Returns authoritative server credit balance for the user's Gmail."""
    d = request.get_json(force=True) or {}
    user_email = (d.get("email") or "").strip().lower()
    if not user_email:
        return jsonify(ok=True, credits=0)

    user_id = re.sub(r"\W", "_", user_email)
    u_prof = load_user_profile(user_id) or {}
    dev_data = load_device_credits_data()
    email_rec = dev_data.get(user_email) if isinstance(dev_data.get(user_email), dict) else {}

    credits_val = u_prof.get("credits")
    if credits_val is None:
        credits_val = email_rec.get("credits", 0)
    try:
        credits_val = max(0, int(credits_val))
    except (ValueError, TypeError):
        credits_val = 0

    return jsonify(ok=True, credits=credits_val)


@app.get("/api/admin/users")
def admin_users_summary():
    """Private admin overview showing who signed up and who used their 1-free export."""
    token = request.args.get("key", "").strip()
    # Simple secure secret key or dev check
    if token != "nikhil604":
        return jsonify(error="Unauthorized. Add ?key=nikhil604 to URL."), 401

    dev_file = DATA_DIR / "device_credits.json"
    data = {}
    if dev_file.exists():
        try:
            data = json.loads(dev_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    users_summary = []
    for k, v in data.items():
        users_summary.append({
            "identifier": k,
            "email": v.get("email", k if "@" in k else "Device Guest"),
            "name": v.get("name", "Creator"),
            "used_free_limit": v.get("used", 0) >= 1,
            "total_exports": v.get("used", 0),
            "remaining_credits": v.get("credits", 0),
            "last_active": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(v.get("last_export", time.time()))) if v.get("last_export") else "Never"
        })

    return jsonify(
        total_tracked_users=len(users_summary),
        users_who_used_free_export=len([u for u in users_summary if u["used_free_limit"]]),
        users=users_summary
    )

@app.post("/api/coupons/redeem")
def redeem_coupon():
    d = request.get_json(force=True)
    code = (d.get("code") or "").strip().upper()
    norm_code = re.sub(r"\s+", "", code)
    user_id = d.get("user_id") or d.get("device_id") or "guest"
    device_id = d.get("device_id") or user_id
    if not code:
        return err("Please enter a coupon code.")

    # 1. Check for payment discount coupons (e.g. keix 15 / faizan 30)
    if norm_code in ("KEIX15", "FAIZAN30"):
        disp_code = "faizan 30" if norm_code == "FAIZAN30" else "keix 15"
        return jsonify(
            ok=True,
            discount=True,
            code=disp_code,
            discount_pack10=5,
            discount_pack50=10,
            price_pack10=15,
            price_pack50=40,
            message=f"🎉 Coupon '{disp_code}' applied! Single Pass is now ₹15 (₹5 OFF) & Weekly Pack is now ₹40 (₹10 OFF)."
        )

    coupons = load_coupons()
    if code not in coupons:
        return err("Invalid coupon code. Please check and try again.", 400)

    c_info = coupons[code]
    credits_to_add = c_info.get("credits", 10)

    redeemed = load_redeemed_coupons()

    # Check code usage count
    max_allowed = c_info.get("max_uses")
    is_unlimited = bool(c_info.get("unlimited"))

    # Count how many times this specific code has been redeemed globally
    code_global_uses = sum(1 for k in redeemed.keys() if k.endswith(f":{code}") or (f":{code}_" in k))
    if not is_unlimited and max_allowed is not None and code_global_uses >= max_allowed:
        times_word = "time" if max_allowed == 1 else "times"
        return err(f"This coupon code has reached its maximum limit (used {max_allowed} {times_word} already).", 400)

    # For limited codes, also prevent the same user from redeeming twice
    user_email = (d.get("email") or "").strip().lower()
    user_key = f"{user_id}:{code}"
    if not is_unlimited and user_key in redeemed:
        return err("You have already used this coupon code!", 400)

    # Record redemption with linked metadata in persistent DATA_DIR + cloud storage
    redeem_entry_key = f"{user_id}:{code}_{int(time.time())}" if is_unlimited else user_key
    redeemed[redeem_entry_key] = {
        "ts": time.time(),
        "user_id": user_id,
        "device_id": device_id,
        "email": user_email,
        "code": code,
    }
    save_redeemed_coupons(redeemed)

    # Update device credits server-side
    dev_data = load_device_credits_data()
    valid_days = c_info.get("days")
    expires_at = (time.time() + valid_days * 86400) if valid_days else None

    keys_to_update = set(filter(None, [device_id, user_id, user_email]))
    for k in keys_to_update:
        if k in dev_data:
            dev_data[k]["credits"] = dev_data[k].get("credits", 0) + credits_to_add
            dev_data[k]["has_paid"] = True
            if expires_at: dev_data[k]["expires_at"] = expires_at
            if user_email: dev_data[k]["email"] = user_email
        else:
            dev_data[k] = {"credits": credits_to_add, "used": 0, "has_paid": True, "created_at": time.time()}
            if expires_at: dev_data[k]["expires_at"] = expires_at
            if user_email: dev_data[k]["email"] = user_email
    total_synced_credits = max(
        (dev_data.get(user_email) or {}).get("credits", 0),
        (dev_data.get(device_id) or {}).get("credits", 0),
        credits_to_add
    )
    save_device_credits_data(dev_data)
    if user_email:
        uid = re.sub(r"\W", "_", user_email)
        u_profile = load_user_profile(uid)
        u_profile["credits"] = max(u_profile.get("credits", 0), total_synced_credits)
        u_profile["email"] = user_email
        u_profile["has_paid"] = True
        save_user_profile(uid, u_profile)

    return jsonify(
        ok=True,
        code=code,
        added_credits=credits_to_add,
        total_credits=total_synced_credits,
        message=f"🎉 Success! {credits_to_add} Free Video Exports unlocked!"
    )


# ------------------------------------------------------------------ Razorpay Payment Routes
try:
    from razorpay_routes import register_razorpay_routes
    register_razorpay_routes(app, WORK)
except Exception as _rzp_err:
    print("Warning: Razorpay routes registration error:", _rzp_err)


# ------------------------------------------------------------------ upload / transcribe
@app.post("/api/upload")
def upload():
    f = request.files.get("video") or request.files.get("file")
    if not f or not f.filename:
        return err("Choose a video first.")
    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED:
        return err("Please use MP4, MOV, MKV, WebM, M4V or AVI.")
    if not ffmpeg_path():
        return err("FFmpeg is not installed. Follow SETUP.md first.", 500)
    name = f"{uuid.uuid4().hex[:12]}{ext}"
    f.save(WORK / name)
    try:
        info = probe(WORK / name)
    except Exception as e:
        (WORK / name).unlink(missing_ok=True)
        return err(f"This video could not be read: {e}")

    # Enforce strict 2-Minute (120s) limit designed for Reels & Shorts
    vid_dur = float(info.get("duration") or 0.0)
    if vid_dur > 125.0:
        (WORK / name).unlink(missing_ok=True)
        mins = int(vid_dur // 60)
        secs = int(vid_dur % 60)
        return err(f"⏱️ Video length is {mins}m {secs}s. Maximum 2 minutes allowed for viral Reels & Shorts! Please trim or select a shorter video.", 400)

    return jsonify(filename=name, original_name=secure_filename(f.filename), **info)


@app.get("/api/transcription/providers")
def transcription_providers():
    """Expose provider availability without ever returning credential values."""
    return jsonify(
        groq_available=bool(os.environ.get("GROQ_API_KEY")),
        elevenlabs_available=bool(elevenlabs_api_key()),
        default_provider="groq",
    )


_MODELS = {}
_VOSK_MODEL = None


def elevenlabs_api_key():
    """Read the ElevenLabs key from either common Render variable spelling."""
    return (os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("elevenlabs_api_key") or "").strip()


def normalize_transcription_keyterms(value):
    """Keep optional user vocabulary hints bounded before sending them to ASR providers."""
    if isinstance(value, (list, tuple)):
        candidates = value
    else:
        candidates = re.split(r"[,;\n]+", str(value or ""))
    terms = []
    seen = set()
    total_chars = 0
    for candidate in candidates:
        term = re.sub(r"\s+", " ", str(candidate or "")).strip()[:50]
        key = term.casefold()
        if not term or key in seen:
            continue
        if len(terms) >= 20 or total_chars + len(term) > 300:
            break
        terms.append(term)
        seen.add(key)
        total_chars += len(term)
    return terms


def get_vosk_model(lang="en-us"):
    global _VOSK_MODEL
    if _VOSK_MODEL is None and module_ok("vosk"):
        import vosk
        try:
            code = str(lang or "en-us").lower().replace("_", "-").split("-")[0]
            model_lang = {"en": "en-us", "hi": "hi", "ur": "ur"}.get(code, "en-us")
            _VOSK_MODEL = vosk.Model(lang=model_lang)
        except Exception as e:
            print("Vosk load warning:", e)
            _VOSK_MODEL = None
    return _VOSK_MODEL


def get_model(size):
    from faster_whisper import WhisperModel
    if size not in _MODELS:
        _MODELS[size] = WhisperModel(size, device="cpu", compute_type="int8")
    return _MODELS[size]


HINGLISH_WHISPER_PROMPT = (
    "यह बोली हुई Hinglish या गाने के lyrics हो सकते हैं। हिंदी देवनागरी में और "
    "साफ़ English शब्द English में लिखें। गाए हुए शब्द और दोहराए गए मुखड़े ज्यों के त्यों रखें। "
    "जो शब्द साफ़ सुनाई न दे उसे अनुमान से न भरें; अनुवाद या सारांश न करें।"
)


def transcribe_with_elevenlabs(path, api_key, raw_lang, is_hinglish, keyterms=None):
    """Transcribe a media file with Scribe and return words plus timing quality."""
    import requests

    language_codes = {
        "hinglish": "hin", "hi-latn": "hin", "hi_en": "hin", "hi": "hin",
        "hi-in": "hin", "hindi": "hin", "en-in": "eng", "en": "eng",
        "en-us": "eng", "en-gb": "eng", "english": "eng", "es": "spa",
        "fr": "fra", "de": "deu", "pt": "por",
    }
    language_code = language_codes.get(raw_lang)
    form_data = [
        ("model_id", "scribe_v3"),
        ("timestamps_granularity", "word"),
        ("tag_audio_events", "false"),
        ("diarize", "false"),
    ]
    if language_code:
        form_data.append(("language_code", language_code))
    if is_hinglish:
        form_data.append(("secondary_language_codes", "eng"))
    for term in keyterms or []:
        form_data.append(("keyterms", term))

    with open(path, "rb") as media:
        response = requests.post(
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": api_key},
            files={"file": (Path(path).name, media, "application/octet-stream")},
            data=form_data,
            timeout=180,
        )
    if not response.ok:
        return None, response.status_code, None, False, False

    result = response.json()
    detected = str(result.get("language_code") or "").lower()
    is_hinglish_output = is_hinglish or (raw_lang in ("auto", "") and detected in ("hi", "hin", "hindi"))
    words = []
    estimated_timing = False
    for item in result.get("words") or []:
        if item.get("type") not in (None, "word"):
            continue
        token = str(item.get("text") or "").strip()
        if not token:
            continue
        try:
            start = float(item.get("start"))
            end = float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end) and start >= 0 and end > start):
            continue
        if is_hinglish_output and hinglish.is_devanagari(token):
            token = hinglish.devanagari_to_hinglish(token)
        token = hinglish.standardize_spelling(token)
        words.append((start, end, token))

    if words:
        return words, None, detected, is_hinglish_output, estimated_timing

    # Keep text-only provider responses usable. Timing is necessarily estimated,
    # and the API response labels it so the editor does not imply exact sync.
    text = str(result.get("text") or "").strip()
    tokens = text.split()
    if tokens:
        try:
            duration = float((probe(path) or {}).get("duration") or 0)
        except Exception:
            duration = 0
        if not math.isfinite(duration) or duration <= 0:
            duration = max(1.0, len(tokens) * 0.32)
        weights = [max(1, len(re.sub(r"[^\w']", "", token, flags=re.UNICODE))) ** 0.72 for token in tokens]
        weight_total = sum(weights) or len(tokens)
        cursor = 0.0
        for token, weight in zip(tokens, weights):
            start = cursor
            cursor += duration * weight / weight_total
            if is_hinglish_output and hinglish.is_devanagari(token):
                token = hinglish.devanagari_to_hinglish(token)
            words.append((round(start, 3), round(cursor, 3), hinglish.standardize_spelling(token)))
        estimated_timing = True
        return words, None, detected, is_hinglish_output, estimated_timing

    # The provider accepted the request but recognized no words (for example,
    # silence). Keep this distinct from a failed HTTP request.
    return [], None, detected, is_hinglish_output, False


def normalize_hinglish_words(words):
    """Apply the same romanization and spelling cleanup to every ASR fallback."""
    normalized = []
    for start, end, text in words:
        token = str(text or "").strip()
        if not token:
            continue
        if hinglish.is_devanagari(token):
            token = hinglish.devanagari_to_hinglish(token)
        normalized.append((start, end, hinglish.standardize_spelling(token)))
    return normalized


def _has_vocal_energy(video_path, start, end, threshold_db=-33.0):
    """Checks 250Hz-3400Hz vocal band RMS so pure beats/silence are skipped."""
    try:
        proc = subprocess.run([
            ffmpeg_path(), "-hide_banner", "-nostats",
            "-ss", str(start), "-to", str(end),
            "-i", str(video_path), "-vn",
            "-af", "highpass=f=250,lowpass=f=3400,astats=metadata=1:reset=0",
            "-f", "null", "-"
        ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        rms_matches = re.findall(r"RMS level dB:\s*(-?\d+(?:\.\d+)?)", proc.stderr or "")
        if not rms_matches:
            return False
        return float(rms_matches[-1]) > threshold_db
    except Exception:
        return True


def _is_clean_gap_segment(seg, max_no_speech=0.72):
    txt = (seg.get("text") or "").strip().lower()
    if not txt or txt in {"thank you", "thanks for watching", "subscribe", "amara.org", "music", "applause", "धन्यवाद", "संगीत"}:
        return False
    if float(seg.get("no_speech_prob", 0.0)) > max_no_speech:
        return False
    if float(seg.get("avg_logprob", 0.0)) < -1.05:
        return False
    if float(seg.get("compression_ratio", 1.0)) > 2.2:
        return False
    return True


def transcribe_audio_gap(audio_path, gap_start, gap_end, lang_code="hi-IN", is_hinglish=True, keyterms=None):
    """Two-tier vocal-gated gap recovery: 1.0x vocal EQ -> 1.35x sung-lyric fallback."""
    gap_dur = float(gap_end) - float(gap_start)
    if gap_dur < 0.85 or not _has_vocal_energy(audio_path, gap_start, gap_end):
        return []
    import requests
    groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    pad_start = max(0.0, float(gap_start) - 0.30)
    pad_end = float(gap_end) + 0.30
    attempts = [(1.0, "0.0", 0.72)]
    if gap_dur >= 1.3:
        attempts.append((1.35, "0.2", 0.85))
    tmp_flac = WORK / f"gap_{uuid.uuid4().hex[:8]}.flac"
    try:
        for speed, temp, max_nsp in attempts:
            atempo_f = f",atempo={speed}" if speed != 1.0 else ""
            af_chain = f"highpass=f=100,lowpass=f=7800,equalizer=f=2200:t=q:w=1.0:g=2.5{atempo_f},dynaudnorm=f=75:g=7:p=0.9"
            subprocess.run([
                ffmpeg_path(), "-y", "-ss", str(pad_start), "-to", str(pad_end),
                "-i", str(audio_path), "-vn", "-af", af_chain, "-ar", "16000", "-ac", "1", str(tmp_flac)
            ], capture_output=True, check=True)
            with open(tmp_flac, "rb") as af:
                resp = requests.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {groq_key}"},
                    files={"file": (tmp_flac.name, af, "audio/flac")},
                    data=[
                        ("model", "whisper-large-v3"),
                        ("response_format", "verbose_json"),
                        ("temperature", temp),
                        ("timestamp_granularities[]", "word"),
                        ("timestamp_granularities[]", "segment"),
                    ] + ([
                        ("language", "hi"),
                        ("prompt", HINGLISH_WHISPER_PROMPT + (
                            " संभावित नाम या विशेष शब्द: " + ", ".join(keyterms) +
                            "। इन्हें केवल तभी लिखें जब ऑडियो में सचमुच सुनाई दें।"
                            if keyterms else ""
                        )),
                    ] if is_hinglish else [
                        ("language", (lang_code or "hi-IN").split("-")[0]),
                    ] + ([
                        ("prompt", "Possible names or special terms: " + ", ".join(keyterms) + ". Include them only when clearly audible.")
                    ] if keyterms else [])),
                    timeout=30,
                )
            if not resp.ok:
                continue
            rj = resp.json()
            segs = rj.get("segments") or []
            raw_w = rj.get("words") or []
            if not segs or not all(_is_clean_gap_segment(s, max_nsp) for s in segs):
                continue
            out_words = []
            for w in raw_w:
                tok = (w.get("word") or "").strip()
                if not tok:
                    continue
                ws = round(pad_start + float(w.get("start", 0)) * speed, 3)
                we = round(pad_start + float(w.get("end", 0)) * speed, 3)
                mid = (ws + we) / 2.0
                if (gap_start - 0.05) <= mid <= (gap_end + 0.05):
                    if is_hinglish and hinglish.is_devanagari(tok):
                        tok = hinglish.devanagari_to_hinglish(tok)
                    tok = hinglish.standardize_spelling(tok)
                    out_words.append((ws, we, tok))
            if out_words:
                return out_words
        return []
    except Exception:
        return []
    finally:
        tmp_flac.unlink(missing_ok=True)


@app.post("/api/transcribe")
def transcribe():
    d = request.get_json(force=True)
    try:
        name = safe_name(d.get("filename", ""))
    except FileNotFoundError as e:
        return err(str(e), 404)
    size = d.get("model") if d.get("model") in ("tiny", "base", "small", "medium") else "small"
    raw_lang = (d.get("language") or "").strip().lower()
    transcription_provider = str(d.get("transcription_provider") or "groq").strip().lower()
    keyterms = normalize_transcription_keyterms(d.get("keyterms"))
    if transcription_provider not in ("groq", "elevenlabs"):
        return err("Choose Groq Whisper or ElevenLabs Scribe.")

    # Intelligent language detection and Hinglish mapping
    is_hinglish = False
    if raw_lang in ("hinglish", "en-in", "hi-latn", "hi_en"):
        is_hinglish = True
        recognition_lang = "hi-IN"
        target_label = "Hinglish"
        # The Hinglish script option uses Hindi ASR for Hindi word recognition,
        # then romanizes Hindi below while retaining clearly spoken English.
        whisper_lang = "hi"
        whisper_prompt = HINGLISH_WHISPER_PROMPT
    elif raw_lang in ("hi", "hi-in", "hindi"):
        is_hinglish = False
        recognition_lang = "hi-IN"
        target_label = "Hindi"
        whisper_lang = "hi"
        whisper_prompt = "हिंदी भाषण और संवाद।"
    elif not raw_lang or raw_lang == "auto":
        is_hinglish = False
        recognition_lang = "en-US"
        target_label = "Auto Detect"
        whisper_lang = None
        whisper_prompt = "Hinglish, Hindi, English casual dialogue."
    elif raw_lang in ("en", "en-us", "english"):
        is_hinglish = False
        recognition_lang = "en-US"
        target_label = "English (US)"
        whisper_lang = "en"
        whisper_prompt = "English dialogue."
    elif raw_lang in ("en-gb", "uk"):
        is_hinglish = False
        recognition_lang = "en-GB"
        target_label = "English (UK)"
        whisper_lang = "en"
        whisper_prompt = "English dialogue."
    elif raw_lang in ("ur", "urdu"):
        is_hinglish = False
        recognition_lang = "ur-PK"
        target_label = "Urdu"
        whisper_lang = "ur"
        whisper_prompt = "اردو تقریر"
    elif raw_lang in ("ar", "arabic"):
        is_hinglish = False
        recognition_lang = "ar-SA"
        target_label = "Arabic"
        whisper_lang = "ar"
        whisper_prompt = "كلام عربي"
    elif raw_lang in ("es", "spanish"):
        is_hinglish = False
        recognition_lang = "es-ES"
        target_label = "Spanish"
        whisper_lang = "es"
        whisper_prompt = "Español."
    elif raw_lang in ("fr", "french"):
        is_hinglish = False
        recognition_lang = "fr-FR"
        target_label = "French"
        whisper_lang = "fr"
        whisper_prompt = "Français."
    elif raw_lang in ("de", "german"):
        is_hinglish = False
        recognition_lang = "de-DE"
        target_label = "German"
        whisper_lang = "de"
        whisper_prompt = "Deutsch."
    else:
        is_hinglish = False
        recognition_lang = raw_lang
        target_label = raw_lang
        whisper_lang = raw_lang.split("-")[0]
        whisper_prompt = None

    per = int(d.get("wordsPerCaption") or 3)
    keys = int(d.get("maxKeys") if d.get("maxKeys") is not None else 1)

    words = []
    detected_lang = target_label
    transcription_engine = None
    estimated_timing = False

    if transcription_provider == "elevenlabs":
        eleven_key = elevenlabs_api_key()
        if not eleven_key:
            return err("ElevenLabs Scribe is selected, but ELEVENLABS_API_KEY is not configured on the server.", 503)
        try:
            words, provider_status, detected_code, detected_hinglish, estimated_timing = transcribe_with_elevenlabs(
                WORK / name, eleven_key, raw_lang, is_hinglish, keyterms
            )
            if provider_status:
                if provider_status == 401 or provider_status == 403:
                    return err("ElevenLabs rejected the configured API key. Check the server key and account access.", 502)
                if provider_status == 429:
                    return err("ElevenLabs transcription quota or rate limit was reached.", 429)
                return err(f"ElevenLabs transcription failed (HTTP {provider_status}).", 502)
            if not words:
                return err(
                    "ElevenLabs accepted the request but found no speech. Check that the video has audible speech, "
                    "or enter a script to sync captions.",
                    422,
                )
            if detected_hinglish and raw_lang in ("auto", ""):
                is_hinglish = True
                detected_lang = "Hinglish"
            elif detected_code:
                detected_lang = target_label if is_hinglish else detected_code
            transcription_engine = "ElevenLabs Scribe v3"
        except Exception as exc:
            app.logger.warning("ElevenLabs transcription failed (%s)", type(exc).__name__)
            return err("ElevenLabs transcription could not complete. Check the server logs for a safe diagnostic.", 502)

    # Built-in high-accuracy Whisper Large v3 key (always ready out of the box, zero user prompt)
    # Primary: GROQ_API_KEY env var (set on Render), Fallback: request body
    groq_key = (os.environ.get("GROQ_API_KEY") or d.get("groq_api_key") or "").strip()
    groq_model = d.get("groq_model") or os.environ.get("GROQ_MODEL")
    if groq_model not in ("whisper-large-v3", "whisper-large-v3-turbo"):
        # Accuracy is the default for every language and clip type. Turbo stays
        # available as an explicit server override and as the retry fallback.
        groq_model = "whisper-large-v3"
    groq_engine_name = "Groq Whisper Large v3" if groq_model == "whisper-large-v3" else "Groq Whisper Large v3 Turbo"
    if groq_key and transcription_provider == "groq":
        audio_for_groq = WORK / f"{name}_groq.flac"
        try:
            # Gently reduce bass-heavy music and lift vocal presence for Hinglish
            # without hard filtering that can erase consonants or sung words.
            vocal_filter = (
                "highpass=f=90,lowpass=f=7800,equalizer=f=2200:t=q:w=1.0:g=2.5,"
                "dynaudnorm=f=120:g=9:p=0.9,loudnorm=I=-16:TP=-1.5:LRA=11"
            ) if is_hinglish else "highpass=f=85,dynaudnorm=f=120:g=9:p=0.9,loudnorm=I=-16:TP=-1.5:LRA=11"
            subprocess.run([
                ffmpeg_path(), "-y", "-threads", "0", "-i", str(WORK / name), "-vn",
                "-af", vocal_filter,
                "-ar", "16000", "-ac", "1", str(audio_for_groq)
            ], capture_output=True, check=True)

            with open(audio_for_groq, "rb") as af:
                current_groq_model = groq_model
                headers = {"Authorization": f"Bearer {groq_key}"}
                import requests, time
                groq_resp = None
                for attempt in range(2):
                    af.seek(0)
                    files = {"file": (f"{name}.flac", af, "audio/flac")}
                    post_data = [
                        ("model", current_groq_model),
                        ("response_format", "verbose_json"),
                        ("temperature", "0.0"),
                        ("timestamp_granularities[]", "word"),
                        ("timestamp_granularities[]", "segment"),
                    ]
                    if is_hinglish:
                        post_data.append(("language", "hi"))
                        hint_suffix = (
                            " संभावित नाम या विशेष शब्द: " + ", ".join(keyterms) +
                            "। इन्हें केवल तभी लिखें जब ऑडियो में सचमुच सुनाई दें।"
                        ) if keyterms else ""
                        post_data.append(("prompt", whisper_prompt + hint_suffix))
                    elif whisper_lang:
                        post_data.append(("language", whisper_lang))
                        if keyterms:
                            post_data.append(("prompt", "Possible names or special terms: " + ", ".join(keyterms) + ". Include them only when clearly audible."))
                    elif keyterms:
                        post_data.append(("prompt", "Possible names or special terms: " + ", ".join(keyterms) + ". Include them only when clearly audible; keep the spoken language unchanged."))
                    try:
                        groq_resp = requests.post(
                            "https://api.groq.com/openai/v1/audio/transcriptions",
                            headers=headers,
                            files=files,
                            data=post_data,
                            timeout=120
                        )
                        if groq_resp.ok:
                            break
                        if groq_resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                            current_groq_model = "whisper-large-v3" if current_groq_model.endswith("-turbo") else "whisper-large-v3-turbo"
                            time.sleep(1.5)
                            continue
                    except (requests.Timeout, requests.RequestException):
                        if attempt == 0:
                            current_groq_model = "whisper-large-v3" if current_groq_model.endswith("-turbo") else "whisper-large-v3-turbo"
                            time.sleep(1.5)
                            continue
                        break

                if groq_resp and groq_resp.ok:
                    res_json = groq_resp.json()
                    raw_words = res_json.get("words") or []
                    if not raw_words and "segments" in res_json:
                        for s in res_json["segments"]:
                            raw_words.extend(s.get("words") or [])

                    # Intelligent Auto-Detect for Indian languages & Hinglish
                    detected_code = str(res_json.get("language") or "").lower()
                    has_devanagari = any(hinglish.is_devanagari(w.get("word", "")) for w in raw_words)

                    if raw_lang in ("hinglish", "en-in", "hi-latn", "hi_en") or (raw_lang in ("auto", "") and (detected_code in ("hi", "hindi", "mr", "ne", "ur") or has_devanagari)):
                        is_hinglish = True
                        detected_lang = "Hinglish"
                    else:
                        detected_lang = res_json.get("language") or detected_lang

                    for w in raw_words:
                        t = (w.get("word") or "").strip()
                        if t:
                            if is_hinglish and hinglish.is_devanagari(t):
                                t = hinglish.devanagari_to_hinglish(t)
                            t = hinglish.standardize_spelling(t)
                            words.append((float(w.get("start", 0)), float(w.get("end", 0)), t))

                    # If raw_words missed words in a segment, recover that segment's tokens smoothly across its duration
                    for seg in res_json.get("segments", []):
                        s_start = float(seg.get("start", 0))
                        s_end = float(seg.get("end", s_start + 1.0))
                        seg_text = (seg.get("text") or "").strip()
                        if not seg_text:
                            continue
                        seg_tokens = [t.strip() for t in seg_text.split() if t.strip()]
                        if not seg_tokens:
                            continue
                        seg_words = [w for w in words if (s_start - 0.05) <= w[0] < (s_end + 0.05)]
                        # If word-level timestamps dropped more than 30% of this segment's words:
                        if len(seg_words) < len(seg_tokens) * 0.7:
                            estimated_timing = True
                            words = [w for w in words if not (s_start <= w[0] < s_end)]
                            dur_per_token = max(0.12, (s_end - s_start) / len(seg_tokens))
                            for idx_t, tok in enumerate(seg_tokens):
                                w_s = round(s_start + idx_t * dur_per_token, 3)
                                w_e = round(s_start + (idx_t + 1) * dur_per_token, 3)
                                if is_hinglish and hinglish.is_devanagari(tok):
                                    tok = hinglish.devanagari_to_hinglish(tok)
                                tok = hinglish.standardize_spelling(tok)
                                words.append((w_s, w_e, tok))

                    if not words and res_json.get("text"):
                        estimated_timing = True
                        full_text = res_json.get("text", "")
                        if raw_lang in ("hinglish", "en-in", "hi-latn", "hi_en") or hinglish.is_devanagari(full_text):
                            is_hinglish = True
                            detected_lang = "Hinglish"
                        tokens = full_text.split()
                        if tokens:
                            audio_dur = float(res_json.get("duration") or 5.0)
                            token_dur = max(0.1, audio_dur / len(tokens))
                            for idx_t, tok in enumerate(tokens):
                                w_s = round(idx_t * token_dur, 3)
                                w_e = round((idx_t + 1) * token_dur, 3)
                                if is_hinglish and hinglish.is_devanagari(tok):
                                    tok = hinglish.devanagari_to_hinglish(tok)
                                tok = hinglish.standardize_spelling(tok)
                                words.append((w_s, w_e, tok))

                    words.sort(key=lambda x: x[0])

                    # Failsafe: check for any wide audio gaps (> 0.8s) where speech might have been skipped
                    gap_fillers = []
                    for idx_g in range(len(words) - 1):
                        g_start = words[idx_g][1]
                        g_end = words[idx_g + 1][0]
                        if (g_end - g_start) > 0.8:
                            recovered = transcribe_audio_gap(WORK / name, g_start, g_end,
                                                             lang_code=recognition_lang, is_hinglish=is_hinglish,
                                                             keyterms=keyterms)
                            if recovered:
                                gap_fillers.extend(recovered)

                    if words:
                        first_s = words[0][0]
                        if first_s > 3.0:
                            recovered = transcribe_audio_gap(WORK / name, 0.0, first_s,
                                                             lang_code=recognition_lang, is_hinglish=is_hinglish,
                                                             keyterms=keyterms)
                            if recovered:
                                gap_fillers.extend(recovered)
                        last_e = words[-1][1]
                        try:
                            vid_dur = float(probe(WORK / name).get("duration") or (last_e + 1.0))
                            if (vid_dur - last_e) > 3.0:
                                recovered = transcribe_audio_gap(WORK / name, last_e, vid_dur,
                                                                 lang_code=recognition_lang, is_hinglish=is_hinglish,
                                                                 keyterms=keyterms)
                                if recovered:
                                    gap_fillers.extend(recovered)
                        except Exception:
                            pass

                    if gap_fillers:
                        words.extend(gap_fillers)
                        words.sort(key=lambda x: x[0])

                    if words:
                        transcription_engine = groq_engine_name
        except Exception as groq_err:
            app.logger.warning("%s failed (%s)", groq_engine_name, type(groq_err).__name__)
        finally:
            if audio_for_groq.exists():
                try:
                    audio_for_groq.unlink()
                except Exception:
                    pass

    # 1. Try faster-whisper if available
    if not words and module_ok("faster_whisper"):
        try:
            model = get_model(size)
            beam_size = 3 if size == "tiny" else 5
            segs, info = model.transcribe(
                str(WORK / name),
                beam_size=beam_size,
                vad_filter=False,
                word_timestamps=True,
                language=whisper_lang,
                initial_prompt=whisper_prompt,
                condition_on_previous_text=False,
            )
            for seg in segs:
                seg_text = (seg.text or "").strip()
                tokens = [t.strip() for t in seg_text.split() if t.strip()]
                seg_words = seg.words or []
                valid_w = []
                for w in seg_words:
                    t = (w.word or "").strip()
                    if t:
                        valid_w.append((float(w.start), float(w.end), t))

                if len(valid_w) == len(tokens):
                    for ws, we, wt in valid_w:
                        if is_hinglish and hinglish.is_devanagari(wt):
                            wt = hinglish.devanagari_to_hinglish(wt)
                        words.append((ws, we, wt))
                elif len(valid_w) > 0:
                    estimated_timing = True
                    for ws, we, wt in valid_w:
                        if is_hinglish and hinglish.is_devanagari(wt):
                            wt = hinglish.devanagari_to_hinglish(wt)
                        words.append((ws, we, wt))
                    missing = tokens[len(valid_w):]
                    tail_start = max(float(seg.start), valid_w[-1][1])
                    tail_end = max(tail_start + 0.25, float(seg.end))
                    step = (tail_end - tail_start) / len(missing)
                    for idx_m, m_tok in enumerate(missing):
                        if is_hinglish and hinglish.is_devanagari(m_tok):
                            m_tok = hinglish.devanagari_to_hinglish(m_tok)
                        words.append((round(tail_start + idx_m * step, 3), round(tail_start + (idx_m + 1) * step, 3), m_tok))
                elif tokens:
                    estimated_timing = True
                    dur = max(0.2, float(seg.end) - float(seg.start))
                    step = dur / len(tokens)
                    for idx_t, tok in enumerate(tokens):
                        if is_hinglish and hinglish.is_devanagari(tok):
                            tok = hinglish.devanagari_to_hinglish(tok)
                        words.append((round(float(seg.start) + idx_t * step, 3), round(float(seg.start) + (idx_t + 1) * step, 3), tok))
            if hasattr(info, "language"):
                detected_lang = target_label if is_hinglish else info.language
            if words:
                transcription_engine = "Whisper"
        except Exception as exc:
            app.logger.warning("Local Whisper failed (%s)", type(exc).__name__)

    # 2. High-Accuracy Hinglish & Multi-Language Voiceover Speech Engine
    if not words and module_ok("speech_recognition"):
        wav_path = WORK / f"{name}_speech.wav"
        try:
            # Extract vocal track directly without delay-causing filter buffers
            subprocess.run([
                ffmpeg_path(), "-y", "-i", str(WORK / name), "-vn",
                "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav_path)
            ], capture_output=True, check=True)

            import speech_recognition as sr
            import wave, math, struct

            wf = wave.open(str(wav_path), "rb")
            framerate = wf.getframerate()
            total_frames = wf.getnframes()
            total_dur = max(0.5, total_frames / float(framerate))

            # Keep the online fallback in a single selected language; language
            # cascades can silently accept a wrong-language guess for Hinglish.
            # Modest overlap helps avoid clipping a word at a chunk boundary.
            chunk_len = 5.8
            overlap = 0.25
            step = chunk_len - overlap
            segments = []
            s = 0.0
            while s < total_dur:
                e = min(total_dur, s + chunk_len)
                # Fold a tiny trailing remainder into this chunk rather than
                # sending Google a mostly-overlap fragment with no context.
                if 0 < total_dur - e < 1.2:
                    e = total_dur
                if e - s >= 0.3:
                    segments.append((round(s, 2), round(e, 2)))
                if e >= total_dur:
                    break
                s += step

            r = sr.Recognizer()
            r.energy_threshold = 70
            r.dynamic_energy_threshold = True

            google_lang = recognition_lang or "en-US"

            def transcribe_segment(seg_start, seg_end):
                seg_len = seg_end - seg_start
                if seg_len < 0.25:
                    return []
                start_frame = max(0, int(seg_start * framerate))
                num_frames = min(total_frames - start_frame, int(seg_len * framerate))
                if num_frames <= 0:
                    return []

                wf.setpos(start_frame)
                raw_bytes = wf.readframes(num_frames)
                audio_chunk = sr.AudioData(raw_bytes, framerate, 2)

                txt = None
                langs_to_try = ["hi-IN", "en-IN"] if is_hinglish else [google_lang]

                for lang_candidate in langs_to_try:
                    try:
                        txt = r.recognize_google(audio_chunk, language=lang_candidate)
                        if txt and txt.strip():
                            break
                    except Exception:
                        continue

                if not txt:
                    return []

                raw_tokens = [t.strip() for t in txt.split() if t.strip()]
                seg_words = []
                if raw_tokens:
                    active_start = seg_start
                    active_end = seg_end
                    active_len = max(0.2, active_end - active_start)

                    weights = [max(1, len(re.sub(r"[^\w']", "", tok))) ** 0.72 for tok in raw_tokens]
                    total_weight = sum(weights) or len(raw_tokens)
                    cursor = 0.0
                    for j, tok in enumerate(raw_tokens):
                        w_start = round(active_start + cursor, 3)
                        cursor += active_len * weights[j] / total_weight
                        w_end = round(active_start + min(active_len, cursor), 3)

                        final_token = tok
                        if is_hinglish and hinglish.is_devanagari(tok):
                            final_token = hinglish.devanagari_to_hinglish(tok)

                        seg_words.append((w_start, w_end, final_token))
                return seg_words

            for seg_start, seg_end in segments:
                res_words = transcribe_segment(seg_start, seg_end)
                if res_words:
                    for word in res_words:
                        # The overlap can repeat a word at a boundary; discard
                        # only matching tokens whose estimated times overlap.
                        if words and word[0] < words[-1][1]:
                            clean = lambda value: re.sub(r"\W+", "", value, flags=re.UNICODE).casefold()
                            if clean(word[2]) == clean(words[-1][2]):
                                continue
                        words.append(word)

            wf.close()
            wav_path.unlink(missing_ok=True)

            if words:
                transcription_engine = "Google Voice AI"
                estimated_timing = True
        except Exception as exc:
            if 'wav_path' in locals() and wav_path.exists():
                wav_path.unlink(missing_ok=True)
            app.logger.warning("Google Speech Recognition failed (%s)", type(exc).__name__)

    # 3. Fallback: Offline Vosk Local Speech Engine
    if not words and module_ok("vosk"):
        try:
            v_model = get_vosk_model(raw_lang or "en-us")
            if v_model:
                import vosk, wave
                wav_path = WORK / f"{name}_vosk.wav"
                subprocess.run([ffmpeg_path(), "-y", "-i", str(WORK / name), "-vn", "-acodec", "pcm_s16le",
                                "-ar", "16000", "-ac", "1", str(wav_path)],
                               capture_output=True, check=True)
                wf = wave.open(str(wav_path), "rb")
                rec = vosk.KaldiRecognizer(v_model, wf.getframerate())
                rec.SetWords(True)
                while True:
                    data = wf.readframes(4000)
                    if len(data) == 0:
                        break
                    if rec.AcceptWaveform(data):
                        res = json.loads(rec.Result())
                        for w in res.get("result", []):
                            tok = str(w["word"])
                            if is_hinglish and hinglish.is_devanagari(tok):
                                tok = hinglish.devanagari_to_hinglish(tok)
                            words.append((float(w["start"]), float(w["end"]), tok))
                final = json.loads(rec.FinalResult())
                for w in final.get("result", []):
                    tok = str(w["word"])
                    if is_hinglish and hinglish.is_devanagari(tok):
                        tok = hinglish.devanagari_to_hinglish(tok)
                    words.append((float(w["start"]), float(w["end"]), tok))
                wf.close()
                wav_path.unlink(missing_ok=True)
                if words:
                    transcription_engine = "Vosk Offline AI"
        except Exception as exc:
            app.logger.warning("Vosk transcription failed (%s)", type(exc).__name__)

    if not words:
        return err(
            "No speech was recognized. Check that the video has audible speech, "
            "try another transcription provider, or enter a script to sync captions.",
            422,
        )

    if is_hinglish:
        words = normalize_hinglish_words(words)

    caps = stylelib.build_captions(words, per=max(1, min(8, per)), max_keys=max(0, min(3, keys)))
    timing_quality = "estimated" if estimated_timing else "word"
    return jsonify(captions=caps, words=[[round(a, 3), round(b, 3), t] for a, b, t in words],
                   language=detected_lang, engine=transcription_engine or "Speech AI",
                   timing_quality=timing_quality)


@app.post("/api/regroup")
def regroup():
    d = request.get_json(force=True)
    try:
        words = [(float(a), float(b), str(t)) for a, b, t in d.get("words", [])]
    except Exception:
        return err("Bad word list.")
    caps = stylelib.build_captions(words, per=max(1, min(8, int(d.get("per", 3)))),
                                   max_keys=max(0, min(3, int(d.get("maxKeys", 1)))))
    return jsonify(captions=caps)


# ------------------------------------------------------------------ auto-cuts
@app.post("/api/silence")
def silence():
    d = request.get_json(force=True)
    try:
        name = safe_name(d.get("filename", ""))
        info = probe(WORK / name)
        if not info["has_audio"]:
            return err("This video has no audio, so silence cannot be detected.")
        noise = max(-60.0, min(-15.0, float(d.get("noiseDb", -30))))
        gap = max(0.2, min(3.0, float(d.get("minSilence", 0.5))))
        pad = max(0.0, min(0.5, float(d.get("pad", 0.12))))
        sil = cutlib.detect_silences(ffmpeg_path(), WORK / name, info["duration"], noise, gap)
        cuts = cutlib.plan_cuts(sil, info["duration"], pad=pad)
    except FileNotFoundError as e:
        return err(str(e), 404)
    except Exception as e:
        return err(str(e), 500)
    saved = sum(b - a for a, b in cuts)
    return jsonify(cuts=cuts, saved=round(saved, 2), duration=info["duration"])


# ------------------------------------------------------------------ b-roll
@app.get("/api/broll/config")
def broll_get_config():
    p_key = pexels_key()
    c_key = coverr_key()
    has_key = bool(p_key or c_key)
    provider = "pexels" if p_key else "coverr"
    return jsonify(has_key=has_key, provider=provider, coverr_active=bool(c_key), pexels_active=bool(p_key))


@app.post("/api/broll/config")
def broll_config():
    d = request.get_json(force=True) or {}
    key = str(d.get("key", "")).strip()
    provider = str(d.get("provider", "")).strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,120}", key):
        return err("That does not look like a valid API key.")
    cfg = load_config()
    if provider == "coverr" or len(key) == 32:
        cfg["coverr_key"] = key
    else:
        cfg["pexels_key"] = key
    CONFIG.write_text(json.dumps(cfg), encoding="utf-8")
    return jsonify(ok=True)


# ------------------------------------------------------------------ audio upload (background music)
@app.post("/api/upload-audio")
def upload_audio():
    f = request.files.get("audio")
    if not f or not f.filename:
        return err("Choose an audio file first.")
    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED_AUDIO:
        return err("Please use MP3, WAV, M4A, OGG, AAC or FLAC.")
    name = f"bgm_{uuid.uuid4().hex[:8]}{ext}"
    f.save(WORK / name)
    return jsonify(filename=name, original_name=secure_filename(f.filename))


VOICE_PRESETS = {
    "eleven_bunty": {
        "provider": "elevenlabs",
        "voice_id": "FZkK3TvQ0pjyDmT8fzIW",
        "label": "🚀 ElevenLabs Bunty (Reel King - High Retention)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "bunty": {
        "provider": "elevenlabs",
        "voice_id": "FZkK3TvQ0pjyDmT8fzIW",
        "label": "🚀 ElevenLabs Bunty (Reel King - High Retention)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "special_voice": {
        "provider": "elevenlabs",
        "voice_id": "IKne3meq5aSn9XLyUdCD",
        "label": "⭐ Special Voice (ElevenLabs Charlie - Exact Reel Tone)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "eleven_adam": {
        "provider": "elevenlabs",
        "voice_id": "pNInz6obpgDQGcFmaJgB",
        "label": "🔥 ElevenLabs Adam (Deep Viral Creator)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "eleven_george": {
        "provider": "elevenlabs",
        "voice_id": "JBFqnCBsd6RMkjVDRZzb",
        "label": "🎙️ ElevenLabs George (Warm Storyteller)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "eleven_callum": {
        "provider": "elevenlabs",
        "voice_id": "N2lVS1w4EtoT3dr4eOWO",
        "label": "⚡ ElevenLabs Callum (Dynamic Creator)",
        "fallback_voice": "hi-IN-MadhurNeural"
    },
    "madhur_creator": {"provider": "edge", "voice": "hi-IN-MadhurNeural", "rate": "+10%", "pitch": "-1Hz", "label": "🔥 Viral Reel Storyteller (Madhur)"},
    "swara_soft": {"provider": "edge", "voice": "hi-IN-SwaraNeural", "rate": "-2%", "pitch": "+0Hz", "label": "🌸 Soft & Emotional Aesthetic (Swara)"},
    "madhur_fast": {"provider": "edge", "voice": "hi-IN-MadhurNeural", "rate": "+18%", "pitch": "+0Hz", "label": "⚡ High-Retention Fast Reel (Madhur)"},
    "prabhat_hinglish": {"provider": "edge", "voice": "en-IN-PrabhatNeural", "rate": "+6%", "pitch": "+0Hz", "label": "🇮🇳 Casual Hinglish Creator (Prabhat)"},
    "madhur_calm": {"provider": "edge", "voice": "hi-IN-MadhurNeural", "rate": "-4%", "pitch": "-3Hz", "label": "🎙️ Calm Documentary / Podcast (Madhur)"},
    "swara_creator": {"provider": "edge", "voice": "hi-IN-SwaraNeural", "rate": "+10%", "pitch": "+2Hz", "label": "⚡ Dynamic Reel Creator (Swara)"},
    "neerja_expressive": {"provider": "edge", "voice": "en-IN-NeerjaExpressiveNeural", "rate": "+6%", "pitch": "+0Hz", "label": "✨ Expressive Reel Creator (Neerja)"},
    "jenny_soft": {"provider": "edge", "voice": "en-US-JennyNeural", "rate": "+0%", "pitch": "+0Hz", "label": "🇺🇸 Soft English Human (Jenny)"},
    "guy_calm": {"provider": "edge", "voice": "en-US-GuyNeural", "rate": "-2%", "pitch": "-2Hz", "label": "🇺🇸 Calm English Podcast (Guy)"},
}

@app.post("/api/voiceover")
def generate_voiceover():
    """Generate high-quality viral Hindi & human creator voiceover using neural TTS."""
    data = request.get_json(silent=True) or {}
    text = str(data.get("text", "")).strip()
    voice_key = str(data.get("voice", "eleven_bunty")).strip()

    if not text:
        text = "नमस्ते दोस्तों! आज मैं आपको बताने वाला हूँ एक ऐसा सीक्रेट जो आपकी ज़िंदगी बदल देगा।" 
    if len(text) > 4000:
        return err("Voiceover scripts are limited to 4,000 characters.")

    cfg = VOICE_PRESETS.get(voice_key, VOICE_PRESETS["eleven_bunty"])
    filename = f"voiceover_{uuid.uuid4().hex[:12]}.mp3"
    out_path = WORK / filename

    try:
        import asyncio, edge_tts, requests
        eleven_key = elevenlabs_api_key() or (data.get("eleven_api_key") or "").strip()

        # 1. High-fidelity ElevenLabs synthesis
        if cfg.get("provider") == "elevenlabs" and eleven_key:
            try:
                voice_id = cfg.get("voice_id", "IKne3meq5aSn9XLyUdCD")
                el_resp = requests.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                    headers={"xi-api-key": eleven_key, "Content-Type": "application/json"},
                    json={
                        "text": text,
                        "model_id": "eleven_multilingual_v2",
                        "voice_settings": {"stability": 0.48, "similarity_boost": 0.78}
                    },
                    timeout=50
                )
                if el_resp.ok and len(el_resp.content) > 500:
                    out_path.write_bytes(el_resp.content)
            except Exception as el_err:
                print("ElevenLabs note (fallback will be used):", el_err)

        # 2. Neural edge-tts fallback if ElevenLabs was not used or failed
        if not out_path.exists() or out_path.stat().st_size == 0:
            edge_v = cfg.get("voice") or cfg.get("fallback_voice") or "hi-IN-MadhurNeural"
            temp_raw = WORK / f"temp_{filename}"
            async def _run_tts():
                comm = edge_tts.Communicate(text, edge_v, rate=cfg.get("rate", "+10%"), pitch=cfg.get("pitch", "-1Hz"))
                await comm.save(str(temp_raw))

            asyncio.run(_run_tts())
            if temp_raw.exists():
                subprocess.run([
                    ffmpeg_path(), "-y", "-i", str(temp_raw),
                    "-af", "volume=1.25,alimiter=limit=0.98",
                    str(out_path)
                ], capture_output=True)
                try: temp_raw.unlink()
                except Exception: pass
            if not out_path.exists() or out_path.stat().st_size == 0:
                if temp_raw.exists():
                    temp_raw.replace(out_path)

        if not out_path.exists() or out_path.stat().st_size == 0:
            return err("Voiceover generation produced an empty file.", 502)

        # Directly replace video audio with new voiceover if video_filename provided
        video_filename = data.get("video_filename") or data.get("filename")
        if video_filename:
            try:
                vid_path = WORK / safe_name(video_filename)
                if vid_path.exists():
                    tmp_v = WORK / f"temp_{video_filename}"
                    subprocess.run([
                        ffmpeg_path(), "-y", "-i", str(vid_path), "-i", str(out_path),
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-map", "0:v:0", "-map", "1:a:0",
                        "-shortest", str(tmp_v)
                    ], capture_output=True, check=True)
                    if tmp_v.exists() and tmp_v.stat().st_size > 0:
                        tmp_v.replace(vid_path)
            except Exception as fe:
                print("Note: FFmpeg replace audio note:", fe)

        # Transcribe the generated voiceover with Whisper to produce synchronized captions
        words = []
        try:
            groq_key = (data.get("groq_api_key") or os.environ.get("GROQ_API_KEY") or "").strip()
            if groq_key:
                with open(out_path, "rb") as af:
                    post_data = {
                        "model": "whisper-large-v3",
                        "response_format": "verbose_json",
                        "timestamp_granularities[]": "word"
                    }
                    headers = {"Authorization": f"Bearer {groq_key}"}
                    import requests
                    res = requests.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers=headers,
                        files={"file": (filename, af, "audio/mpeg")},
                        data=post_data,
                        timeout=30
                    )
                    if res.ok:
                        rjson = res.json()
                        raw_w = rjson.get("words") or []
                        if not raw_w and "segments" in rjson:
                            for s in rjson["segments"]:
                                raw_w.extend(s.get("words") or [])
                        for w in raw_w:
                            wt = (w.get("word") or "").strip()
                            if wt:
                                words.append((float(w.get("start", 0)), float(w.get("end", 0)), wt))
        except Exception as e:
            print("Note: voiceover auto-transcription skipped:", e)

        # Fallback word-timing if groq transcription was not run
        if not words:
            try:
                probe_res = subprocess.run([
                    ffmpeg_path(), "-i", str(out_path)
                ], capture_output=True, text=True)
                dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", probe_res.stderr)
                total_dur = 4.0
                if dur_match:
                    h, m, s = dur_match.groups()
                    total_dur = float(h)*3600 + float(m)*60 + float(s)
                
                toks = text.split()
                if toks:
                    w_dur = total_dur / len(toks)
                    for idx, t in enumerate(toks):
                        words.append((idx * w_dur, (idx + 1) * w_dur, t))
            except Exception:
                pass

        captions = []
        if words:
            caps = stylelib.build_captions(words, 3, 1)
            captions = caps

        return jsonify(
            filename=filename,
            voice=voice_key,
            voice_label=cfg.get("label"),
            captions=captions,
            video_updated=bool(video_filename)
        )
    except Exception as exc:
        return err(f"Could not generate voiceover: {str(exc)[:250]}", 502)


@app.post("/api/clean_captions")
def clean_captions():
    """Removes unnecessary filler sounds, repeated words, and closes caption gaps."""
    data = request.get_json(silent=True) or {}
    caps = data.get("captions", [])
    if not caps:
        return err("No captions to clean.")
    try:
        cleaned_caps, fillers, repeats, gaps = stylelib.clean_captions_data(
            caps,
            remove_fillers=bool(data.get("remove_fillers", True)),
            remove_repeats=bool(data.get("remove_repeats", True)),
            close_gaps=bool(data.get("close_gaps", True))
        )
        return jsonify(
            success=True,
            captions=cleaned_caps,
            removed_fillers=fillers,
            removed_repeats=repeats,
            closed_gaps=gaps
        )
    except Exception as exc:
        return err(f"Error cleaning captions: {str(exc)}", 500)


@app.post("/api/broll/suggest")
def broll_suggest():
    d = request.get_json(force=True)
    slots = broll.suggest_slots(d.get("captions", []), float(d.get("duration", 0)))
    return jsonify(slots=slots)


@app.post("/api/broll/auto_generate")
def broll_auto_generate():
    d = request.get_json(force=True) or {}
    captions = d.get("captions", [])
    duration = float(d.get("duration", 0))
    orient = d.get("orientation") if d.get("orientation") in ("portrait", "landscape", "square") else "portrait"
    max_slots = int(d.get("max_slots", 6))
    key = coverr_key()
    try:
        brolls = broll.auto_generate_brolls(captions, duration, key=key, orientation=orient, max_slots=max_slots)
        return jsonify(brolls=brolls, count=len(brolls))
    except Exception as exc:
        return err(f"Auto B-roll error: {str(exc)}", 500)


@app.post("/api/broll/search")
def broll_search():
    d = request.get_json(force=True)
    q = str(d.get("query", "")).strip()[:80]
    if not q:
        return err("Type what you want to search for.")
    orient = d.get("orientation") if d.get("orientation") in ("portrait", "landscape", "square") else "portrait"
    provider = str(d.get("provider", "auto")).lower()
    key = str(d.get("key", "")).strip() or (coverr_key() if provider == "coverr" else (pexels_key() or coverr_key()))
    try:
        return jsonify(results=broll.search(q, key, orient, provider=provider))
    except RuntimeError as e:
        return err(str(e), 502)
    except Exception as e:
        return err(f"Could not reach stock video provider: {str(e)}", 502)


@app.post("/api/auto_edit")
def auto_edit():
    d = request.get_json(silent=True) or {}
    purpose = str(d.get("purpose", "auto"))
    style = str(d.get("style", "balanced"))
    visual_fx = bool(d.get("visualFx", True))
    sfx = bool(d.get("sfx", True))
    clean_voice = bool(d.get("cleanVoice", True))
    remove_silence = bool(d.get("removeSilence", False))

    fx_map = {
        "restrained": ["vignette"],
        "balanced": ["punch-in", "vignette"],
        "expressive": ["crash-zoom", "punch-in", "flash", "teal-gold"],
    }
    return jsonify({
        "ok": True,
        "plan": {
            "purpose": purpose,
            "style": style,
            "brollLayout": "split50" if purpose == "teach" else ("behind" if style == "expressive" else "cover"),
            "brollMotion": "whip-pan" if style == "expressive" else "steady-push",
            "fx": fx_map.get(style, ["punch-in", "vignette"]) if visual_fx else [],
            "sfx": sfx,
            "cleanVoice": clean_voice,
            "removeSilence": remove_silence,
        }
    })


# ------------------------------------------------------------------ studio voice enhancer
@app.post("/api/enhance_voice")
def enhance_voice():
    d = request.get_json(force=True)
    try:
        name = safe_name(d.get("filename", ""))
    except FileNotFoundError as e:
        return err(str(e), 404)

    in_path = WORK / name
    if not in_path.exists():
        return err("Video file not found.", 404)

    boost = float(d.get("boost", 1.25))
    denoise = bool(d.get("denoise", True))
    clarity = bool(d.get("clarity", True))

    # Build studio vocal filter chain:
    # 1. Highpass (80Hz) to cut microphone thumps, lowpass (8000Hz) to cut high hiss
    # 2. afftdn noise reduction
    # 3. equalizer clarity boost around 3.5kHz (+3.5dB)
    # 4. volume boost
    # 5. loudnorm broadcast loudness normalization
    filters = []
    if denoise:
        filters.append("highpass=f=80,lowpass=f=8000,afftdn=nr=12:nf=-25")
    else:
        filters.append("highpass=f=75")
    if clarity:
        filters.append("equalizer=f=3500:t=q:w=1.2:g=3.5")
    filters.append(f"volume={boost:.2f}")
    filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")

    af_chain = ",".join(filters)
    out_name = f"enhanced_{name}"
    out_path = WORK / out_name

    cmd = [
        ffmpeg_path(), "-y", "-i", str(in_path),
        "-c:v", "copy",
        "-af", af_chain,
        "-c:a", "aac", "-b:a", "192k",
        str(out_path)
    ]
    try:
        subprocess.run(cmd, capture_output=True, check=True)
        return jsonify(ok=True, enhanced_filename=out_name, message="Voice successfully enhanced with Studio Sound!")
    except Exception as exc:
        return err(f"Voice enhancement failed: {str(exc)}", 500)


# ------------------------------------------------------------------ export
def cut_filter(keep, W, H, fps, zoom, has_audio):
    parts, vin, ain = [], [], []
    for i, (a, b) in enumerate(keep):
        v = f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS"
        if zoom and i % 2 == 1:
            v += ",crop=trunc(iw/1.1/2)*2:trunc(ih/1.1/2)*2"
        parts.append(v + f",scale={W}:{H},setsar=1,fps={fps}[v{i}]")
        vin.append(f"[v{i}]")
        if has_audio:
            dur = b - a
            fade = min(0.02, dur / 3)
            parts.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={dur - fade:.3f}:d={fade:.3f}[a{i}]")
            ain.append(f"[a{i}]")
    n = len(keep)
    if has_audio:
        parts.append("".join(f"{v}{a}" for v, a in zip(vin, ain)) + f"concat=n={n}:v=1:a=1[vo][ao]")
    else:
        parts.append("".join(vin) + f"concat=n={n}:v=1:a=0[vo]")
    return ";".join(parts)


def overlay_filter(W, H, fps, brolls, ass_name, person_name=None, duration=None, front_ass_name=None, pull_down_y=0.0, zoom_val=1.0):
    if pull_down_y and pull_down_y > 0.001:
        eff_zoom = max(zoom_val, 1.0 + pull_down_y * 2.1)
        scaled_w = int(round(W * eff_zoom))
        scaled_w = scaled_w if scaled_w % 2 == 0 else scaled_w + 1
        scaled_h = int(round(H * eff_zoom))
        scaled_h = scaled_h if scaled_h % 2 == 0 else scaled_h + 1
        crop_x = int(round((scaled_w - W) / 2.0))
        crop_x = crop_x if crop_x % 2 == 0 else crop_x - 1
        crop_y_center = int(round((scaled_h - H) / 2.0))
        offset = int(round(H * pull_down_y))
        crop_y = max(0, min(scaled_h - H, crop_y_center - offset))
        crop_y = crop_y if crop_y % 2 == 0 else crop_y - 1
        crop_y = max(0, crop_y)
        parts = [f"[0:v]scale={scaled_w}:{scaled_h},crop={W}:{H}:{crop_x}:{crop_y},setsar=1,format=yuv420p[base0]"]
    else:
        scaled_w, scaled_h, crop_x, crop_y = W, H, 0, 0
        parts = [f"[0:v]scale={W}:{H},setsar=1,format=yuv420p[base0]"]
    for i, b in enumerate(brolls):
        s, e = b["start"], b["end"]
        layout = b.get("layout", "full")
        fade = min(0.2, (e - s) / 3)
        if layout == "above":
            h_half = (H // 2) - ((H // 2) % 2)
            scale_filter = f"scale={W}:{h_half}:force_original_aspect_ratio=increase,crop={W}:{h_half}"
            x_pos, y_pos = "0", "0"
        elif layout == "below":
            h_half = (H // 2) - ((H // 2) % 2)
            y_offset = H - h_half
            scale_filter = f"scale={W}:{h_half}:force_original_aspect_ratio=increase,crop={W}:{h_half}"
            x_pos, y_pos = "0", f"{y_offset}"
        elif layout == "circle":
            diam = int(min(W, H) * 0.38) - (int(min(W, H) * 0.38) % 2)
            margin_x = int(W * 0.04)
            margin_y = int(H * 0.04)
            x_pos = f"{W - diam - margin_x}"
            y_pos = f"{margin_y}"
            scale_filter = f"scale={diam}:{diam}:force_original_aspect_ratio=increase,crop={diam}:{diam},geq=lum='p(X,Y)':a='if(lte(hypot(X-W/2,Y-H/2),{diam/2:.1f}),255,0)'"
        elif layout in ("window", "pip"):
            w_win = int(W * 0.44) - (int(W * 0.44) % 2)
            h_win = int(H * 0.28) - (int(H * 0.28) % 2)
            margin_x = int(W * 0.04)
            margin_y = int(H * 0.05)
            x_pos = f"{W - w_win - margin_x}"
            y_pos = f"{margin_y}"
            scale_filter = f"scale={w_win}:{h_win}:force_original_aspect_ratio=increase,crop={w_win}:{h_win}"
        else:
            x_pos, y_pos = "0", "0"
            scale_filter = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"

        parts.append(
            f"[{i + 1}:v]trim=duration={e - s:.3f},setpts=PTS-STARTPTS+{s:.3f}/TB,"
            f"{scale_filter},setsar=1,fps={fps},"
            f"format=yuva420p,fade=t=in:st={s:.3f}:d={fade:.3f}:alpha=1,"
            f"fade=t=out:st={e - fade:.3f}:d={fade:.3f}:alpha=1[b{i}]")
        parts.append(f"[base{i}][b{i}]overlay=x={x_pos}:y={y_pos}:enable='between(t,{s:.3f},{e:.3f})':eof_action=pass[base{i + 1}]")
    last = f"base{len(brolls)}"
    if ass_name and person_name:
        # Behind person mode: hero keyword on background, person cutout on top, front subtitles on top of person
        parts.append(f"[{last}]ass={ass_name}:fontsdir=fonts[captioned]")
        person_input = 1 + len(brolls)
        if pull_down_y and pull_down_y > 0.001:
            parts.append(f"[{person_input}:v]fps={fps},scale={scaled_w}:{scaled_h},crop={W}:{H}:{crop_x}:{crop_y},setsar=1,format=rgba[person]")
        else:
            parts.append(f"[{person_input}:v]fps={fps},scale={W}:{H},setsar=1,format=rgba[person]")
        parts.append("[captioned][person]overlay=shortest=1:format=auto[subject]")
    elif ass_name:
        parts.append(f"[{last}]ass={ass_name}:fontsdir=fonts[subject]")
    else:
        parts.append(f"[{last}]null[subject]")
    if front_ass_name:
        parts.append(f"[subject]ass={front_ass_name}:fontsdir=fonts[vout]")
    else:
        parts.append("[subject]null[vout]")
    return ";".join(parts)


def sync_fonts():
    dst = WORK / "fonts"
    dst.mkdir(exist_ok=True)
    for p in FONTS_DIR.glob("*"):
        if p.suffix.lower() in (".ttf", ".otf"):
            t = dst / p.name
            if not t.exists() or t.stat().st_size != p.stat().st_size:
                shutil.copy2(p, t)


def export_worker(job_id, d):
    job = JOBS[job_id]
    temp = []
    try:
        with EXPORT_LOCK:
            job.update(status="working", message="Preparing...", progress=1)
            name = safe_name(d.get("filename", ""))
            src = WORK / name
            info = probe(src)

            # Aspect ratio support
            aspect = d.get("aspect", "original")
            quality = str(d.get("quality", "high")).lower()
            if quality in ("high", "1080p", "1080"):
                max_short = 1080
            elif quality in ("fast", "480p", "480"):
                max_short = 480
            else:
                max_short = 720
            W, H = out_dims_aspect(info["width"], info["height"], aspect, max_short=max_short)

            fps = info["fps"]
            duration = info["duration"]
            sync_fonts()

            # Quality settings (supports up to 1080p Full HD)
            crf_map = {"high": "18", "1080p": "18", "balanced": "20", "720p": "20", "fast": "24", "480p": "24"}
            preset_map = {"high": "veryfast", "1080p": "veryfast", "balanced": "ultrafast", "720p": "ultrafast", "fast": "ultrafast", "480p": "ultrafast"}
            crf = crf_map.get(quality, "18" if max_short == 1080 else ("20" if max_short == 720 else "24"))
            preset = preset_map.get(quality, "ultrafast")

            # Speed setting
            speed = max(0.5, min(3.0, float(d.get("speed", 1.0))))

            # Video effects
            effects = d.get("effects", {})

            cuts = [c for c in d.get("cuts", []) if len(c) == 2]
            keep = cutlib.keep_segments(cuts, duration) if cuts else None
            if keep is not None and not keep:
                raise RuntimeError("Everything was cut out. Turn off some cuts.")
            remap = cutlib.Remap(keep) if keep else (lambda t: t)
            cur_duration = remap.total if keep else duration

            caps = []
            for c in d.get("captions", []):
                words = stylelib.caption_words(c)
                if words:
                    caps.append({"start": float(c["start"]), "end": float(c["end"]), "words": words})
            if keep:
                caps = cutlib.remap_captions(caps, remap)

            brolls = []
            for b in d.get("broll", []):
                s, e = remap(float(b["start"])), remap(float(b["end"]))
                if e - s >= 0.5:
                    brolls.append({"start": s, "end": e, "url": b["url"], "id": re.sub(r"\W", "", str(b["id"])), "layout": b.get("layout", "full")})

            graphics = d.get("graphics", [])
            if not (keep or caps or brolls or graphics or speed != 1.0 or any(effects.values()) or aspect != "original"):
                raise RuntimeError("Nothing to export yet. Add captions, graphics, cuts, effects or b-roll first.")

            step_span = 100.0
            current = name
            if keep:
                job["message"] = "Cutting out silence..."
                cut_name = f"{job_id}_cut.mp4"
                temp.append(WORK / cut_name)
                args = ["-i", name, "-filter_complex", cut_filter(keep, W, H, fps, bool(d.get("zoom")),
                                                                     info["has_audio"]),
                        "-map", "[vo]"] + (["-map", "[ao]"] if info["has_audio"] else []) + \
                       ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "0"] + \
                       (["-c:a", "aac", "-b:a", "192k"] if info["has_audio"] else []) + [cut_name]
                run_ffmpeg(args, job, cur_duration, 0, 30)
                current, step_span = cut_name, 50.0
                base = 30.0
            else:
                base = 0.0

            for i, b in enumerate(brolls):
                job["message"] = f"Downloading b-roll {i + 1} of {len(brolls)}..."
                path = broll.download(b["url"], WORK / f"broll_{b['id']}.mp4")
                bi = probe(path)
                b["file"] = path.name
            preset_id = d.get("preset_id") or (d.get("style", {}) or {}).get("preset_id") or (d.get("style", {}) or {}).get("id")
            requested_engine = d.get("engine", "auto")
            is_behind = bool(
                d.get("behindPerson") or
                d.get("behind_person") or
                (d.get("style") or {}).get("behindPerson") or
                (d.get("style") or {}).get("behind_person")
            )
            pull_down_y = float(d.get("pullDownY", 0.0) or (d.get("style") or {}).get("pullDownY", 0.0) or 0.0)
            zoom_val = float(d.get("videoZoom", 1.0) or (1.0 + pull_down_y * 2.1))
            is_remotion = requested_engine == "remotion" or (
                requested_engine != "ffmpeg" and is_remotion_available() and (bool(d.get("is_remotion")) or (preset_id in REMOTION_PRESET_IDS and not is_behind and not (pull_down_y > 0.001)))
            )

            if is_remotion:
                job["message"] = "Preparing Remotion premium render..."
                remotion_public = REMOTION_DIR / "public"
                remotion_public.mkdir(exist_ok=True)

                cur_video_path = WORK / current
                remotion_vid_name = f"input_{job_id}.mp4"
                remotion_vid_target = remotion_public / remotion_vid_name
                shutil.copy2(cur_video_path, remotion_vid_target)
                temp.append(remotion_vid_target)

                remotion_words = []
                final_word_only_presets = {"real_estate_1", "real_estate_2", "real_estate_3"}
                for c in caps:
                    caption_items = c.get("words", [])
                    for word_index, w in enumerate(caption_items):
                        if isinstance(w, dict):
                            ws = w.get("s", w.get("start", 0))
                            we = w.get("e", w.get("end", ws))
                            wt = w.get("t", w.get("word", ""))
                        else:
                            ws, we, wt = w[0], w[1], w[2]
                        timing = (round(float(ws), 3), round(float(we), 3), str(wt))
                        if preset_id in final_word_only_presets:
                            remotion_words.append((*timing, word_index == len(caption_items) - 1))
                        else:
                            remotion_words.append(timing)

                remotion_graphics = []
                raw_graphics = d.get("graphics", [])
                for g in raw_graphics:
                    try:
                        gs = remap(float(g.get("start", 0)))
                        ge = remap(float(g.get("end", 0)))
                        remotion_graphics.append({
                            "start": round(gs, 3),
                            "end": round(ge, 3),
                            "type": g.get("type", "kinetic_text"),
                            "text": str(g.get("text", "")),
                            "keyword": str(g.get("keyword", "")),
                            "position": g.get("position", "top")
                        })
                    except Exception:
                        pass

                for b in brolls:
                    b_src = WORK / b["file"]
                    b_dst = remotion_public / b["file"]
                    if b_src.exists() and not b_dst.exists():
                        shutil.copy2(b_src, b_dst)
                        temp.append(b_dst)
                    remotion_graphics.append({
                        "start": round(float(b["start"]), 3),
                        "end": round(float(b["end"]), 3),
                        "type": "broll",
                        "src": b["file"],
                        "layout": b.get("layout", "full")
                    })

                person_name = None

                palette_choice = d.get("palette") or {"c1": "#FFE600", "c2": "#FF7A18", "text": "#FFFFFF"}
                auto_color = bool(d.get("autoColor", False))

                props = premium_render.build_props(
                    video_name=remotion_vid_name,
                    words=remotion_words,
                    preset_id=preset_id,
                    graphics=remotion_graphics,
                    palette=palette_choice,
                    duration=cur_duration,
                    width=W,
                    height=H,
                    fps=30,
                    person_name=person_name,
                    auto_color=auto_color
                )

                job["message"] = "Rendering premium Remotion motion graphics..."
                out_name = f"{job_id}_final.mp4"
                out_file = WORK / out_name
                rem_span = 100.0 - base

                def on_render_progress(pct):
                    job.update(progress=round(base + (pct / 100.0) * rem_span, 1))

                try:
                    premium_render.render(props, out_file, on_progress=on_render_progress)
                except Exception as render_error:
                    # Keep exports usable when Remotion/Chromium cannot start
                    # in the current host; the FFmpeg path below still renders
                    # captions and returns a downloadable video.
                    print("Remotion render failed; falling back to FFmpeg:", render_error)
                    job.update(message="Premium renderer unavailable; finishing with compatible export...",
                               progress=base)
                else:
                    job.update(status="done", progress=100, message="Your video is ready! 🎬",
                               download=f"/download/{out_name}")
                    return

            ass_name = None
            front_ass_name = None
            is_behind_preset = False
            if caps:
                st = stylelib.clean_style(d.get("style"))
                # Streamlined fast ASS caption generation (behind-person cutout removed per user request)
                ass_name = f"{job_id}.ass"
                temp.append(WORK / ass_name)
                if st.get("layout") in ("stack", "side_by_side") or st.get("sideBySideDepth") or st.get("isDuo") or st.get("isSpecial"):
                    (WORK / ass_name).write_text(stylelib.build_stack_ass(caps, st, W, H, layer_filter="all"), encoding="utf-8")
                else:
                    (WORK / ass_name).write_text(stylelib.build_ass(caps, st, W, H), encoding="utf-8")
                front_ass_name = None
                person_name = None

            # Watermark injection
            wm = d.get("watermark") or {}
            wm_text = (wm.get("text") or "").strip()
            if wm_text:
                wm_pos = wm.get("position", "bottom-right")
                wm_opacity = float(wm.get("opacity", 0.8))
                wm_platform = wm.get("platform", "none")
                prefix = ""
                if wm_platform == "instagram":
                    prefix = "IG: "
                elif wm_platform == "youtube":
                    prefix = "YT: "
                elif wm_platform == "tiktok":
                    prefix = "TT: "
                elif wm_platform == "twitter":
                    prefix = "X: "
                full_wm = f"{prefix}{wm_text}"
                align_map = {"top-left": 7, "top-right": 9, "bottom-left": 1, "bottom-right": 3}
                an = align_map.get(wm_pos, 3)
                alpha_val = max(0, min(255, int((1.0 - wm_opacity) * 255)))
                alpha_hex = f"{alpha_val:02X}"
                if not ass_name:
                    ass_name = f"{job_id}.ass"
                    temp.append(WORK / ass_name)
                    header = f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Poppins,24,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,2,0,{an},25,25,25,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    (WORK / ass_name).write_text(header, encoding="utf-8")
                fs = max(18, int(H * 0.022))
                wm_line = f"Dialogue: 1,0:00:00.00,9:59:59.00,Default,,0,0,0,,{{\\an{an}\\alpha&H{alpha_hex}&\\fs{fs}\\bord2\\3c&H000000&\\b1}}{full_wm}\n"
                with open(WORK / ass_name, "a", encoding="utf-8") as af:
                    af.write(wm_line)

            # Build the final filter chain with effects
            job["message"] = "Adding captions, effects and b-roll..."
            out_ext = ".webm" if d.get("format") == "webm" else ".mp4"
            out_name = f"{job_id}_final{out_ext}"
            args = ["-i", current]
            for b in brolls:
                args += ["-i", b["file"]]
            if person_name:
                args += ["-i", str(WORK / person_name)]

            # Motion Graphics overlays
            graphics = d.get("graphics", [])
            if keep and graphics:
                for g in graphics:
                    g["start"] = remap(float(g["start"]))
                    g["end"] = remap(float(g["end"]))

            # Build overlay filter
            base_filter = overlay_filter(W, H, fps, brolls, ass_name, person_name, cur_duration, front_ass_name, pull_down_y=pull_down_y, zoom_val=zoom_val)

            final_v = "[vout]"
            if graphics:
                mg_inputs, mg_filters, mg_out_label, mg_temp_files = mg.build_motion_graphics_filter(
                    graphics, WORK, W, H, start_input_idx=1 + len(brolls) + (1 if person_name else 0), in_label="[vout]", out_label="[vmg_out]"
                )
                temp.extend(mg_temp_files)
                if mg_filters:
                    args += mg_inputs
                    base_filter = base_filter + ";" + mg_filters
                    final_v = mg_out_label

            # Add post-processing effects
            post_effects = []
            if effects.get("vignette"):
                post_effects.append("vignette=PI/4")
            if effects.get("sharpen"):
                post_effects.append("unsharp=5:5:1.0:5:5:0.0")
            if effects.get("cinemaBar"):
                bar_h = max(1, H // 12)
                post_effects.append(f"drawbox=x=0:y=0:w={W}:h={bar_h}:color=black:t=fill")
                post_effects.append(f"drawbox=x=0:y={H - bar_h}:w={W}:h={bar_h}:color=black:t=fill")

            if post_effects:
                effect_chain = ",".join(post_effects)
                base_filter = base_filter + f";{final_v}{effect_chain}[vpost]"
                final_v = "[vpost]"

            # Optional generated voiceover replaces the source audio. BGM can
            # still be mixed underneath it, while source audio remains the
            # default when replacement is not selected.
            replace_audio = bool(d.get("replaceOriginalAudio"))
            voice_file = None
            voice_input_index = None
            if replace_audio and d.get("voiceover"):
                try:
                    voice_file = WORK / safe_name(d.get("voiceover"))
                except FileNotFoundError:
                    raise RuntimeError("Generated voiceover was not found. Generate it again before exporting.")
                if not voice_file.exists():
                    raise RuntimeError("Generated voiceover was not found. Generate it again before exporting.")
                voice_input_index = sum(1 for arg in args if arg == "-i")
                args += ["-i", str(voice_file)]

            music_file = None
            music_input_index = None
            bg_music = d.get("bgMusic")
            if bg_music:
                try:
                    candidate = WORK / safe_name(bg_music)
                    if candidate.exists():
                        music_file = candidate
                        music_input_index = sum(1 for arg in args if arg == "-i")
                        args += ["-stream_loop", "-1", "-i", str(music_file)]
                except FileNotFoundError:
                    music_file = None

            audio_filters = []
            audio_labels = []
            if voice_file:
                audio_filters.append(f"[{voice_input_index}:a]aresample=48000,apad,atrim=0:{cur_duration:.3f},asetpts=PTS-STARTPTS[voiceaudio]")
                audio_labels.append("[voiceaudio]")
            elif info["has_audio"]:
                audio_filters.append(f"[0:a]aresample=48000,apad,atrim=0:{cur_duration:.3f},asetpts=PTS-STARTPTS[sourceaudio]")
                audio_labels.append("[sourceaudio]")

            if music_file:
                music_vol = max(0, min(100, int(d.get("musicVol", 30)))) / 100.0
                audio_filters.append(f"[{music_input_index}:a]aresample=48000,volume={music_vol:.3f},atrim=0:{cur_duration:.3f},asetpts=PTS-STARTPTS[musicaudio]")
                audio_labels.append("[musicaudio]")

            if len(audio_labels) == 2:
                audio_filters.append(f"{''.join(audio_labels)}amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[aout]")
                audio_map = "[aout]"
            elif audio_labels:
                audio_map = audio_labels[0]
            else:
                audio_map = None

            full_filter = base_filter + (";" + ";".join(audio_filters) if audio_filters else "")
            args += ["-filter_complex", full_filter, "-map", final_v]
            if audio_map:
                args += ["-map", audio_map]

            # Video codec settings
            if d.get("format") == "webm":
                args += ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", crf,
                         "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"]
            else:
                args += ["-c:v", "libx264", "-preset", preset, "-crf", crf,
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-threads", "0"]

            args += [out_name]
            run_ffmpeg(args, job, cur_duration, base, step_span)
            final_out_file = WORK / out_name
            cloud_url = cloud_storage.storage.upload_file(final_out_file)
            job.update(status="done", progress=100, message="Your video is ready! \U0001F389",
                       download=cloud_url or f"/download/{out_name}")
    except Exception as e:  # noqa
        job.update(status="error", message=str(e)[:1500])
    finally:
        for t in temp:
            try:
                t.unlink(missing_ok=True)
            except OSError:
                pass



@app.post("/api/save_canvas_export")
def save_canvas_export():
    if "video" not in request.files:
        return err("No overlay video uploaded", 400)

    file = request.files["video"]
    orig_name = secure_filename(file.filename or "captions_overlay.webm")
    out_id = uuid.uuid4().hex[:12]
    suffix = Path(orig_name).suffix.lower() or ".webm"
    temp_overlay = WORK / f"{out_id}_overlay{suffix}"
    file.save(temp_overlay)

    final_output = WORK / f"{out_id}_final.mp4"
    tmp_output = WORK / f"{out_id}_final.tmp.mp4"
    ff = ffmpeg_path()

    bgm_name = request.form.get("bgMusic")
    music_vol = request.form.get("musicVol")
    voiceover_name = request.form.get("voiceover")
    orig_filename = request.form.get("originalVideo")
    print(f"[save_canvas_export] Received originalVideo: '{orig_filename}'")

    bgm_file = (WORK / secure_filename(bgm_name)) if bgm_name else None
    if bgm_file and not bgm_file.exists():
        bgm_file = None

    voiceover_file = (WORK / secure_filename(voiceover_name)) if voiceover_name else None
    if voiceover_file and not voiceover_file.exists():
        voiceover_file = None

    orig_video_file = None
    if "originalVideoFile" in request.files and request.files["originalVideoFile"].filename:
        vf = request.files["originalVideoFile"]
        v_ext = Path(secure_filename(vf.filename)).suffix.lower() or ".mp4"
        orig_video_file = WORK / f"orig_{uuid.uuid4().hex[:8]}{v_ext}"
        vf.save(str(orig_video_file))
    elif orig_filename:
        clean_name = secure_filename(orig_filename)
        candidate = WORK / clean_name
        if candidate.exists() and candidate.is_file():
            orig_video_file = candidate
        else:
            stem = Path(clean_name).stem
            for f in WORK.glob(f"{stem}*"):
                if f.is_file() and f.suffix.lower() in [".mp4", ".mov", ".webm", ".avi", ".mkv"]:
                    orig_video_file = f
                    break
    print(f"[save_canvas_export] Resolved orig_video_file: {orig_video_file}")

    if not ff or not orig_video_file:
        temp_overlay.unlink(missing_ok=True)
        return err("Original video not found on server. Please upload it again and re-export.", 400)

    try:
        info = probe(orig_video_file)
        has_audio = bool(info.get("has_audio", True))
        duration = float(info.get("duration") or 0) or None
    except Exception:
        has_audio, duration = True, None

    try:
        vol_val = float(music_vol or 30) / 100.0
    except (ValueError, TypeError):
        vol_val = 0.3

    def build_cmd(decoder):
        cmd = [ff, "-y", "-i", str(orig_video_file)]
        if decoder:
            cmd += ["-c:v", decoder]
        cmd += ["-i", str(temp_overlay)]
        idx = 2
        vo_idx = bgm_idx = None
        if voiceover_file:
            vo_idx = idx
            idx += 1
            cmd += ["-i", str(voiceover_file)]
        if bgm_file:
            bgm_idx = idx
            idx += 1
            cmd += ["-stream_loop", "-1", "-i", str(bgm_file)]

        fc = ["[0:v]scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2[bg0];"
              "[1:v][bg0]scale2ref=flags=bicubic[ovs][bg];"
              "[ovs]chromakey=0x00FF00:0.18:0.08,format=yuva420p[ov];"
              "[bg][ov]overlay=0:0:eof_action=pass,format=yuv420p[vout]"]

        if vo_idx is not None:
            main_a = f"[{vo_idx}:a]"
        elif has_audio:
            main_a = "[0:a]"
        else:
            main_a = None

        if bgm_idx is not None:
            fc.append(f"[{bgm_idx}:a]volume={vol_val:.2f}[bgm]")
            if main_a:
                fc.append(f"{main_a}[bgm]amix=inputs=2:duration=first:dropout_transition=0[aout]")
                amap = "[aout]"
            else:
                amap = "[bgm]"
        else:
            amap = f"{vo_idx}:a" if vo_idx is not None else "0:a?"

        cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", amap]
        if duration:
            cmd += ["-t", f"{duration:.3f}"]
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                "-r", "30", "-pix_fmt", "yuv420p", "-threads", "2",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(tmp_output)]
        return cmd

    decoders = ["libvpx-vp9", "libvpx", None] if suffix == ".webm" else [None]
    ok = False
    last_err = ""
    for dec in decoders:
        tmp_output.unlink(missing_ok=True)
        try:
            res = subprocess.run(build_cmd(dec), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=600)
        except subprocess.TimeoutExpired:
            last_err = "Export timed out"
            print("[save_canvas_export] FFmpeg timeout")
            break
        if res.returncode == 0 and tmp_output.exists() and tmp_output.stat().st_size > 1024:
            try:
                probe(tmp_output)
                ok = True
                break
            except Exception as e:
                last_err = f"Output check failed: {e}"
        else:
            last_err = res.stderr.decode(errors="ignore")[-1500:]
        print(f"[save_canvas_export] decoder={dec} failed:", last_err)

    temp_overlay.unlink(missing_ok=True)

    if not ok:
        tmp_output.unlink(missing_ok=True)
        return err("Export failed. " + last_err[-300:], 500)

    tmp_output.replace(final_output)

    out_name = final_output.name
    cloud_url = cloud_storage.storage.upload_file(final_output)
    return jsonify({
        "ok": True,
        "download": cloud_url or f"/download/{out_name}",
        "filename": out_name,
        "video_url": cloud_url or f"/video/{out_name}"
    })

@app.post("/api/direct_download")
def api_direct_download():
    file = request.files.get("video")
    if not file:
        return jsonify({"ok": False, "error": "No file"}), 400
    out_id = uuid.uuid4().hex[:10]
    out_name = f"export_{out_id}_final.mp4"
    dest = WORK / out_name
    file.save(dest)
    cloud_url = None
    if cloud_storage.storage.is_enabled():
        cloud_url = cloud_storage.storage.upload_file(dest)
    return jsonify({
        "ok": True,
        "download": cloud_url or f"/download/{out_name}",
        "filename": out_name
    })


@app.get("/download/<path:filename>")
def download(filename):
    safe = Path(filename).name
    if not (safe.endswith("_final.mp4") or safe.endswith("_final.webm")):
        abort(404)
    local_p = WORK / safe
    if local_p.exists():
        dl_name = "captioned_video" + Path(safe).suffix
        return send_from_directory(WORK, safe, as_attachment=True, download_name=dl_name)
    if cloud_storage.storage.is_enabled():
        cloud_url = cloud_storage.storage.upload_file(local_p, cloud_key=safe)
        if cloud_url:
            return redirect(cloud_url)
    abort(404)


def cleanup_old(days=3):
    cutoff = time.time() - days * 86400
    for p in WORK.glob("*"):
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass





@app.post("/api/transliterate_hinglish")
def transliterate_hinglish():
    """Converts captions or text containing Devanagari Hindi into natural Romanized Hinglish."""
    d = request.get_json(force=True)
    if "text" in d and d.get("text"):
        return jsonify(ok=True, text=hinglish.devanagari_to_hinglish(str(d.get("text"))))

    captions = d.get("captions") or []
    words_list = d.get("words") or []

    converted_caps = []
    for cap in captions:
        cap_copy = dict(cap)
        if "text" in cap_copy and isinstance(cap_copy["text"], str):
            cap_copy["text"] = hinglish.devanagari_to_hinglish(cap_copy["text"])
        if "words" in cap_copy and isinstance(cap_copy["words"], list):
            new_sub_words = []
            for w in cap_copy["words"]:
                w_copy = dict(w)
                wt = str(w_copy.get("t") or w_copy.get("word") or "")
                converted_wt = hinglish.devanagari_to_hinglish(wt)
                if "t" in w_copy:
                    w_copy["t"] = converted_wt
                if "word" in w_copy:
                    w_copy["word"] = converted_wt
                new_sub_words.append(w_copy)
            cap_copy["words"] = new_sub_words
        converted_caps.append(cap_copy)

    converted_words = []
    for item in words_list:
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            s, e, t = item[0], item[1], item[2]
            converted_words.append([s, e, hinglish.devanagari_to_hinglish(str(t))])
        else:
            converted_words.append(item)

    return jsonify(ok=True, captions=converted_caps, words=converted_words)


@app.post("/api/sync_script")
def sync_script():
    """Takes a pre-written voiceover text script and auto-syncs with video duration."""
    d = request.get_json(force=True)
    text = (d.get("script") or "").strip()
    if not text:
        return err("Please provide script text", 400)

    # Auto-convert script to Hinglish if Devanagari present unless explicitly requested Devanagari Hindi
    req_lang = (d.get("language") or d.get("lang") or "").strip().lower()
    if req_lang in ("hinglish", "en-in", "hi-latn") or (req_lang != "hi" and hinglish.is_devanagari(text)):
        text = hinglish.devanagari_to_hinglish(text)
    try:
        name = safe_name(d.get("filename", ""))
    except Exception as e:
        return err(str(e), 404)
    meta = probe(WORK / name)
    total_dur = meta.get("duration", 15.0)

    raw_words = text.split()
    if not raw_words:
        return err("No words in script", 400)

    w_dur = max(0.2, total_dur / len(raw_words))
    timed_words = []
    for idx, w in enumerate(raw_words):
        s = round(idx * w_dur, 3)
        e = round(min(total_dur, (idx + 1) * w_dur), 3)
        timed_words.append((s, e, w))

    per = int(d.get("wordsPerCaption") or 3)
    keys = int(d.get("maxKeys") or 1)
    caps = stylelib.build_captions(timed_words, per=per, max_keys=keys)
    return jsonify(captions=caps, words=[[round(a, 3), round(b, 3), t] for a, b, t in timed_words],
                   language="Script Sync", engine="Manual Script AI", timing_quality="word")


if __name__ == "__main__":
    cleanup_old()
    ff = ffmpeg_path()
    if not ff:
        print("\nWARNING: FFmpeg was not found. Follow SETUP.md to install it.\n")
    else:
        print(f"FFmpeg active: {ff}")
    print("CaptionStudio Pro is running at:")
    print("  -> http://localhost:5000")
    print("  -> http://127.0.0.1:5000")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
