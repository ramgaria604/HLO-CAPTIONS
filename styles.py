"""Caption grouping, emphasis detection, style presets and the ASS caption builder."""
import copy
from functools import lru_cache
import json
import math
import os
import re

from pathlib import Path
from fonts_util import resolve, FONTS_DIR
import ink_layout
from fontTools.ttLib import TTFont



def find_font_file(role):
    if not isinstance(role, dict):
        role = {}
    font = (role.get("font") or "Poppins").replace(" ", "")
    weight = role.get("weight", 700 if role.get("bold") else 400)
    italic = bool(role.get("italic"))
    candidates = [
        f"{font}-{weight}{'-italic' if italic else ''}.ttf",
        f"{font}-{weight}.ttf",
        f"{font}-Regular.ttf" if weight == 400 else f"{font}-Bold.ttf",
        f"{font}.ttf",
    ]
    for c in candidates:
        p = FONTS_DIR / c
        if p.exists():
            return str(p)
    for p in FONTS_DIR.glob("*.ttf"):
        p_name = p.stem.lower().replace("-", "").replace(" ", "")
        if font.lower() in p_name and str(weight) in p_name:
            return str(p)
    for p in FONTS_DIR.glob("*.ttf"):
        if font.lower() in p.stem.lower().replace("-", "").replace(" ", ""):
            return str(p)
    return str(FONTS_DIR / "Poppins-700.ttf")


@lru_cache(maxsize=128)
def get_ass_font_info(font_file):
    """
    Returns (font_family_name, ratio) where font_family_name is nameID 1,
    which libass matches 100% against fonts/ without falling back to Arial.
    """
    try:
        tt = TTFont(str(font_file), lazy=True)
        upem = tt["head"].unitsPerEm
        ascent = tt["OS/2"].usWinAscent
        descent = tt["OS/2"].usWinDescent
        ratio = (ascent + descent) / upem
        font_name = None
        for rec in tt["name"].names:
            if rec.nameID == 1:
                font_name = rec.toUnicode()
                break
        if not font_name:
            font_name = Path(font_file).stem
        return font_name, ratio
    except Exception:
        return "Arial", 1.0

STOP = set("""a an the and or but if so to of in on at for from by with as is are was were be been being am i you he she it
we they me my your his her its our their this that these those there here do does did done have has had will would can could
should may might just very really also than then too not no yes oh um uh like get got gonna wanna about into over out up
down off again more most some any all each both few other such only own same what which who whom when where why how im ive
dont cant wont thats lets going""".split())


# ---------------------------------------------------------------- words & captions
def tokenize(text):
    """'So *Tonight* is' -> [{'t':'So','key':False}, {'t':'Tonight','key':True}, ...]"""
    out, in_key = [], False
    for tok in str(text).split():
        starts, ends = tok.startswith("*"), tok.endswith("*") and len(tok) > 1
        if starts:
            in_key = True
        clean = tok.strip("*")
        if clean:
            out.append({"t": clean, "key": in_key})
        if ends:
            in_key = False
    return out


def _score(word):
    w = re.sub(r"[^\w']", "", word, flags=re.UNICODE)
    if not w or w.lower() in STOP:
        return 0
    s = len(w)
    if any(c.isdigit() for c in w):
        s += 4
    if word.endswith(("!", "?")):
        s += 1
    return s


def pick_keys(tokens, max_keys=1):
    scored = sorted(((_score(t["t"]), i) for i, t in enumerate(tokens)), key=lambda x: (-x[0], x[1]))
    keys = {i for sc, i in scored[:max_keys] if sc >= 4}
    return keys


def build_captions(words, per=3, max_keys=1, max_gap=0.85, max_len=5.0):
    """Group timed words into plain-text captions with seamless gap-closing and no misplaced words."""
    caps, cur = [], []

    # ──────────────────────────────────────────────────────────────
    # 1. Normalize & validate raw word timestamps (preserve true durations)
    # ──────────────────────────────────────────────────────────────
    raw_words = []
    for w in words:
        ws = float(w[0])
        we = float(w[1])
        wt = str(w[2]).strip()
        if not wt:
            continue
        # Ensure minimum duration of 0.1s
        if we <= ws:
            we = ws + 0.1
        raw_words.append([ws, we, wt])

    if not raw_words:
        return []

    # ──────────────────────────────────────────────────────────────
    # 2. Resolve overlaps intelligently (preserve long words, prevent collision)
    #    Strategy: if word[i] overlaps word[i+1], shrink word[i] end to word[i+1] start
    #    But never shrink below 0.1s. If still overlapping, shift word[i+1] start.
    # ──────────────────────────────────────────────────────────────
    for i in range(len(raw_words) - 1):
        curr = raw_words[i]
        next_w = raw_words[i + 1]
        if curr[1] > next_w[0]:  # overlap detected
            overlap = curr[1] - next_w[0]
            # Try to shrink current word's end
            new_end = max(curr[0] + 0.1, next_w[0])
            if new_end < curr[1]:
                curr[1] = round(new_end, 3)
            else:
                # Current word too short to shrink; shift next word start instead
                next_w[0] = round(curr[1], 3)
                # Ensure next word has minimum duration
                if next_w[1] <= next_w[0]:
                    next_w[1] = next_w[0] + 0.1

    # ──────────────────────────────────────────────────────────────
    # 3. Filter immediate duplicate stutters (e.g. "tum tum", "the the")
    #    Merge identical words within 1.0s window
    # ──────────────────────────────────────────────────────────────
    clean_words = []
    for w in raw_words:
        wt = w[2]
        if clean_words:
            prev_wt = clean_words[-1][2]
            if wt.lower() == prev_wt.lower() and (w[0] - clean_words[-1][1]) <= 1.0:
                # Merge: extend previous word's end to cover both
                clean_words[-1][1] = max(clean_words[-1][1], w[1])
                continue
        clean_words.append(w)

    # ──────────────────────────────────────────────────────────────
    # 4. Final safety: ensure strictly increasing, non-overlapping times
    # ──────────────────────────────────────────────────────────────
    for i in range(len(clean_words) - 1):
        if clean_words[i][1] > clean_words[i + 1][0]:
            # Hard boundary: current ends exactly when next starts
            clean_words[i][1] = round(clean_words[i + 1][0], 3)
            if clean_words[i][1] <= clean_words[i][0]:
                clean_words[i][1] = clean_words[i][0] + 0.1

    def flush():
        if not cur:
            return
        toks = [{"t": str(w[2]).replace("*", ""), "key": False} for w in cur]
        if toks:
            toks[-1]["key"] = True
        for i in pick_keys(toks, max_keys):
            toks[i]["key"] = True
        text = " ".join(t["t"] for t in toks)
        caption_words = [{"t": token["t"], "word": token["t"], "key": token["key"],
                          "start": round(word[0], 2), "s": round(word[0], 2),
                          "end": round(word[1], 2), "e": round(word[1], 2)}
                         for word, token in zip(cur, toks) if token["t"]]

        caps.append({"id": len(caps) + 1, "start": round(cur[0][0], 2), "end": round(cur[-1][1], 2),
                     "text": text, "words": caption_words,
                     "wt": [[round(w[0], 2), round(w[1], 2)] for w in cur]})

    for w in clean_words:
        if cur:
            gap = w[0] - cur[-1][1]
            if len(cur) >= per or gap > max_gap or (w[1] - cur[0][0]) > max_len:
                flush()
                cur = []
        cur.append(w)
        if re.search(r"[.!?।]$", w[2]):
            flush()
            cur = []
    flush()

    # Enforce non-overlapping boundaries so no caption can EVER swallow or delete the next caption!
    for i in range(len(caps) - 1):
        if caps[i]["end"] > caps[i + 1]["start"]:
            caps[i]["end"] = caps[i + 1]["start"]
        else:
            inter_gap = caps[i + 1]["start"] - caps[i]["end"]
            if 0 < inter_gap <= 0.85:
                caps[i]["end"] = caps[i + 1]["start"]

    return caps


def clean_captions_data(captions, remove_fillers=True, remove_repeats=True, close_gaps=True):
    """Deep clean filler sounds (uh, um), repeated words, and close timing gaps."""
    FILLERS = {
        "uh", "um", "umm", "uhh", "er", "ah", "ahh", "hmm", "haan", "haa",
        "achha", "accha", "[music]", "[applause]", "(laughter)", "[laughter]"
    }
    raw_words = []
    for cap in captions:
        supplied = cap.get("words")
        if supplied and isinstance(supplied, list):
            for w in supplied:
                text = str(w.get("word", w.get("t", ""))).strip()
                if text:
                    s = float(w.get("start", w.get("s", cap.get("start", 0))))
                    e = float(w.get("end", w.get("e", cap.get("end", s))))
                    raw_words.append((s, e, text))
        else:
            txt = str(cap.get("text", "")).strip()
            if txt:
                toks = txt.split()
                s = float(cap.get("start", 0))
                e = float(cap.get("end", s + 1.0))
                dur = max(0.1, (e - s) / max(1, len(toks)))
                for idx, t in enumerate(toks):
                    raw_words.append((s + idx * dur, s + (idx + 1) * dur, t))

    fillers_count = 0
    repeats_count = 0
    gaps_count = 0

    cleaned_words = []
    for w in raw_words:
        clean_tok = re.sub(r"[^\w\s]", "", w[2].lower()).strip()
        if remove_fillers and clean_tok in FILLERS:
            fillers_count += 1
            continue

        if remove_repeats and cleaned_words:
            prev_tok = re.sub(r"[^\w\s]", "", cleaned_words[-1][2].lower()).strip()
            if clean_tok and clean_tok == prev_tok and (w[0] - cleaned_words[-1][1]) <= 1.0:
                repeats_count += 1
                cleaned_words[-1] = (cleaned_words[-1][0], max(cleaned_words[-1][1], w[1]), cleaned_words[-1][2])
                continue

        cleaned_words.append(w)

    if not cleaned_words:
        return captions, fillers_count, repeats_count, gaps_count

    # Build balanced captions with clean phrasing
    new_caps = build_captions(cleaned_words, per=3, max_keys=1)
    gaps_count = max(0, len(new_caps) - 1)

    return new_caps, fillers_count, repeats_count, gaps_count


def caption_words(cap):
    """Words of a caption with start/end times. Uses real timings when the word count still matches."""
    supplied = cap.get("words")
    if isinstance(supplied, list) and supplied and all(isinstance(item, dict) for item in supplied):
        out = []
        for item in supplied:
            text = str(item.get("t") or item.get("word") or item.get("text") or "").replace("*", "")
            if not text:
                continue
            start = float(item.get("s", item.get("start", cap.get("start", 0))))
            end = float(item.get("e", item.get("end", cap.get("end", start))))
            out.append({"t": text, "key": bool(item.get("key")), "s": start, "e": end})
        if out:
            return out
    toks = tokenize(cap.get("text", ""))
    if not toks:
        return []
    s, e = float(cap["start"]), float(cap["end"])
    wt = cap.get("wt")
    if wt and len(wt) == len(toks):
        for t, (a, b) in zip(toks, wt):
            t["s"], t["e"] = float(a), float(b)
    else:
        weights = [len(t["t"]) + 1 for t in toks]
        total, pos = sum(weights), s
        for t, wgt in zip(toks, weights):
            d = (e - s) * wgt / total
            t["s"], t["e"] = pos, pos + d
            pos += d
    return toks


# ---------------------------------------------------------------- presets
def role(font, fallback, size, color, **kw):
    r = {"font": font, "fallback": fallback, "size": size, "color": color, "outline": 0.0,
         "outlineColor": "#000000", "glow": "#FFFFFF", "glowSize": 0.0, "shadow": 0.0,
         "shadowColor": "#000000", "italic": False, "bold": False, "upper": False}
    r.update(kw)
    return r


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except (ValueError, TypeError):
        return default

def _resolve_glow(role_dict, default_color="#FFFFFF"):
    glow_col = role_dict.get("glowColor") or (role_dict.get("glow") if isinstance(role_dict.get("glow"), str) and ("#" in str(role_dict.get("glow")) or "rgb" in str(role_dict.get("glow")).lower()) else default_color)
    raw_size = role_dict.get("glowSize") if role_dict.get("glowSize") is not None else (role_dict.get("glow", 0) if not isinstance(role_dict.get("glow"), str) or not ("#" in str(role_dict.get("glow")) or "rgb" in str(role_dict.get("glow")).lower()) else 0)
    if str(glow_col).lower() in ("#000000", "#000", "#050505", "#111111"):
        glow_size = 0.0
    else:
        glow_size = round(_safe_float(raw_size, 0) / 100.0, 3)
    return str(glow_col), glow_size

def load_presets():
    """Load the official caption preset pack from static/presets51.json."""
    json_path = os.path.join(os.path.dirname(__file__), "static", "presets51.json")
    if not os.path.exists(json_path):
        return []
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for pid, p in data.items():
        big = p.get("big") or {}
        small = p.get("small") or big
        fill_colors = (big.get("fill") or {}).get("colors", ["#FFFFFF"])
        if isinstance(fill_colors, str):
            fill_colors = fill_colors.split()
        small_fill = (small.get("fill") or {}).get("colors", ["#FFFFFF"])
        if isinstance(small_fill, str):
            small_fill = small_fill.split()

        hl_color = p.get("highlightColor") or (p.get("highlight") or {}).get("color")
        key_color = fill_colors[0] if (fill_colors and fill_colors[0].upper() not in ("#FFFFFF", "#FFF")) else (hl_color or (fill_colors[0] if fill_colors else "#FFE600"))

        key_role = role(
            font=big.get("font", "Montserrat"),
            fallback=big.get("fallback", "Arial"),
            size=big.get("size", 0.12),
            color=key_color,
            bold=big.get("weight", 800) >= 700,
            italic=bool(big.get("italic", False)),
            upper=bool(big.get("upper", False)),
            shadow=(big.get("shadow") or {}).get("dy", 0.0),
            shadowColor=(big.get("shadow") or {}).get("color", "#000000"),
            glow=(big.get("glow") or {}).get("color", "#FFFFFF"),
            glowSize=(big.get("glow") or {}).get("blur", 0.0),
            outline=(big.get("stroke") or {}).get("w", 0.0),
            outlineColor=(big.get("stroke") or {}).get("color", "#000000"),
            keyGradient=f"linear-gradient({(big.get('fill') or {}).get('angle', 90)}deg, {', '.join(fill_colors)})" if len(fill_colors) > 1 else None,
            extrude=big.get("extrude"),
            track=big.get("track", 0),
        )

        filler_role = role(
            font=small.get("font", "Inter"),
            fallback=small.get("fallback", "Arial"),
            size=small.get("size", 0.06),
            color=small_fill[0] if small_fill else "#FFFFFF",
            bold=small.get("weight", 400) >= 700,
            italic=bool(small.get("italic", False)),
            upper=bool(small.get("upper", False)),
            shadow=(small.get("shadow") or {}).get("dy", 0.0),
            shadowColor=(small.get("shadow") or {}).get("color", "#000000"),
            glow=(small.get("glow") or {}).get("color", "#FFFFFF"),
            glowSize=(small.get("glow") or {}).get("blur", 0.0),
            outline=(small.get("stroke") or {}).get("w", 0.0),
            outlineColor=(small.get("stroke") or {}).get("color", "#000000"),
            textGradient=f"linear-gradient({(small.get('fill') or {}).get('angle', 90)}deg, {', '.join(small_fill)})" if len(small_fill) > 1 else None,
            extrude=small.get("extrude"),
            track=small.get("track", 0),
        )

        preset_item = {
            "id": p.get("id", pid),
            "name": p.get("name", pid),
            "category": p.get("category", "colourful"),
            "layout": p.get("layout", "line"),
            "animation": p.get("anim", "pop"),
            "wordsPerCaption": int(p.get("wordsPerCaption", 3)),
            "maxKeys": int(p.get("keyWords", 0)),
            "position": float(p.get("pos", 0.78)),
            "opacity": float(p.get("opacity", 0.90)),
            "highlightColor": p.get("highlightColor", fill_colors[0] if fill_colors else "#FFE600"),
            "gap": float(p.get("gap", 0.12)),
            "behind": p.get("behind", "none"),
            "behindPerson": bool(p.get("behindPerson") or p.get("behind") in ("first", "all")),
            "depthAccent": bool(p.get("depthAccent", False)),
            "depthAccentSize": float(p.get("depthAccentSize", 0.22)),
            "depthAccentY": float(p.get("depthAccentY", 0.41)),
            "subtitlePosition": float(p.get("subtitlePosition", 0.76)),
            "subtitleSize": float(p.get("subtitleSize", 0.058)),
            "blend": p.get("blend"),
            "blendMode": p.get("blend", p.get("blendMode")),
            "fx": p.get("fx"),
            "tagline": p.get("tagline", ""),
            "previewWord": p.get("previewWord", ""),
            "pill": p.get("pill"),
            "key": key_role,
            "filler": filler_role,
            "big": big,
            "small": small,
        }
        if p.get("badge"):
            preset_item["badge"] = p["badge"]
            preset_item["badgeTextColor"] = p.get("badgeTextColor", "#111111")
        if p.get("highlight"):
            preset_item["highlight"] = p["highlight"]
        if p.get("echoOffsetEm"):
            preset_item["echoOffsetEm"] = p["echoOffsetEm"]
        if p.get("tilt"):
            preset_item["tilt"] = p["tilt"]
        out.append(preset_item)

    # Load the supplied Special Presets pack.
    special_json = os.path.join(os.path.dirname(__file__), "static", "special_presets", "special_presets.json")
    if os.path.exists(special_json):
        try:
            with open(special_json, "r", encoding="utf-8") as sf:
                special_data = json.load(sf)
            for p in special_data:
                roles = p.get("roles", {})
                accent = roles.get("accent", {})
                base = roles.get("base", {})
                fill = accent.get("fill", {})
                raw_colors = fill.get("colors")
                if not raw_colors:
                    if fill.get("type") == "holo":
                        colors = ["#FF5EDF", "#5EFFD2", "#5EFFB1", "#5EC8FF", "#B65EFF"]
                    else:
                        colors = [accent.get("color") or "#FFFFFF"]
                else:
                    colors = list(raw_colors)
                
                grad = None
                if len(colors) > 1:
                    ang = fill.get("angle", 90)
                    col_str = ", ".join(colors)
                    grad = f"linear-gradient({ang}deg, {col_str})"
                
                base_color = base.get("color") or "#FFFFFF"
                accent_color = colors[0] if colors else (accent.get("color") or "#FFFFFF")
                acc_glow_col, acc_glow_sz = _resolve_glow(accent, "#FFFFFF")
                base_glow_col, base_glow_sz = _resolve_glow(base, "#000000")

                special_item = {
                    "id": p["id"].replace("duo_", "special_"),
                    "name": p["name"].replace("Duo ·", "Sequence ·"),
                    "category": "special",
                    "mode": p.get("mode", "emphasis"),
                    "layout": p.get("layout", "stack"),
                    "animation": accent.get("enter", "slide-up"),
                    "wordsPerCaption": int(p.get("wordsPerPage", 3)),
                    "maxKeys": 1,
                    "position": float(p.get("posY", 0.52)),
                    "posX": float(p.get("posX", 0.5)),
                    "posY": float(p.get("posY", 0.52)),
                    "inkGap": float(p.get("inkGap", 0.03)),
                    "uppercase": bool(p.get("uppercase", False)),
                    "posCycle": p.get("posCycle"),
                    "behindPerson": accent.get("layer") == "behind",
                    "depthAccent": accent.get("layer") == "behind",
                    "depthAccentSize": max(0.12, min(0.34, float(accent.get("size", 190)) / 1080.0)),
                    "depthAccentY": 0.28 if (accent.get("layer") == "behind" or "(behind)" in str(p.get("name", "")).lower()) else float((p.get("posCycle") or [p.get("posY", 0.2)])[0]),
                    "subtitlePosition": 0.70 if (accent.get("layer") == "behind" or "(behind)" in str(p.get("name", "")).lower()) else max(0.64, min(0.82, float(p.get("posY", 0.2)) + 0.48)),
                    "subtitleSize": max(0.04, min(0.08, float(base.get("size", 62)) / 1080.0)),
                    "lineGap": p.get("lineGap", 0.86),
                    "keyRule": p.get("keyRule", "last"),
                    "enter": accent.get("enter", "slide-up"),
                    "baseEnter": base.get("enter", "slide-left"),
                    "fill": fill,
                    "roles": roles,
                    "isSpecial": True,
                    "key": {
                        "font": accent.get("font", "Montserrat"),
                        "size": round(accent.get("size", 160) / 1080.0, 3),
                        "color": accent_color,
                        "bold": bool(accent.get("bold", True)),
                        "italic": bool(accent.get("italic", False)),
                        "shadow": round(accent.get("shadow", 0) / 100.0, 3),
                        "shadowColor": accent.get("shadowColor", "#000000"),
                        "glow": acc_glow_col,
                        "glowSize": acc_glow_sz,
                        "outline": round(accent.get("outline", 0) / 1080.0, 3),
                        "outlineColor": accent.get("outlineColor", "#000000"),
                        "track": accent.get("track", 0),
                        "upper": bool(accent.get("upper", False)),
                        "keyGradient": grad
                    },
                    "filler": {
                        "font": base.get("font", "Poppins"),
                        "size": round(base.get("size", 62) / 1080.0, 3),
                        "color": base_color,
                        "bold": bool(base.get("bold", True)),
                        "italic": bool(base.get("italic", False)),
                        "shadow": round(base.get("shadow", 0) / 100.0, 3),
                        "shadowColor": base.get("shadowColor", "#000000"),
                        "glow": base.get("glowColor", "#000000"),
                        "glowSize": (0.0 if base.get("glowColor", "#000000").lower() in ("#000000", "#000", "#050505", "#111111")
                                     else round(base.get("glow", 0) / 100.0, 3)),
                        "outline": round(base.get("outline", 0) / 1080.0, 3),
                        "outlineColor": base.get("outlineColor", "#000000"),
                        "track": base.get("track", 0),
                        "upper": bool(base.get("upper", False))
                    },
                    "big": {"font": accent.get("font", "Montserrat"), "weight": accent.get("weight", 900), "size": round(accent.get("size", 160) / 1080.0, 3), "fill": fill},
                    "small": {"font": base.get("font", "Poppins"), "weight": base.get("weight", 700), "size": round(base.get("size", 62) / 1080.0, 3), "fill": {"colors": [base_color]}}
                }
                if roles.get("accent2"):
                    alt = roles["accent2"]
                    alt_fill = alt.get("fill", {})
                    alt_colors = alt_fill.get("colors") or [alt.get("color", "#FFFFFF")]
                    alt_grad = None
                    if len(alt_colors) > 1:
                        alt_grad = f"linear-gradient({alt_fill.get('angle', 90)}deg, {', '.join(alt_colors)})"
                    special_item["accent2"] = {
                        "font": alt.get("font", accent.get("font", "Montserrat")),
                        "size": round(alt.get("size", accent.get("size", 190)) / 1080.0, 3),
                        "color": alt_colors[0], "bold": bool(alt.get("bold", True)),
                        "italic": bool(alt.get("italic", False)),
                        "shadow": round(alt.get("shadow", 0) / 100.0, 3),
                        "shadowColor": alt.get("shadowColor", "#000000"),
                        "glow": alt.get("glowColor", "#FFFFFF"),
                        "glowSize": (0.0 if alt.get("glowColor", "#FFFFFF").lower() in ("#000000", "#000", "#050505", "#111111")
                                     else round(alt.get("glow", 0) / 100.0, 3)),
                        "outline": round(alt.get("outline", 0) / 1080.0, 3),
                        "outlineColor": alt.get("outlineColor", "#000000"),
                        "keyGradient": alt_grad,
                    }
                if roles.get("active"):
                    active = roles["active"]
                    active_fill = active.get("fill", {})
                    active_colors = active_fill.get("colors") or [active.get("color", "#FFFFFF")]
                    active_grad = None
                    if len(active_colors) > 1:
                        active_grad = f"linear-gradient({active_fill.get('angle', 90)}deg, {', '.join(active_colors)})"
                    special_item["activeRole"] = {
                        "font": active.get("font", base.get("font", "Montserrat")),
                        "size": round(active.get("size", 84) / 1080.0, 3),
                        "color": active_colors[0], "bold": bool(active.get("bold", True)),
                        "italic": bool(active.get("italic", False)),
                        "shadow": round(active.get("shadow", 0) / 100.0, 3),
                        "shadowColor": active.get("shadowColor", "#000000"),
                        "glow": active.get("glowColor", "#FFFFFF"),
                        "glowSize": (0.0 if active.get("glowColor", "#FFFFFF").lower() in ("#000000", "#000", "#050505", "#111111")
                                     else round(active.get("glow", 0) / 100.0, 3)),
                        "outline": round(active.get("outline", 0) / 1080.0, 3),
                        "outlineColor": active.get("outlineColor", "#000000"),
                        "track": active.get("track", 0),
                        "upper": bool(active.get("upper", False)),
                        "keyGradient": active_grad,
                    }
                if p.get("heroPalette"):
                    special_item["heroPalette"] = p["heroPalette"]
                out.append(special_item)
        except Exception as se:
            print("Warning: could not load special_presets.json:", se)

    # Load 31 Duo Presets Pack
    duo_json = os.path.join(os.path.dirname(__file__), "static", "duo_presets", "duo_presets.json")
    if os.path.exists(duo_json):
        try:
            with open(duo_json, "r", encoding="utf-8") as df:
                duo_data = json.load(df)
            for p in duo_data:
                roles = p.get("roles", {})
                accent = roles.get("accent", {})
                base = roles.get("base", {})
                fill = accent.get("fill", {})
                raw_colors = fill.get("colors")
                if not raw_colors:
                    if fill.get("type") == "holo":
                        colors = ["#FF5EDF", "#FFE45E", "#5EFFB1", "#5EC8FF", "#B65EFF"]
                    else:
                        colors = [accent.get("color") or "#FFFFFF"]
                else:
                    colors = list(raw_colors)
                
                grad = None
                if len(colors) > 1:
                    ang = fill.get("angle", 90)
                    col_str = ", ".join(colors)
                    grad = f"linear-gradient({ang}deg, {col_str})"
                
                base_color = base.get("color") or "#FFFFFF"
                accent_color = colors[0] if colors else (accent.get("color") or "#FFFFFF")
                preset_y = max(0.20, min(0.82, float(p.get("posY", 0.52))))
                subtitle_gap = max(0.055, min(0.09, (float(accent.get("size", 160)) + float(base.get("size", 62))) * 0.35 / 1920.0 + 0.01))
                is_behind = bool(
                    accent.get("layer") == "behind" or
                    "(behind)" in str(p.get("name", "")).lower()
                )
                accent_sz = _safe_float(accent.get("size", 230), 230)
                base_sz = _safe_float(base.get("size", 62), 62)
                font_span = (accent_sz + base_sz) * 0.5 / 1920.0 + 0.008
                top_y = round(0.18 - font_span, 3)
                acc_glow_col, acc_glow_sz = _resolve_glow(accent, "#FFFFFF")
                base_glow_col, base_glow_sz = _resolve_glow(base, "#FFFFFF")

                duo_item = {
                    "id": p["id"],
                    "name": p["name"],
                    "category": p.get("category", "duo"),
                    "mode": p.get("mode", "emphasis"),
                    "layout": p.get("layout", "stack"),
                    "animation": accent.get("enter", "slide-up"),
                    "wordsPerCaption": int(p.get("wordsPerPage", 3)),
                    "maxKeys": int(p.get("maxKeys", 1)),
                    "position": (float(p.get("position", 0.18)) if is_behind
                                  else max(0.70, min(0.82, float(p.get("position", 0.72)) if float(p.get("position", 0.72)) >= 0.60 else float(p.get("posY", 0.2)) + 0.52))),
                    "posCycle": None if is_behind else p.get("posCycle"),
                    "behindPerson": is_behind,
                    "depthAccent": is_behind,
                    "dualPlaneHero": False,
                    "depthAccentSize": round(_safe_float(p.get("depthAccentSize") or accent.get("size", 230)) / 1080.0, 3) if _safe_float(accent.get("size", 230)) > 1.0 else round(_safe_float(p.get("depthAccentSize") or accent.get("size", 0.088), 0.088), 3),
                    "topY": float(p.get("topY", top_y if is_behind else 0.10)),
                    "depthAccentY": float(p.get("depthAccentY", 0.18 if is_behind else preset_y)),
                    "subtitlePosition": float(p.get("subtitlePosition", 0.74 if is_behind else max(0.68, min(0.90, float(p.get("subtitleY", preset_y + subtitle_gap)))))),
                    "subtitleSize": round(_safe_float(p.get("subtitleSize") or base.get("size", 62)) / 1080.0, 3) if _safe_float(base.get("size", 62)) > 1.0 else round(_safe_float(p.get("subtitleSize") or base.get("size", 0.044), 0.044), 3),
                    "blend": p.get("blend", "screen"),
                    "blendMode": p.get("blend", "screen"),
                    "highlightColor": accent_color,
                    "isSpecial": True,
                    "isDuo": True,
                    "estateVariant": p.get("estateVariant"),
                    "wordGap": float(p.get("wordGap", 0.08)),
                    "roles": roles,
                    "previewWord": p.get("previewWord") or p.get("name", "").replace("Duo ·", "").strip().upper()[:16],
                    "badge": p.get("badge") or "DUO ⚡",
                    "key": {
                        "font": accent.get("font", "Montserrat"),
                        "size": round(_safe_float(accent.get("size", 160)) / 1080.0, 3) if _safe_float(accent.get("size", 160)) > 1.0 else round(_safe_float(accent.get("size", 0.088), 0.088), 3),
                        "color": accent_color,
                        "bold": bool(accent.get("bold", True)),
                        "italic": bool(accent.get("italic", False)),
                        "shadow": round(accent.get("shadow", 0) / 100.0, 3),
                        "shadowColor": accent.get("shadowColor", "#000000"),
                        "glow": accent.get("glowColor", "#FFFFFF"),
                        "glowSize": (0.0 if accent.get("glowColor", "#FFFFFF").lower() in ("#000000", "#000", "#050505", "#111111")
                                     else round(accent.get("glow", 0) / 100.0, 3)),
                        "outline": round(accent.get("outline", 0) / 1080.0, 3),
                        "outlineColor": accent.get("outlineColor", "#000000"),
                        "keyGradient": grad,
                        "upper": bool(accent.get("upper", True)),
                        "track": accent.get("track", 0),
                    },
                    "filler": {
                        "font": base.get("font", "Poppins"),
                        "size": round(_safe_float(base.get("size", 62)) / 1080.0, 3) if _safe_float(base.get("size", 62)) > 1.0 else round(_safe_float(base.get("size", 0.044), 0.044), 3),
                        "color": base_color,
                        "bold": bool(base.get("bold", True)),
                        "italic": bool(base.get("italic", False)),
                        "shadow": round(base.get("shadow", 0) / 100.0, 3),
                        "shadowColor": base.get("shadowColor", "#000000"),
                        "glow": base_glow_col,
                        "glowSize": base_glow_sz,
                        "outline": round(base.get("outline", 0) / 1080.0, 3),
                        "outlineColor": base.get("outlineColor", "#000000"),
                        "track": base.get("track", 0),
                        "upper": bool(base.get("upper", False))
                    },
                    "big": {"font": accent.get("font", "Montserrat"), "weight": accent.get("weight", 900), "size": round(accent.get("size", 160) / 1080.0, 3) if float(accent.get("size", 160)) > 1.0 else round(float(accent.get("size", 0.088)), 3), "fill": fill},
                    "small": {"font": base.get("font", "Poppins"), "weight": base.get("weight", 700), "size": round(base.get("size", 62) / 1080.0, 3) if float(base.get("size", 62)) > 1.0 else round(float(base.get("size", 0.044)), 3), "fill": {"colors": [base_color]}}
                }
                for _flag in (
                    "dubaiLuxuryStack", "crazySunsetStack", "prismGlassDepth",
                    "kineticCollage", "obsidianGoldCouture", "auroraSpatialDepth",
                    "cobaltArchive", "celestialMonolith", "adaptiveEstateFlex",
                    "chromeLiquid", "tornZine", "acidVoltTicker",
                    "porcelainRibbon", "holoAuraPill", "analogFilmStrip",
                    "wordRiseCascade", "velvetSpotlight", "prismTileKinetic",
                    "editorialZineDynamic",
                ):
                    if p.get(_flag):
                        duo_item[_flag] = True
                if p.get("pill") is not None:
                    duo_item["pill"] = p["pill"]
                if p.get("inkGap") is not None:
                    duo_item["inkGap"] = float(p["inkGap"])
                if p.get("leading") is not None:
                    duo_item["leading"] = float(p["leading"])
                if p.get("fontScale") is not None:
                    duo_item["fontScale"] = float(p["fontScale"])
                if p.get("posY") is not None:
                    duo_item["posY"] = float(p["posY"])
                if p.get("posX") is not None:
                    duo_item["posX"] = float(p["posX"])
                if p.get("outlineMode") is not None:
                    duo_item["outlineMode"] = p["outlineMode"]
                if roles.get("accent2"):
                    alt = roles["accent2"]
                    alt_fill = alt.get("fill", {})
                    alt_colors = alt_fill.get("colors") or [alt.get("color", "#FFFFFF")]
                    alt_grad = None
                    if len(alt_colors) > 1:
                        alt_grad = f"linear-gradient({alt_fill.get('angle', 90)}deg, {', '.join(alt_colors)})"
                    duo_item["accent2"] = {
                        "font": alt.get("font", accent.get("font", "Montserrat")),
                        "size": round(alt.get("size", accent.get("size", 190)) / 1080.0, 3) if float(alt.get("size", accent.get("size", 190))) > 1.0 else round(float(alt.get("size", 0.096)), 3),
                        "color": alt_colors[0], "bold": bool(alt.get("bold", True)),
                        "italic": bool(alt.get("italic", False)),
                        "upper": bool(alt.get("upper", False)),
                        "lower": bool(alt.get("lower", False)),
                        "shadow": round(alt.get("shadow", 0) / 100.0, 3),
                        "shadowColor": alt.get("shadowColor", "#000000"),
                        "glow": alt.get("glowColor", "#FFFFFF"),
                        "glowSize": (0.0 if alt.get("glowColor", "#FFFFFF").lower() in ("#000000", "#000", "#050505", "#111111")
                                     else round(alt.get("glow", 0) / 100.0, 3)),
                        "outline": round(alt.get("outline", 0) / 1080.0, 3),
                        "outlineColor": alt.get("outlineColor", "#000000"),
                        "keyGradient": alt_grad,
                    }
                if p.get("heroPalette"):
                    duo_item["heroPalette"] = p["heroPalette"]
                if p.get("depthAccentY") is not None:
                    duo_item["depthAccentY"] = float(p["depthAccentY"])
                if p.get("topY") is not None:
                    duo_item["topY"] = float(p["topY"])
                if p.get("subtitlePosition") is not None:
                    duo_item["subtitlePosition"] = float(p["subtitlePosition"])
                if p.get("textCase") is not None:
                    duo_item["textCase"] = p["textCase"]
                if p.get("uppercase") is not None:
                    duo_item["uppercase"] = bool(p["uppercase"])
                if p.get("noItalic") is not None:
                    duo_item["noItalic"] = bool(p["noItalic"])
                if p.get("allowItalicCycle") is not None:
                    duo_item["allowItalicCycle"] = bool(p["allowItalicCycle"])
                out.append(duo_item)
        except Exception as de:
            print("Warning: could not load duo_presets.json:", de)

    # Divine Sufi Calligraphy & Behind-Person Glitter Depth Preset
    sufi_item = {
        "id": "sufi_divine_depth",
        "name": "Divine Sufi Calligraphy 🌙",
        "category": "behind",
        "mode": "emphasis",
        "layout": "stack",
        "animation": "pop",
        "wordsPerCaption": 2,
        "maxKeys": 1,
        "position": 0.52,
        "behindPerson": True,
        "depthAccent": True,
        "sufiDivineDepth": True,
        "highlightColor": "#FFF8EE",
        "textColor": "#FFF8EE",
        "baseColor": "#F5EBD7",
        "fontFamily": "Amita",
        "fontScale": 1.15,
        "previewWord": "छल्ले Chhalle",
        "badge": "👑 SUFI DEPTH",
        "roles": {
            "accent": {
                "font": "Amita",
                "color": "#FFF8EE",
                "layer": "behind",
                "bold": True,
                "shadow": 0.08,
                "shadowColor": "#000000"
            },
            "body": {
                "font": "Amita",
                "color": "#FFF8EE",
                "layer": "behind",
                "bold": True,
                "shadow": 0.08,
                "shadowColor": "#000000"
            }
        },
        "key": {
            "font": "Amita",
            "size": 0.14,
            "color": "#FFF8EE",
            "bold": True,
            "italic": False,
            "shadow": 0.08,
            "shadowColor": "#000000",
            "glow": "#FFF8EE",
            "glowSize": 0.04
        },
        "filler": {
            "font": "Amita",
            "size": 0.08,
            "color": "#FFF8EE",
            "bold": True,
            "italic": False,
            "shadow": 0.08,
            "shadowColor": "#000000"
        }
    }
    out.insert(0, sufi_item)

    # Side-by-Side Head Framing & Depth Preset (Reference Video 1:1)
    side_by_side_item = {
        "id": "side_by_side_depth",
        "name": "Side-by-Side Head Framing ⚡",
        "category": "behind",
        "mode": "emphasis",
        "layout": "side_by_side",
        "animation": "pop",
        "wordsPerCaption": 3,
        "maxKeys": 1,
        "position": 0.46,
        "behindPerson": True,
        "depthAccent": True,
        "sideBySideDepth": True,
        "highlightColor": "#35D6FF",
        "textColor": "#FFFFFF",
        "baseColor": "#FFFFFF",
        "fontFamily": "Montserrat",
        "fontScale": 1.0,
        "depthAccentY": 0.23,
        "subtitlePosition": 0.46,
        "hollowRight": True,
        "previewWord": "BACHELORS DEGREE",
        "badge": "⚡ SIDE-BY-SIDE",
        "badgeTextColor": "#35D6FF",
        "roles": {
            "accent": {
                "font": "Montserrat",
                "color": "#35D6FF",
                "layer": "behind",
                "bold": True,
                "weight": 900,
                "shadow": 0.08,
                "shadowColor": "#000000"
            },
            "base": {
                "font": "Montserrat",
                "color": "#FFFFFF",
                "layer": "front",
                "bold": True,
                "weight": 700,
                "shadow": 0.06,
                "shadowColor": "#000000"
            }
        },
        "key": {
            "font": "Montserrat",
            "size": 0.13,
            "color": "#35D6FF",
            "bold": True,
            "weight": 900,
            "italic": False,
            "shadow": 0.08,
            "shadowColor": "#000000"
        },
        "filler": {
            "font": "Montserrat",
            "size": 0.05,
            "color": "#FFFFFF",
            "bold": True,
            "weight": 700,
            "italic": False,
            "shadow": 0.06,
            "shadowColor": "#000000"
        }
    }
    wealth_broll_item = {
        "id": "tpl_broll_wealth",
        "name": "⚡ Wealth & Impact (B-Roll + Stickers)",
        "category": "motion_broll",
        "badge": "MOTION ⚡",
        "layout": "above",
        "animation": "pop",
        "wordsPerCaption": 3,
        "maxKeys": 1,
        "position": 0.72,
        "highlightColor": "#FDE047",
        "baseColor": "#FFFFFF",
        "hasBrollMotion": True,
        "brollLayout": "above",
        "fontFamily": "Montserrat",
        "fontScale": 1.0,
        "key": {
            "font": "Montserrat",
            "size": 0.088,
            "color": "#FDE047",
            "bold": True,
            "weight": 900,
            "shadow": 0.08,
            "shadowColor": "#000000"
        },
        "filler": {
            "font": "Montserrat",
            "size": 0.055,
            "color": "#FFFFFF",
            "bold": True,
            "weight": 800,
            "shadow": 0.06,
            "shadowColor": "#000000"
        }
    }
    sky_kinetic_item = {
        "id": "sky_kinetic_duo",
        "name": "✨ Sky Kinetic Stack (Aesthetic Glow)",
        "category": "duo",
        "isDuo": True,
        "badge": "AESTHETIC ✨",
        "previewWord": "NEVER SETTLE",
        "layout": "sky_kinetic",
        "animation": "slide-left",
        "wordsPerCaption": 2,
        "maxKeys": 1,
        "position": 0.72,
        "highlightColor": "#38BDF8",
        "baseColor": "#FFFFFF",
        "hasSkyGlow": True,
        "fontFamily": "Syne",
        "fontScale": 1.08,
        "key": {
            "font": "Syne",
            "size": 0.088,
            "color": "#38BDF8",
            "bold": True,
            "weight": 900,
            "shadow": 0.12,
            "shadowColor": "rgba(56,189,248,0.75)"
        },
        "filler": {
            "font": "Syne",
            "size": 0.076,
            "color": "#FFFFFF",
            "bold": True,
            "weight": 800,
            "shadow": 0.06,
            "shadowColor": "rgba(0,0,0,0.85)"
        }
    }
    white_pill_item = {
        "id": "white_pill_karaoke",
        "name": "💊 White Capsule (Clinical Karaoke)",
        "category": "box",
        "badge": "CLINICAL 💊",
        "previewWord": "sunne mein dikkat",
        "layout": "white_pill",
        "animation": "pop",
        "wordsPerCaption": 4,
        "maxKeys": 1,
        "position": 0.70,
        "textCase": "lower",
        "highlightColor": "#000000",
        "baseColor": "#A8B0BA",
        "fontFamily": "Outfit",
        "fontScale": 1.0,
        "whitePillKaraoke": True,
        "key": {
            "font": "Outfit",
            "size": 0.054,
            "color": "#000000",
            "bold": True,
            "weight": 800,
            "shadow": 0,
            "shadowColor": "transparent"
        },
        "filler": {
            "font": "Outfit",
            "size": 0.054,
            "color": "#A8B0BA",
            "bold": False,
            "weight": 500,
            "shadow": 0,
            "shadowColor": "transparent"
        }
    }
    kold_cinematic_item = {
        "id": "kold_cinematic",
        "name": "🎬 Kold Cinematic (Editorial Serif + Sans)",
        "category": "aesthetic",
        "badge": "CINEMATIC 🎬",
        "previewWord": "THE BEST performing",
        "layout": "kold_cinematic",
        "animation": "pop",
        "wordsPerCaption": 3,
        "maxKeys": 1,
        "position": 0.62,
        "highlightColor": "#FFFFFF",
        "baseColor": "#FFFFFF",
        "fontFamily": "Playfair Display",
        "sansFontFamily": "Poppins",
        "fontScale": 1.05,
        "koldCinematic": True,
        "key": {
            "font": "Playfair Display",
            "size": 0.092,
            "color": "#FFFFFF",
            "bold": True,
            "italic": False,
            "weight": 700,
            "shadow": 0.12,
            "shadowColor": "rgba(0,0,0,0.85)"
        },
        "filler": {
            "font": "Poppins",
            "size": 0.065,
            "color": "#FFFFFF",
            "bold": True,
            "italic": False,
            "weight": 800,
            "shadow": 0.08,
            "shadowColor": "rgba(0,0,0,0.85)"
        }
    }
    couture_signature_item = {
        "id": "couture_signature",
        "name": "✒️ Couture Calligraphy (Serif + Gold Script)",
        "category": "aesthetic",
        "badge": "LUXURY ✒️",
        "previewWord": "TALENT never could",
        "layout": "couture_signature",
        "animation": "fade",
        "wordsPerCaption": 4,
        "maxKeys": 1,
        "position": 0.64,
        "highlightColor": "#F5D799",
        "baseColor": "#FAF7F2",
        "fontFamily": "Bodoni Moda",
        "serifFontFamily": "Bodoni Moda",
        "scriptFontFamily": "Great Vibes",
        "sansFontFamily": "Poppins",
        "fontScale": 1.04,
        "coutureSignature": True,
        "key": {
            "font": "Great Vibes",
            "size": 0.095,
            "color": "#F5D799",
            "bold": False,
            "italic": False,
            "weight": 400,
            "shadow": 0.10,
            "shadowColor": "rgba(0,0,0,0.88)"
        },
        "filler": {
            "font": "Bodoni Moda",
            "size": 0.072,
            "color": "#FAF7F2",
            "bold": True,
            "italic": False,
            "weight": 700,
            "shadow": 0.08,
            "shadowColor": "rgba(0,0,0,0.88)"
        }
    }
    molten_brush_item = {
        "id": "molten_brush_italic",
        "name": "🖌️ Molten Brush Italic (Sans + Gold Stroke)",
        "category": "aesthetic",
        "badge": "EDITORIAL 🖌️",
        "previewWord": "BUILT DIFFERENT",
        "layout": "molten_brush_italic",
        "animation": "fade",
        "wordsPerCaption": 4,
        "maxKeys": 1,
        "position": 0.65,
        "highlightColor": "#F5CE67",
        "baseColor": "#FAF8F2",
        "fontFamily": "Playfair Display",
        "sansFontFamily": "Montserrat",
        "fontScale": 1.04,
        "moltenBrushItalic": True,
        "key": {
            "font": "Playfair Display",
            "size": 0.086,
            "color": "#F5CE67",
            "bold": True,
            "italic": True,
            "weight": 700,
            "shadow": 0.10,
            "shadowColor": "rgba(0,0,0,0.88)"
        },
        "filler": {
            "font": "Montserrat",
            "size": 0.068,
            "color": "#FAF8F2",
            "bold": True,
            "italic": False,
            "weight": 900,
            "shadow": 0.08,
            "shadowColor": "rgba(0,0,0,0.88)"
        }
    }
    directors_cut_item = {
        "id": "directors_cut_oval",
        "name": "⭕ Director's Cut (Golden Oval Pen Loop)",
        "category": "aesthetic",
        "badge": "DIRECTOR ⭕",
        "previewWord": "TOTAL Silence",
        "layout": "directors_cut_oval",
        "animation": "fade",
        "wordsPerCaption": 5,
        "maxKeys": 1,
        "position": 0.63,
        "highlightColor": "#F4DFBA",
        "baseColor": "#FAF8F2",
        "fontFamily": "Playfair Display",
        "sansFontFamily": "Montserrat",
        "kickerFontFamily": "Poppins",
        "fontScale": 1.04,
        "directorsCutOval": True,
        "key": {
            "font": "Playfair Display",
            "size": 0.088,
            "color": "#F4DFBA",
            "bold": True,
            "italic": True,
            "weight": 700,
            "shadow": 0.10,
            "shadowColor": "rgba(0,0,0,0.88)"
        },
        "filler": {
            "font": "Montserrat",
            "size": 0.068,
            "color": "#FAF8F2",
            "bold": True,
            "italic": False,
            "weight": 900,
            "shadow": 0.08,
            "shadowColor": "rgba(0,0,0,0.88)"
        }
    }
    out.insert(0, couture_signature_item)
    out.insert(1, molten_brush_item)
    out.insert(2, directors_cut_item)
    out.insert(3, kold_cinematic_item)
    out.insert(4, white_pill_item)
    out.insert(5, sky_kinetic_item)
    out.insert(6, wealth_broll_item)
    out.insert(7, side_by_side_item)

    # 5 Signature Presets (Inspired by top short-form studio looks)
    spatial_yellow_item = {
        "id": "spatial_yellow",
        "name": "⚡ Spatial Yellow",
        "category": "dynamic",
        "layout": "stack",
        "animation": "pop",
        "wordsPerCaption": 3,
        "position": 0.72,
        "behindPerson": False,
        "accent": {"font": "Montserrat", "size": 0.085, "color": "#F2FF48", "bold": True, "weight": 900, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        "filler": {"font": "Montserrat", "size": 0.072, "color": "#FFFFFF", "bold": True, "weight": 900, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
    }
    golden_hour_item = {
        "id": "golden_hour",
        "name": "👑 Golden Hour (Behind)",
        "category": "behind",
        "layout": "stack",
        "animation": "pop",
        "wordsPerCaption": 3,
        "position": 0.76,
        "behindPerson": True,
        "depthAccent": True,
        "depthAccentY": 0.24,
        "subtitlePosition": 0.72,
        "accent": {"font": "CormorantGaramond", "size": 0.160, "color": "#FBE8A6", "bold": True, "italic": True, "weight": 700, "layer": "behind", "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.85)"},
        "filler": {"font": "Poppins", "size": 0.064, "color": "#FBE8A6", "bold": False, "weight": 500, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
    }
    ghostline_item = {
        "id": "ghostline",
        "name": "👻 Ghostline (Behind)",
        "category": "behind",
        "layout": "stack",
        "animation": "pop",
        "wordsPerCaption": 3,
        "position": 0.76,
        "behindPerson": True,
        "depthAccent": True,
        "depthAccentY": 0.22,
        "subtitlePosition": 0.72,
        "accent": {"font": "ArchivoBlack", "size": 0.168, "color": "rgba(255,255,255,0.45)", "bold": True, "weight": 400, "layer": "behind", "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.8)"},
        "filler": {"font": "Poppins", "size": 0.064, "color": "#FFFFFF", "bold": True, "weight": 600, "shadow": 0.07, "shadowColor": "rgba(0,0,0,0.85)"},
    }
    acid_lesson_item = {
        "id": "acid_lesson",
        "name": "🧪 Acid Lesson",
        "category": "viral",
        "layout": "line",
        "animation": "none",
        "wordsPerCaption": 5,
        "position": 0.78,
        "behindPerson": False,
        "accent": {"font": "Poppins", "size": 0.068, "color": "#FFF7ED", "bold": True, "weight": 700, "bg": "#7F1D1D", "shadow": 0.06, "shadowColor": "rgba(15,8,10,0.85)"},
        "filler": {"font": "Poppins", "size": 0.062, "color": "#E2FF32", "bold": False, "weight": 500, "shadow": 0.06, "shadowColor": "rgba(15,8,10,0.85)"},
    }
    slow_mornings_item = {
        "id": "slow_mornings",
        "name": "☕ Slow Mornings",
        "category": "editorial",
        "layout": "line",
        "animation": "fade",
        "wordsPerCaption": 4,
        "position": 0.74,
        "behindPerson": False,
        "accent": {"font": "PlayfairDisplay", "size": 0.072, "color": "#FFF5D6", "bold": False, "italic": True, "weight": 700, "shadow": 0.0},
        "filler": {"font": "PlayfairDisplay", "size": 0.072, "color": "#FFF5D6", "bold": False, "italic": True, "weight": 700, "shadow": 0.0},
    }
    for _idx, _item in enumerate([spatial_yellow_item, golden_hour_item, ghostline_item, acid_lesson_item, slow_mornings_item]):
        out.insert(_idx, _item)

    extra_moonshot_presets = [
        {
            "id": "ms_sketch_track",
            "name": "✏️ Sketch Track",
            "category": "editorial",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.76,
            "behindPerson": False,
            "accent": {"font": "Kalam", "size": 0.072, "color": "#F8F5ED", "bold": True, "weight": 700, "stroke": "#493C31", "strokeWidth": 1},
            "filler": {"font": "Kalam", "size": 0.066, "color": "#F8F5ED", "bold": False, "weight": 400, "stroke": "#493C31", "strokeWidth": 1},
        },
        {
            "id": "ms_eight_bit",
            "name": "👾 8-Bit",
            "category": "neon",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "PressStart2P", "size": 0.056, "color": "#9FFF6A", "bold": False, "weight": 400, "uppercase": True, "shadow": 0.06, "shadowColor": "#140C26"},
            "filler": {"font": "PressStart2P", "size": 0.050, "color": "#FFFFFF", "bold": False, "weight": 400, "uppercase": True, "shadow": 0.06, "shadowColor": "#140C26"},
        },
        {
            "id": "ms_glitch_pop",
            "name": "📺 Glitch Pop",
            "category": "neon",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Inter", "size": 0.076, "color": "#FFFFFF", "bold": True, "weight": 900, "uppercase": True, "shadow": 0.06, "shadowColor": "#FF00C8"},
            "filler": {"font": "Inter", "size": 0.068, "color": "#E5E7EB", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.06, "shadowColor": "#00FFEA"},
        },
        {
            "id": "ms_comic_burst",
            "name": "💥 Comic Burst",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Bangers", "size": 0.084, "color": "#FACC15", "bold": True, "weight": 400, "uppercase": True, "stroke": "#111827", "strokeWidth": 2},
            "filler": {"font": "Bangers", "size": 0.074, "color": "#FFFFFF", "bold": False, "weight": 400, "uppercase": True, "stroke": "#111827", "strokeWidth": 2},
        },
        {
            "id": "ms_social_3d",
            "name": "🌀 Parallax",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.076, "color": "#2B6FFF", "bold": True, "italic": True, "weight": 800, "uppercase": True, "stroke": "#FFFFFF", "strokeWidth": 2, "shadow": 0.08, "shadowColor": "#0B2E7A"},
            "filler": {"font": "Montserrat", "size": 0.068, "color": "#FFFFFF", "bold": True, "italic": True, "weight": 800, "uppercase": True, "stroke": "#0B2E7A", "strokeWidth": 2},
        },
        {
            "id": "ms_ultraviolet",
            "name": "⚡ Ultraviolet",
            "category": "viral",
            "layout": "line",
            "animation": "glow",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "PassionOne", "size": 0.078, "color": "#FAF830", "bold": True, "weight": 700, "uppercase": True, "glow": "#FAF830", "shadow": 0.08, "shadowColor": "#FAF830"},
            "filler": {"font": "PassionOne", "size": 0.068, "color": "#FFF7D6", "bold": True, "weight": 700, "uppercase": True, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ms_heatwave",
            "name": "🔥 Heatwave",
            "category": "viral",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 4,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Inter", "size": 0.064, "color": "#FFFFFF", "bold": False, "weight": 500, "uppercase": True, "glow": "#FFFFFF", "shadow": 0.06, "shadowColor": "rgba(255,255,255,0.6)"},
            "filler": {"font": "Bitter", "size": 0.062, "color": "#E5E7EB", "bold": False, "weight": 400, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ms_red_editorial",
            "name": "📰 Red Editorial",
            "category": "editorial",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 4,
            "position": 0.76,
            "behindPerson": False,
            "accent": {"font": "PlayfairDisplay", "size": 0.074, "color": "#E50012", "bold": False, "italic": True, "weight": 400, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.35)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.068, "color": "#FFFFFF", "bold": False, "weight": 400, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.35)"},
        },
        {
            "id": "ms_paper_cut",
            "name": "📄 Paper Cut",
            "category": "editorial",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.76,
            "behindPerson": False,
            "accent": {"font": "PlayfairDisplay", "size": 0.068, "color": "#3E2723", "bg": "#E0E0E0", "bold": False, "weight": 500, "uppercase": True, "shadow": 0.05, "shadowColor": "rgba(0,0,0,0.35)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.064, "color": "#3E2723", "bg": "#E0E0E0", "bold": False, "weight": 500, "uppercase": True, "shadow": 0.05, "shadowColor": "rgba(0,0,0,0.35)"},
        },
        {
            "id": "ms_candy_pop",
            "name": "🍬 Candy Pop",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Fredoka", "size": 0.076, "color": "#FFDAEC", "bold": True, "weight": 400, "stroke": "#594C52", "strokeWidth": 2},
            "filler": {"font": "Fredoka", "size": 0.068, "color": "#FFFFFF", "bold": False, "weight": 400, "stroke": "#594C52", "strokeWidth": 2},
        },
        {
            "id": "ms_footage_blend",
            "name": "🌗 Footage Blend",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.076, "color": "#3A88FE", "gradient": "linear-gradient(90deg, #EBEBEB 0%, #EBEBEB 46%, #3A88FE 54%, #3A88FE 100%)", "bold": True, "weight": 900},
            "filler": {"font": "Inter", "size": 0.064, "color": "#FFFFFF", "bold": False, "weight": 400, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ms_magenta_rise",
            "name": "🟣 Magenta Rise",
            "category": "viral",
            "layout": "line",
            "animation": "rise",
            "wordsPerCaption": 4,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.076, "color": "#E00EFB", "gradient": "linear-gradient(90deg, #E00EFB 0%, #E00EFB 46%, #4B0452 54%, #4B0452 100%)", "bold": True, "weight": 900},
            "filler": {"font": "Inter", "size": 0.064, "color": "#FFFFFF", "bold": False, "weight": 400, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ms_amber_cross",
            "name": "🟠 Amber Cross",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.076, "color": "#FFD877", "gradient": "linear-gradient(90deg, #FFD877 0%, #FFD877 46%, #A64F00 54%, #A64F00 100%)", "bold": True, "weight": 900},
            "filler": {"font": "Inter", "size": 0.064, "color": "#FFFFFF", "bold": True, "weight": 800, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ca_sprayline",
            "name": "🎨 Sprayline (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Anton", "size": 0.095, "color": "#EF4444", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.058, "color": "#FFFFFF", "bold": False, "weight": 500, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ca_crimson",
            "name": "🌹 Crimson (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "fade",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "PlayfairDisplay", "size": 0.095, "color": "#DC2626", "bold": True, "weight": 700, "shadow": 0.05, "shadowColor": "rgba(0,0,0,0.8)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.058, "color": "#F9FAFB", "bold": False, "weight": 400, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_sunburst",
            "name": "☀️ Sunburst (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Anton", "size": 0.098, "color": "#FACC15", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.056, "color": "#FFFFFF", "bold": False, "weight": 400, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_acid_slide",
            "name": "⚡ Lime Swipe (Behind)",
            "category": "behind",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.58,
            "behindPerson": True,
            "accent": {"font": "Montserrat", "size": 0.088, "color": "#D9FF4D", "bold": True, "weight": 900, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Inter", "size": 0.060, "color": "#FFFFFF", "bold": True, "weight": 600, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_monument",
            "name": "🏛️ Monument (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "fade",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Anton", "size": 0.105, "color": "#FFFFFF", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Inter", "size": 0.056, "color": "#D1D5DB", "bold": False, "weight": 500, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_red_gatekeep",
            "name": "🔥 Gatekeep (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Montserrat", "size": 0.090, "color": "#EF4444", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Pacifico", "size": 0.062, "color": "#FFFFFF", "bold": False, "weight": 400, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_tall_bevel",
            "name": "📐 Tall Bevel (Behind)",
            "category": "behind",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Anton", "size": 0.102, "color": "#F3F4F6", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.9)"},
            "filler": {"font": "Inter", "size": 0.058, "color": "#E5E7EB", "bold": True, "weight": 600, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ca_purple_stack",
            "name": "🟣 Purple Stack (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Montserrat", "size": 0.092, "color": "#A855F7", "bold": True, "weight": 900, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Montserrat", "size": 0.062, "color": "#FFFFFF", "bold": True, "weight": 700, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ca_lime_depth",
            "name": "🟢 Lime Depth (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.55,
            "behindPerson": True,
            "accent": {"font": "Anton", "size": 0.096, "color": "#84CC16", "bold": True, "weight": 800, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Inter", "size": 0.058, "color": "#FFFFFF", "bold": True, "weight": 600, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.75)"},
        },
        {
            "id": "ms_ruby_rise",
            "name": "💎 Ruby Rise",
            "category": "editorial",
            "layout": "stack",
            "animation": "rise",
            "wordsPerCaption": 3,
            "position": 0.76,
            "behindPerson": False,
            "accent": {"font": "Anton", "size": 0.082, "color": "#EF4444", "bold": True, "weight": 800, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "InstrumentSerif", "size": 0.064, "color": "#FFFFF0", "bold": False, "italic": True, "weight": 400, "shadow": 0.04, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ms_lime_drop",
            "name": "⚡ Lime Drop",
            "category": "viral",
            "layout": "line",
            "animation": "pop",
            "wordsPerCaption": 4,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Inter", "size": 0.072, "color": "#E8FC06", "bold": True, "italic": True, "weight": 700, "uppercase": True, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.8)"},
            "filler": {"font": "Inter", "size": 0.064, "color": "#FFFFFF", "bold": False, "italic": True, "weight": 500, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.7)"},
        },
        {
            "id": "ms_deep_glow",
            "name": "✨ Deep Glow",
            "category": "neon",
            "layout": "line",
            "animation": "glow",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "BlackHanSans", "size": 0.074, "color": "#FF4FF0", "bold": True, "weight": 400, "uppercase": True, "glow": "#FF4FF0", "shadow": 0.1, "shadowColor": "#FF4FF0"},
            "filler": {"font": "BlackHanSans", "size": 0.066, "color": "#FFFFFF", "bold": False, "weight": 400, "uppercase": True, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.8)"},
        },
        {
            "id": "ms_serif_super",
            "name": "🎬 Serif Super",
            "category": "editorial",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 5,
            "position": 0.78,
            "behindPerson": False,
            "accent": {"font": "PlayfairDisplay", "size": 0.066, "color": "#FFFFFF", "bold": False, "weight": 500, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.6)"},
            "filler": {"font": "PlayfairDisplay", "size": 0.066, "color": "#E5E7EB", "bold": False, "weight": 500, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.6)"},
        },
        {
            "id": "hormozi_bold",
            "name": "🔥 Hormozi Bold",
            "category": "viral",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.088, "color": "#FACC15", "bold": True, "weight": 900, "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.9)"},
            "filler": {"font": "Montserrat", "size": 0.074, "color": "#FFFFFF", "bold": True, "weight": 900, "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.9)"},
        },
        {
            "id": "desi_bold",
            "name": "🇮🇳 Desi Bold (Hinglish)",
            "category": "desi",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.75,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.082, "color": "#FF9933", "bold": True, "weight": 800, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.88)"},
            "filler": {"font": "Poppins", "size": 0.070, "color": "#FFFFFF", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.88)"},
        },
        {
            "id": "retro_vhs",
            "name": "🎞️ Retro VHS",
            "category": "retro",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 4,
            "position": 0.78,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.074, "color": "#FDE047", "bold": True, "weight": 900, "shadow": 0.07, "shadowColor": "rgba(190,18,60,0.75)"},
            "filler": {"font": "Montserrat", "size": 0.068, "color": "#FFF1F2", "bold": True, "weight": 700, "shadow": 0.07, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "liquid_glass",
            "name": "💎 Liquid Glass",
            "category": "neon",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.080, "color": "#38BDF8", "bold": True, "weight": 800, "shadow": 0.10, "shadowColor": "rgba(56,189,248,0.65)"},
            "filler": {"font": "Poppins", "size": 0.068, "color": "#E2E8F0", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "newsroom_lower",
            "name": "📰 Newsroom Lower",
            "category": "editorial",
            "layout": "line",
            "animation": "slide",
            "wordsPerCaption": 4,
            "position": 0.80,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.066, "color": "#F2D27A", "bold": True, "weight": 700, "bg": "#0F172A", "shadow": 0.05},
            "filler": {"font": "Poppins", "size": 0.062, "color": "#FFFFFF", "bold": True, "weight": 600, "bg": "#0F172A", "shadow": 0.05},
        },
        {
            "id": "aura_glow",
            "name": "✨ Aura Glow",
            "category": "dynamic",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "PlayfairDisplay", "size": 0.082, "color": "#E879F9", "bold": True, "italic": True, "weight": 700, "shadow": 0.10, "shadowColor": "rgba(232,121,249,0.6)"},
            "filler": {"font": "Poppins", "size": 0.066, "color": "#FAF8F2", "bold": True, "weight": 600, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
    ]
    for _item in extra_moonshot_presets:
        out.insert(5, _item)

    more_moonshot_presets = [
        {
            "id": "sunset_wave",
            "name": "🌅 Sunset Wave",
            "category": "dynamic",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.082, "color": "#FB7185", "bold": True, "weight": 800, "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Poppins", "size": 0.068, "color": "#FDE047", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "old_money",
            "name": "🕶️ Old Money",
            "category": "editorial",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 4,
            "position": 0.76,
            "behindPerson": False,
            "accent": {"font": "CormorantGaramond", "size": 0.080, "color": "#D4AF37", "bold": True, "italic": True, "weight": 700, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.8)"},
            "filler": {"font": "CormorantGaramond", "size": 0.072, "color": "#F5EFE6", "bold": False, "italic": True, "weight": 700, "shadow": 0.06, "shadowColor": "rgba(0,0,0,0.8)"},
        },
        {
            "id": "neon_circuit",
            "name": "⚡ Neon Circuit",
            "category": "neon",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.084, "color": "#22D3EE", "bold": True, "weight": 900, "shadow": 0.11, "shadowColor": "rgba(168,85,247,0.75)"},
            "filler": {"font": "Poppins", "size": 0.068, "color": "#F8FAFC", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "estate_stack",
            "name": "🏠 Estate Stack (Behind)",
            "category": "real-estate",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.76,
            "behindPerson": True,
            "depthAccent": True,
            "depthAccentY": 0.22,
            "subtitlePosition": 0.72,
            "accent": {"font": "Montserrat", "size": 0.155, "color": "#10B981", "bold": True, "weight": 900, "layer": "behind", "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Poppins", "size": 0.066, "color": "#FFFFFF", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "movie_trailer",
            "name": "🎬 Movie Trailer",
            "category": "retro",
            "layout": "line",
            "animation": "fade",
            "wordsPerCaption": 4,
            "position": 0.78,
            "behindPerson": False,
            "accent": {"font": "Cinzel", "size": 0.076, "color": "#F59E0B", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.9)"},
            "filler": {"font": "Cinzel", "size": 0.068, "color": "#F8FAFC", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.9)"},
        },
        {
            "id": "red_editorial",
            "name": "🔥 Red Editorial",
            "category": "viral",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.084, "color": "#EF4444", "bold": True, "weight": 800, "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.9)"},
            "filler": {"font": "Poppins", "size": 0.070, "color": "#FFFFFF", "bold": True, "weight": 700, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.9)"},
        },
        {
            "id": "mint_bounce",
            "name": "🌿 Mint Bounce",
            "category": "dynamic",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.082, "color": "#34D399", "bold": True, "weight": 800, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Poppins", "size": 0.068, "color": "#ECFDF5", "bold": True, "weight": 600, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
        {
            "id": "black_ink",
            "name": "🖤 Black Ink",
            "category": "minimal",
            "layout": "line",
            "animation": "none",
            "wordsPerCaption": 4,
            "position": 0.78,
            "behindPerson": False,
            "accent": {"font": "Poppins", "size": 0.066, "color": "#0F172A", "bold": True, "weight": 800, "bg": "#F8FAFC", "shadow": 0.04},
            "filler": {"font": "Poppins", "size": 0.064, "color": "#0F172A", "bold": False, "weight": 600, "bg": "#F8FAFC", "shadow": 0.04},
        },
        {
            "id": "tabahi_hinglish",
            "name": "🎭 Tabahi (Hinglish)",
            "category": "desi",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.74,
            "behindPerson": False,
            "accent": {"font": "Montserrat", "size": 0.086, "color": "#F43F5E", "bold": True, "weight": 900, "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.9)"},
            "filler": {"font": "Montserrat", "size": 0.070, "color": "#FFFFFF", "bold": True, "weight": 800, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.9)"},
        },
        {
            "id": "eclipse_behind",
            "name": "🌟 Eclipse (Behind)",
            "category": "behind",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "position": 0.76,
            "behindPerson": True,
            "depthAccent": True,
            "depthAccentY": 0.22,
            "subtitlePosition": 0.72,
            "accent": {"font": "Cinzel", "size": 0.158, "color": "#FDE68A", "bold": True, "weight": 700, "layer": "behind", "shadow": 0.09, "shadowColor": "rgba(0,0,0,0.85)"},
            "filler": {"font": "Poppins", "size": 0.064, "color": "#FFFFFF", "bold": True, "weight": 600, "shadow": 0.08, "shadowColor": "rgba(0,0,0,0.85)"},
        },
    ]
    for _item in more_moonshot_presets:
        out.insert(6, _item)

    # Contrasting signature looks: quiet luxury editorial and luminous prism motion.
    out.extend([
        {
            "id": "noir_atelier",
            "name": "Noir Atelier",
            "category": "aesthetic",
            "badge": "NOIR • EDITORIAL",
            "previewWord": "MADE IN SILENCE",
            "layout": "stack",
            "animation": "fade",
            "wordsPerCaption": 3,
            "maxKeys": 1,
            "position": 0.75,
            "highlightColor": "#C68B72",
            "baseColor": "#F5EFE8",
            "opacity": 0.98,
            "key": role("Bodoni Moda", "Georgia", 0.086, "#D9A38D", bold=True, italic=True, weight=700,
                         keyGradient="linear-gradient(180deg, #F4D7C8, #C68B72)", shadow=0.08,
                         shadowColor="rgba(10, 7, 10, 0.9)"),
            "filler": role("Inter", "Arial", 0.047, "#F5EFE8", bold=True, weight=600,
                            shadow=0.055, shadowColor="rgba(10, 7, 10, 0.88)"),
        },
        {
            "id": "prism_afterglow",
            "name": "Prism Afterglow",
            "category": "aesthetic",
            "badge": "PRISM • MOTION",
            "previewWord": "CHASE THE LIGHT",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 3,
            "maxKeys": 1,
            "position": 0.76,
            "highlightColor": "#A78BFA",
            "baseColor": "#F7F4FF",
            "opacity": 0.97,
            "key": role("Syne", "Arial", 0.082, "#A78BFA", bold=True, weight=800,
                         upper=True, keyGradient="linear-gradient(110deg, #8BE9FF, #B69CFF, #FF8CCB)",
                         glow="#8BE9FF", glowSize=0.025, shadow=0.06,
                         shadowColor="rgba(14, 10, 35, 0.9)"),
            "filler": role("Inter", "Arial", 0.046, "#F7F4FF", bold=True, weight=600,
                            shadow=0.05, shadowColor="rgba(14, 10, 35, 0.9)"),
        },
        {
            "id": "dimension_story",
            "name": "Dimension Story",
            "category": "aesthetic",
            "badge": "DIMENSION • DEPTH",
            "previewWord": "FEEL THE SPACE",
            "layout": "stack",
            "animation": "pop",
            "wordsPerCaption": 4,
            "maxKeys": 1,
            "position": 0.20,
            "depthAccentY": 0.56,
            "subtitlePosition": 0.78,
            "behindPerson": True,
            "depthAccent": True,
            "editorialSlotMode": "alternate",
            "fontScale": 0.90,
            "highlightColor": "#2563EB",
            "baseColor": "#FFFFFF",
            "key": role("Bowlby One", "Arial", 0.16, "#2563EB", bold=True, italic=True,
                         weight=900, upper=False, shadow=0.07,
                         shadowColor="rgba(8, 10, 18, 0.88)"),
            "filler": role("Inter", "Arial", 0.052, "#FFFFFF", bold=True, weight=700,
                            shadow=0.055, shadowColor="rgba(8, 10, 18, 0.88)"),
        },
    ])

    # One replacement catalog for the picker. These designs share the same
    # editable word timing and placement model, while each has its own type,
    # palette, layout, and motion. The older renderer definitions above remain
    # available for projects that already saved one of those style IDs.
    catalog = [
        {"id": "rift_depth", "name": "Rift Depth", "category": "behind", "badge": "DEPTH",
         "previewWord": "MAKE SPACE", "layout": "stack", "animation": "slide-up", "wordsPerCaption": 3,
         "position": 0.55, "behindPerson": True, "depthAccent": True, "depthAccentY": 0.31,
         "subtitlePosition": 0.72, "highlightColor": "#E64052", "baseColor": "#F8F4EE",
         "key": role("Anton", "Arial", 0.118, "#E64052", bold=True, weight=900, upper=True, shadow=0.08),
         "filler": role("DM Serif Display", "Georgia", 0.052, "#F8F4EE", bold=False, weight=400, shadow=0.06)},
        {"id": "halo_signal", "name": "Halo Signal", "category": "neon", "badge": "LIGHT",
         "previewWord": "STAY BRIGHT", "layout": "line", "animation": "glow", "wordsPerCaption": 3,
         "position": 0.74, "highlightColor": "#67E8F9", "baseColor": "#F1F5F9",
         "key": role("Syne", "Arial", 0.082, "#67E8F9", bold=True, weight=800, upper=True, glow="#67E8F9", glowSize=0.075),
         "filler": role("Inter", "Arial", 0.058, "#F1F5F9", bold=True, weight=600, shadow=0.045)},
        {"id": "paper_relay", "name": "Paper Relay", "category": "editorial", "badge": "PRINT",
         "previewWord": "A NEW PAGE", "layout": "stack", "animation": "fade", "wordsPerCaption": 4,
         "position": 0.73, "highlightColor": "#F36B4F", "baseColor": "#F7F1E6", "pill": "#F7F1E6",
         "key": role("Bodoni Moda", "Georgia", 0.077, "#F36B4F", bold=True, weight=700, italic=True),
         "filler": role("Space Mono", "monospace", 0.045, "#F7F1E6", bold=True, weight=700, upper=True, track=0.04)},
        {"id": "soft_focus", "name": "Soft Focus", "category": "popular", "badge": "CINEMA",
         "previewWord": "TAKE IT SLOW", "layout": "line", "animation": "fade", "wordsPerCaption": 4,
         "position": 0.77, "highlightColor": "#B8D8D0", "baseColor": "#F5F2EA",
         "key": role("Cormorant Garamond", "Georgia", 0.083, "#B8D8D0", bold=True, weight=700, italic=True),
         "filler": role("Cormorant Garamond", "Georgia", 0.067, "#F5F2EA", bold=False, weight=600)},
        {"id": "mono_impact", "name": "Mono Impact", "category": "viral", "badge": "IMPACT",
         "previewWord": "NO SHORTCUTS", "layout": "line", "animation": "pop", "wordsPerCaption": 3,
         "position": 0.75, "highlightColor": "#F2F4F8", "baseColor": "#CAD0D9",
         "key": role("Archivo Black", "Arial", 0.094, "#F2F4F8", bold=True, weight=900, upper=True, track=0.015, outline=0.0015, outlineColor="#20242D"),
         "filler": role("Space Mono", "monospace", 0.046, "#CAD0D9", bold=True, weight=700, upper=True)},
        {"id": "blueprint_echo", "name": "Blueprint Echo", "category": "behind", "badge": "ECHO",
         "previewWord": "THINK BIGGER", "layout": "stack", "animation": "slide-left", "wordsPerCaption": 3,
         "position": 0.52, "behindPerson": True, "depthAccent": True, "depthAccentY": 0.3,
         "subtitlePosition": 0.72, "highlightColor": "#69A8FF", "baseColor": "#EAF2FF",
         "key": role("Bowlby One", "Arial", 0.103, "#69A8FF", bold=True, weight=900, italic=True, upper=True, shadow=0.08),
         "filler": role("Inter", "Arial", 0.051, "#EAF2FF", bold=True, weight=600)},
        {"id": "cutline_editorial", "name": "Cutline Editorial", "category": "editorial", "badge": "CUT / TYPE",
         "previewWord": "THE NEXT CHAPTER", "layout": "stack", "animation": "slide-up", "wordsPerCaption": 4,
         "position": 0.76, "highlightColor": "#F27A5E", "baseColor": "#F9F4E9",
         "key": role("Bebas Neue", "Arial", 0.09, "#F27A5E", bold=True, weight=700, upper=True, track=0.018),
         "filler": role("Playfair Display", "Georgia", 0.054, "#F9F4E9", bold=False, weight=600, italic=True)},
        {"id": "violet_arc", "name": "Violet Arc", "category": "neon", "badge": "ARC FX",
         "previewWord": "OWN THE NIGHT", "layout": "line", "animation": "glow", "wordsPerCaption": 3,
         "position": 0.73, "highlightColor": "#C4A1FF", "baseColor": "#F5F1FF",
         "key": role("Syne", "Arial", 0.084, "#C4A1FF", bold=True, weight=800, upper=True, glow="#A78BFA", glowSize=0.06),
         "filler": role("Inter", "Arial", 0.057, "#F5F1FF", bold=True, weight=600)},
        {"id": "split_frequency", "name": "Split Frequency", "category": "dynamic", "badge": "DUAL",
         "previewWord": "MAKE / MOVE", "layout": "side_by_side", "animation": "flip", "wordsPerCaption": 3,
         "position": 0.7, "highlightColor": "#46D2BC", "baseColor": "#EDF9F6",
         "key": role("Montserrat", "Arial", 0.084, "#46D2BC", bold=True, weight=900, upper=True),
         "filler": role("Montserrat", "Arial", 0.052, "#EDF9F6", bold=True, weight=700, upper=True)},
        {"id": "rise_and_repeat", "name": "Rise & Repeat", "category": "dynamic", "badge": "KINETIC",
         "previewWord": "BUILT TO MOVE", "layout": "stack", "animation": "bounce", "wordsPerCaption": 3,
         "position": 0.76, "highlightColor": "#FF6F9E", "baseColor": "#FFF5F8",
         "key": role("Bungee", "Arial", 0.08, "#FF6F9E", bold=True, weight=900, upper=True, shadow=0.06),
         "filler": role("Outfit", "Arial", 0.056, "#FFF5F8", bold=True, weight=700)},
        {"id": "lime_current", "name": "Lime Current", "category": "viral", "badge": "CURRENT",
         "previewWord": "FRESH IDEAS", "layout": "line", "animation": "slide-right", "wordsPerCaption": 4,
         "position": 0.74, "highlightColor": "#A8F05D", "baseColor": "#F1F6EA", "pill": "#A8F05D",
         "key": role("Outfit", "Arial", 0.072, "#111713", bold=True, weight=800, italic=True),
         "filler": role("Outfit", "Arial", 0.057, "#F1F6EA", bold=True, weight=600)},
        {"id": "hinglish_heartbeat", "name": "Hinglish Heartbeat", "category": "desi", "badge": "DESI TYPE",
         "previewWord": "DIL SE BOLD", "layout": "stack", "animation": "pop", "wordsPerCaption": 3,
         "position": 0.76, "highlightColor": "#FF7D68", "baseColor": "#FFF3E7",
         "key": role("Poppins", "Arial", 0.078, "#FF7D68", bold=True, weight=800, italic=True),
         "filler": role("Poppins", "Arial", 0.06, "#FFF3E7", bold=True, weight=600)},
        {"id": "pixel_afterhours", "name": "Pixel Afterhours", "category": "retro", "badge": "8-BIT",
         "previewWord": "LEVEL UP", "layout": "stack", "animation": "flip", "wordsPerCaption": 3,
         "position": 0.75, "highlightColor": "#7CF7B2", "baseColor": "#E7FFF3",
         "key": role("Space Mono", "monospace", 0.057, "#7CF7B2", bold=True, weight=700, upper=True, outline=0.001, outlineColor="#10251B"),
         "filler": role("Space Mono", "monospace", 0.045, "#E7FFF3", bold=True, weight=700, upper=True)},
        {"id": "cobalt_signature", "name": "Cobalt Signature", "category": "behind", "badge": "SIGNATURE",
         "previewWord": "OWN YOUR STORY", "layout": "stack", "animation": "fade", "wordsPerCaption": 4,
         "position": 0.54, "behindPerson": True, "depthAccent": True, "depthAccentY": 0.28,
         "subtitlePosition": 0.72, "highlightColor": "#54A6FF", "baseColor": "#F3F7FC",
         "key": role("Bodoni Moda", "Georgia", 0.091, "#54A6FF", bold=True, weight=700, italic=True),
         "filler": role("Inter", "Arial", 0.052, "#F3F7FC", bold=True, weight=600)},
        {"id": "estate_frame", "name": "Estate Frame", "category": "editorial", "badge": "PROPERTY",
         "previewWord": "SPACE TO LIVE", "layout": "stack", "animation": "slide-up", "wordsPerCaption": 4,
         "position": 0.73, "highlightColor": "#55C7B4", "baseColor": "#F4F1E9",
         "key": role("Montserrat", "Arial", 0.073, "#55C7B4", bold=True, weight=800, upper=True, track=0.012),
         "filler": role("DM Serif Display", "Georgia", 0.055, "#F4F1E9", bold=False, weight=400)},
    ]
    return catalog


PRESETS = load_presets()
DEFAULT_STYLE = PRESETS[0] if PRESETS else {
    "id": "teal_gloss", "name": "Teal Liquid (Reference 🌊)", "category": "reference",
    "layout": "stack", "animation": "pop", "wordsPerCaption": 3, "maxKeys": 1,
    "position": 0.78, "highlightColor": "#22D3C8", "gap": 0.04, "behind": "all",
    "opacity": 0.90,
    "key": role("Montserrat", "Arial", 0.09, "#22D3C8", bold=True),
    "filler": role("Inter", "Arial", 0.05, "#FFFFFF", italic=True),
}

def _num(v, lo, hi, default):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def _hex(v, default="#FFFFFF"):
    return v if isinstance(v, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", v) else default


def _text(v, default, n=60):
    v = str(v or default)[:n]
    return re.sub(r"[^\w .,\-()&]", "", v, flags=re.UNICODE) or default


def clean_role(r, d):
    r = r or {}
    d = d or {}
    out = {
        "font": _text(r.get("font"), d.get("font", "Arial")),
        "fallback": _text(r.get("fallback"), d.get("fallback", "Arial")),
        "size": _num(r.get("size"), 0.02, 0.30, d.get("size", 0.08)),
        "color": r.get("color") or d.get("color", "#FFFFFF"),
        "outline": _num(r.get("outline"), 0, 0.25, d.get("outline", 0)),
        "outlineColor": r.get("outlineColor") or d.get("outlineColor", "#000000"),
        "glow": r.get("glow") or d.get("glow", "#FFFFFF"),
        "glowSize": _num(r.get("glowSize"), 0, 0.25, d.get("glowSize", 0)),
        "shadow": _num(r.get("shadow"), 0, 0.2, d.get("shadow", 0)),
        "shadowColor": r.get("shadowColor") or d.get("shadowColor", "#000000"),
        "track": float(_num(r.get("track"), -0.5, 0.5, 0.0)),
        "italic": bool(r.get("italic")),
        "bold": bool(r.get("bold")),
        "upper": bool(r.get("upper")),
    }
    if "keyGradient" in r:
        out["keyGradient"] = r["keyGradient"]
    if "textGradient" in r:
        out["textGradient"] = r["textGradient"]
    if "fill" in r:
        out["fill"] = r["fill"]
    if "layer" in r:
        out["layer"] = r["layer"]
    if "weight" in r:
        out["weight"] = r["weight"]
    return out


def clean_style(s):
    s = dict(s or {})
    d = DEFAULT_STYLE
    default_key_role = d.get("key") or d.get("accent") or {}
    default_filler_role = d.get("filler") or {}
    palette = [c for c in s.get("palette", []) if isinstance(c, str) and c.startswith("#")]
    is_special = bool(s.get("isSpecial"))
    key_role = clean_role(s.get("key") or s.get("accent"), default_key_role)
    filler_role = clean_role(s.get("filler"), default_filler_role)
    active_role = clean_role(s.get("activeRole"), default_key_role)
    accent2_role = clean_role(s.get("accent2"), default_key_role) if s.get("accent2") else None
    if is_special:
        for role in (key_role, filler_role, active_role, accent2_role):
            if role is not None:
                role["shadowColor"] = "#000000"
                role["shadow"] = 0
                role["glowSize"] = 0

    anim = str(s.get("animation") or s.get("anim") or "pop").lower()
    valid_anims = ("pop", "bounce", "flip", "glow", "slide-up", "slide-down", "slide-left", "slide-right", "zoom", "fade", "none", "static", "highlight", "slide-right-soft")
    if anim not in valid_anims:
        anim = "pop"

    # Start with all original fields to preserve user customized values
    out = dict(s)
    out.update({
        "id": s.get("id", "custom"),
        "name": _text(s.get("name"), "Custom", 40),
        "category": s.get("category", "all"),
        "isDuo": bool(s.get("isDuo", False)),
        "estateVariant": s.get("estateVariant"),
        "wordGap": float(_num(s.get("wordGap"), 0.01, 0.30, 0.08)),
        "previewWord": _text(s.get("previewWord"), "CAPTIONS", 18),
        "layout": s.get("layout") if s.get("layout") in ("stack", "line", "side_by_side", "sky_kinetic", "white_pill", "kold_cinematic", "couture_signature", "molten_brush_italic", "directors_cut_oval", "above", "scatter", "echo") else ("stack" if s.get("isDuo") else "line"),
        "animation": anim,
        "anim": anim,
        "mode": s.get("mode") if s.get("mode") in ("emphasis", "highlight") else "emphasis",
        "wordsPerCaption": int(_num(s.get("wordsPerCaption"), 1, 8, 3)),
        "maxKeys": int(_num(s.get("maxKeys"), 0, 3, 1)),
        "position": _num(s.get("position"), 0.1, 0.95, 0.68),
        "opacity": _num(s.get("opacity"), 0.4, 1.0, 1.0),
        "sideBySideDepth": bool(s.get("sideBySideDepth", False)),
        "hollowRight": bool(s.get("hollowRight", True)),
        "depthAccentY": float(s.get("depthAccentY", 0.23)) if s.get("depthAccentY") is not None else 0.23,
        "subtitlePosition": float(s.get("subtitlePosition", 0.46)) if s.get("subtitlePosition") is not None else 0.46,
        "highlightColor": s.get("highlightColor") or key_role.get("color") or "#FFE600",
        "baseColor": s.get("baseColor") or filler_role.get("color") or "#FFFFFF",
        "_customColorActive": bool(s.get("_customColorActive", False)),
        "key": key_role,
        "filler": filler_role,
        "activeRole": active_role,
        "accent2": accent2_role,
        "palette": palette,
        "rotation": float(s.get("rotation", 0.0)),
        "fontScale": float(_num(s.get("fontScale"), 0.5, 2.5, 1.0)),
        "offsetX": float(_num(s.get("offsetX"), -0.10, 0.10, 0.0)),
        "scaleX": float(_num(s.get("scaleX"), 0.7, 1.5, 1.0)),
    })
    return out


# ---------------------------------------------------------------- ASS builder

def _hex_to_rgb(h):
    h = str(h).lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (255, 255, 255)
    try:
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))
    except Exception:
        return (255, 255, 255)


def _rgb_to_ass(rgb):
    return f"&H{rgb[2]:02X}{rgb[1]:02X}{rgb[0]:02X}&"


def _interpolate_gradient_color(colors, t):
    if not colors:
        return "&HFFFFFF&"
    if len(colors) == 1:
        return _rgb_to_ass(_hex_to_rgb(colors[0]))
    t = max(0.0, min(1.0, float(t)))
    segments = len(colors) - 1
    seg = min(int(t * segments), segments - 1)
    seg_t = (t - seg / segments) * segments
    c1 = _hex_to_rgb(colors[seg])
    c2 = _hex_to_rgb(colors[seg + 1])
    r = int(round(c1[0] + (c2[0] - c1[0]) * seg_t))
    g = int(round(c1[1] + (c2[1] - c1[1]) * seg_t))
    b = int(round(c1[2] + (c2[2] - c1[2]) * seg_t))
    return _rgb_to_ass((r, g, b))

def get_gradient_angle(role, style):
    if not isinstance(role, dict):
        role = {}
    if not isinstance(style, dict):
        style = {}

    # 1. Direct role fill angle
    fill = role.get("fill") if isinstance(role.get("fill"), dict) else {}
    if fill.get("angle") is not None:
        try:
            return float(fill["angle"])
        except (ValueError, TypeError):
            pass

    # 2. Roles accent fill angle
    roles = style.get("roles") or {}
    accent = roles.get("accent") or {}
    if isinstance(accent, dict):
        acc_fill = accent.get("fill") if isinstance(accent.get("fill"), dict) else {}
        if acc_fill.get("angle") is not None:
            try:
                return float(acc_fill["angle"])
            except (ValueError, TypeError):
                pass

    # 3. Big fill angle
    big = style.get("big") or {}
    if isinstance(big, dict):
        big_fill = big.get("fill") if isinstance(big.get("fill"), dict) else {}
        if big_fill.get("angle") is not None:
            try:
                return float(big_fill["angle"])
            except (ValueError, TypeError):
                pass

    # 4. Regex from gradient string
    for grad_str in [
        role.get("keyGradient"),
        role.get("textGradient"),
        accent.get("keyGradient"),
        style.get("keyGradient"),
        style.get("secondaryGradient"),
        style.get("textGradient"),
    ]:
        if grad_str and isinstance(grad_str, str) and "linear-gradient" in grad_str.lower():
            m = re.search(r"linear-gradient\(\s*([-\d.]+)deg", grad_str, re.IGNORECASE)
            if m:
                try:
                    return float(m.group(1))
                except (ValueError, TypeError):
                    pass

    return 90.0  # standard horizontal default


def get_gradient_colors(role, style):
    if not isinstance(role, dict):
        role = {}
    if not isinstance(style, dict):
        style = {}

    # 1. Direct role fill dict
    fill = role.get("fill") if isinstance(role.get("fill"), dict) else {}
    raw_cols = fill.get("colors")
    if not raw_cols and fill.get("type") == "holo":
        raw_cols = ["#FF5EDF", "#FFE45E", "#5EFFB1", "#5EC8FF", "#B65EFF"]
    if raw_cols and isinstance(raw_cols, (list, tuple)):
        valid = [c for c in raw_cols if isinstance(c, str) and c.startswith("#")]
        if len(valid) > 1:
            return valid

    # 2. Direct role gradient strings
    for grad_str in (role.get("keyGradient"), role.get("textGradient"), (role.get("fill") if isinstance(role.get("fill"), str) else None)):
        if grad_str and isinstance(grad_str, str) and "linear-gradient" in grad_str.lower():
            hexes = re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", grad_str)
            if len(hexes) > 1:
                return [f"#{''.join(c*2 for c in h[1:])}" if len(h) == 4 else h for h in hexes]

    # 3. Roles accent fill dict or gradient strings
    roles = style.get("roles") or {}
    accent = roles.get("accent") if isinstance(roles.get("accent"), dict) else {}
    if accent and (role.get("layer") == "behind" or role is accent or not role.get("color")):
        acc_fill = accent.get("fill") if isinstance(accent.get("fill"), dict) else {}
        acc_cols = acc_fill.get("colors")
        if acc_cols and isinstance(acc_cols, (list, tuple)):
            valid = [c for c in acc_cols if isinstance(c, str) and c.startswith("#")]
            if len(valid) > 1:
                return valid
        for grad_str in (accent.get("keyGradient"), accent.get("textGradient")):
            if grad_str and isinstance(grad_str, str) and "linear-gradient" in grad_str.lower():
                hexes = re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", grad_str)
                if len(hexes) > 1:
                    return [f"#{''.join(c*2 for c in h[1:])}" if len(h) == 4 else h for h in hexes]

    # If role has an explicit color and had no gradient in role or accent, it is solid!
    if role.get("color") and not (role.get("keyGradient") or role.get("fill")):
        return None

    # 4. Fallback for older presets without roles dict
    for grad_str in (style.get("keyGradient"), style.get("secondaryGradient"), style.get("textGradient")):
        if grad_str and isinstance(grad_str, str) and "linear-gradient" in grad_str.lower():
            hexes = re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", grad_str)
            if len(hexes) > 1:
                return [f"#{''.join(c*2 for c in h[1:])}" if len(h) == 4 else h for h in hexes]

    big = style.get("big") if isinstance(style.get("big"), dict) else {}
    big_fill = big.get("fill") if isinstance(big.get("fill"), dict) else {}
    big_cols = big_fill.get("colors")
    if big_cols and isinstance(big_cols, (list, tuple)):
        valid = [c for c in big_cols if isinstance(c, str) and c.startswith("#")]
        if len(valid) > 1:
            return valid

    return None


def _c(color_val):
    s = str(color_val or "").strip()
    if not s:
        return "&HFFFFFF&"
    if s.lower().startswith("rgb"):
        import re
        m = re.findall(r"\d+", s)
        if len(m) >= 3:
            r, g, b = int(m[0]), int(m[1]), int(m[2])
            return f"&H{b:02X}{g:02X}{r:02X}&"
    h = s.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) == 6:
        return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&".upper()
    return "&HFFFFFF&"


def _esc(t):
    return t.replace("*", "").replace("\\", "").replace("{", "(").replace("}", ")")


def ts(sec):
    cs = int(round(max(0, sec) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _lines(words, layout):
    if layout == "line" or len(words) <= 3:
        return [words]
    mid = (len(words) + 1) // 2
    return [words[:mid], words[mid:]]


def _chunk_text(words, style, W, H, layer, ev_start):
    """Text for one caption event. layer = 'glow' or 'main'."""
    base = min(W, H)
    roles = {True: style["key"], False: style["filler"]}
    res = {k: resolve(r) for k, r in roles.items()}
    if style.get("accent2"):
        res["accent2"] = resolve(style["accent2"])
    gap_name, gap_ratio = res[False]
    def word_role(word):
        return style.get("accent2") if word.get("_role") == "accent2" and style.get("accent2") else roles[word["key"]]
    lines = _lines(words, style["layout"])
    out_lines = []
    anim = style["animation"]
    rot = style.get("rotation", 0.0)
    palette = style.get("palette", [])
    word_idx = 0

    for line in lines:
        est = 0.0
        for i, w in enumerate(line):
            r = word_role(w)
            tx = w["T"]
            _, font_ratio = resolve(r)
            em = r["size"] * base * font_ratio * style.get("fontScale", 1.0)
            gap_em = style["filler"]["size"] * base * gap_ratio * style.get("fontScale", 1.0)
            est += len(tx) * em * (0.68 if r["upper"] else 0.56)
            if i < len(line) - 1:
                est += gap_em * style.get("wordGap", 0.28) if style.get("estateVariant") else gap_em * 0.28
        scale_x = float(style.get("scaleX", 1.0))
        scale = min(1.0, 0.86 * W / (est * scale_x)) if est else 1.0
        scale = max(scale, 0.20 if style.get("depthAccent") or style.get("estateVariant") else 0.45)
        gap_fs = max(8, round(style["filler"]["size"] * base * gap_ratio * style.get("fontScale", 1.0) * scale))
        parts = []
        for i, w in enumerate(line):
            r = word_role(w)
            name, ratio = res[w.get("_role", w["key"])]
            em = r["size"] * base * scale * style.get("fontScale", 1.0)
            fs = max(8, round(em * ratio))
            reveal = max(0, int(round((w["s"] - ev_start) * 1000)))
            end_ms = max(reveal + 60, int(round((w["e"] - ev_start) * 1000)))

            # Multi-color assignment (exact match to canvas preview)
            if w["key"]:
                hl = (style.get("highlight") or {}).get("color") or style.get("highlightColor")
                if r.get("color") and r.get("color").upper() not in ("#FFFFFF", "#FFF"):
                    w_color = r["color"]
                elif hl and isinstance(hl, str) and hl.startswith("#") and hl.upper() not in ("#FFFFFF", "#FFF"):
                    w_color = hl
                elif r.get("color"):
                    w_color = r["color"]
                elif hl:
                    w_color = hl
                else:
                    w_color = "#FFE600"
            else:
                w_color = style.get("baseColor") or r.get("color") or "#FFFFFF"
            word_idx += 1

            tags = [f"\\fn{name}", f"\\fs{fs}", f"\\b{1 if r['bold'] else 0}", f"\\i{1 if r['italic'] else 0}",
                    f"\\fscx{round(100 * float(style.get('scaleX', 1.0)))}", "\\fscy100"]
            if style.get("estateVariant") and r.get("track"):
                tags.append(f"\\fsp{round(float(r['track']) * em, 2)}")
            if w.get("_hiddenLayer"):
                tags.append("\\alpha&HFF&")
                parts.append("{" + "".join(tags) + "}" + _esc(w["T"]))
                if i < len(line) - 1:
                    space_scale = round(max(12, min(100, 100 * style.get("wordGap", 0.12) / 0.30)))
                    parts.append(f"{{\\fn{gap_name}\\fs{gap_fs}\\b0\\i0\\fsp0\\fscx{space_scale}}} {{\\fscx100}}")
                continue
            if rot:
                tags.append(f"\\frz{rot}")

            if layer == "glow":
                if style.get("refDualNeon"):
                    glow_hex = "#00C8FF" if w["key"] else "#E5FF20"
                    gs = max(2.5, r["glowSize"] * em * 1.8)
                    tags += [f"\\1c{_c(w_color)}", "\\1a&HFF&", f"\\3c{_c(glow_hex)}", "\\3a&H30&",
                             f"\\bord{gs:.1f}", f"\\blur{gs * 1.2:.1f}", "\\shad0"]
                else:
                    gs = max(1.0, r["glowSize"] * em)
                    tags += [f"\\1c{_c(w_color)}", "\\1a&HFF&", f"\\3c{_c(r['glow'])}", "\\3a&H40&",
                             f"\\bord{gs:.1f}", f"\\blur{gs * 0.9:.1f}", "\\shad0"]
                shown = "\\3a&H30&" if style.get("refDualNeon") else "\\3a&H40&"
            else:
                if style.get("chromaticAberration") and w["key"]:
                    tags += [f"\\1c{_c('#9333EA')}", "\\3c&H00D4FF&", "\\bord1",
                             "\\shad2.5", "\\4c&HFF1E50&", "\\blur0.2"]
                elif style.get("shadow3D"):
                    shad = f"{max(3.5, r['shadow'] * em * 1.8):.1f}"
                    tags += [f"\\1c{_c(w_color)}", f"\\3c{_c('#4A0010')}",
                             "\\bord1.2", f"\\shad{shad}", "\\xshad2.5", "\\yshad3.5",
                             f"\\4c{_c('#1A0000')}", "\\blur0"]
                elif style.get("chromeSpecular"):
                    tags += [f"\\1c{_c('#FFFFFF') if w['key'] else _c('#CBD5E1')}",
                             f"\\3c{_c('#64748B')}", "\\bord0.8",
                             "\\shad2.5", f"\\4c{_c('#0F172A')}", "\\blur0.2"]
                else:
                    shad = f"{r['shadow'] * em:.1f}"
                    tags += [f"\\1c{_c(w_color)}", f"\\3c{_c(r['outlineColor'])}",
                             f"\\bord{r['outline'] * em:.1f}", f"\\shad{shad}",
                             f"\\4c{_c(r['shadowColor'])}", "\\blur0.4"]
                    alpha_val = int(max(0.0, min(1.0, 1.0 - float(style.get("opacity", 1.0)))) * 255)
                    shown = f"\\alpha&H{alpha_val:02X}&"
                    tags.append(shown)

            if anim in ("pop", "bounce"):
                if reveal > 0:
                    tags.append(r"\alpha&HFF&")
                    tags.append(f"\\t({reveal},{reveal + 40},{shown})")
                tags.append(r"\fscx84\fscy84")
                tags.append(f"\\t({reveal},{reveal + 130},\\fscx108\\fscy108)")
                tags.append(f"\\t({reveal + 130},{reveal + 210},\\fscx100\\fscy100)")
            elif anim == "slide-up":
                if reveal > 0:
                    tags.append(r"\alpha&HFF&")
                    tags.append(f"\\t({reveal},{reveal + 40},{shown})")
                tags.append(r"\fscy85")
                tags.append(f"\\t({reveal},{reveal + 180},\\fscy100)")
            elif anim == "zoom":
                if reveal > 0:
                    tags.append(r"\alpha&HFF&")
                    tags.append(f"\\t({reveal},{reveal + 40},{shown})")
                tags.append(r"\fscx55\fscy55")
                tags.append(f"\\t({reveal},{reveal + 200},\\fscx100\\fscy100)")
            elif anim == "slide-right-soft" and layer == "main":
                slide_ms = int(style.get("_slideMs", 400))
                tags.append(r"\fscx92")
                if reveal > 0:
                    tags.append(r"\alpha&HFF&")
                    tags.append(f"\\t({reveal},{reveal + 1},\\alpha&H80&)")
                    tags.append(f"\\t({reveal + 1},{reveal + slide_ms},{shown}\\fscx100)")
                else:
                    tags.append(r"\alpha&H80&")
                    tags.append(f"\\t(0,{slide_ms},{shown}\\fscx100)")
            elif anim == "highlight" and layer == "main":
                hl = style.get("highlightColor") or "#FFE600"
                tags.append(f"\\t({reveal},{reveal + 1},\\1c{_c(hl)})")
                tags.append(f"\\t({end_ms},{end_ms + 1},\\1c{_c(w_color)})")

            if style.get("isSpecial") and style.get("mode") == "highlight" and w.get("_active"):
                active = style.get("activeRole") or r
                active_scale = 108 if active.get("size", r["size"]) >= r["size"] else 100
                tags.append(f"\\t({reveal},{max(reveal + 1, end_ms)},\\1c{_c(active.get('color', w_color))}\\fscx{active_scale}\\fscy{active_scale})")
                tags.append(f"\\t({max(reveal, end_ms - 70)},{end_ms + 70},\\1c{_c(w_color)}\\fscx100\\fscy100)")

            txt = w["T"]
            parts.append("{" + "".join(tags) + "}" + _esc(txt))
            if i < len(line) - 1:
                if style.get("estateVariant"):
                    space_scale = round(max(12, min(100, 100 * style.get("wordGap", 0.08) / 0.30)))
                    parts.append(f"{{\\fn{gap_name}\\fs{gap_fs}\\b0\\i0\\fsp0\\fscx{space_scale}}} {{\\fscx100}}")
                else:
                    parts.append(f"{{\\fn{gap_name}\\fs{gap_fs}\\b0\\i0}} ")
        out_lines.append("".join(parts))
    return "\\N".join(out_lines)


def build_stack_ass(captions, style, W, H, layer_filter="all"):
    _capdbg_count = 0
    r"""
    Renders stack-layout captions (e.g. Duo presets) with exact glyph bounding box measurement,
    word-by-word stable positioning, and 100% visual parity with canvas preview.
    """
    style = clean_style(style)
    roles = style.get("roles") or {}
    base_role = roles.get("base") or style.get("filler") or {}
    accent_role_def = roles.get("accent") or style.get("key") or {}
    accent2_role_def = roles.get("accent2") or style.get("accent2")
    uppercase = bool(style.get("uppercase", True if accent_role_def.get("upper") else False))
    _ls_mult = max(0.65, min(2.2, float(style.get("lineSpacing") or 1.2) / 1.2))
    ink_gap = float(style.get("inkGap", 0.03)) + (_ls_mult - 1.0) * 0.58
    pos_x = float(style.get("posX", 0.5))
    pos_cycle = style.get("posCycle") or []

    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,0,0,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    norm_caps = []
    for c in captions:
        w_list = c.get("words", [])
        if not w_list and c.get("text"):
            toks = [t for t in c.get("text", "").split() if t]
            dur = max(0.5, float(c.get("end", 1)) - float(c.get("start", 0)))
            step = dur / max(1, len(toks))
            w_list = [{
                "t": t, "word": t,
                "s": float(c.get("start", 0)) + i * step,
                "e": float(c.get("start", 0)) + (i + 1) * step,
                "key": (i == 0)
            } for i, t in enumerate(toks)]
        if not w_list:
            continue
        clean_w = []
        for w in w_list:
            t = str(w.get("t") or w.get("word") or w.get("text") or "").replace("*", "")
            s = float(w.get("s", w.get("start", c.get("start", 0))))
            e = float(w.get("e", w.get("end", c.get("end", s))))
            clean_w.append({
                "t": t,
                "key": bool(w.get("key") or w.get("isKey")),
                "s": s,
                "e": e,
                "color": w.get("color") or w.get("customColor")
            })
        norm_caps.append({
            "start": float(c.get("start", 0)),
            "end": float(c.get("end", 0)),
            "words": clean_w,
            "text": c.get("text", ""),
            "cardVariant": c.get("cardVariant")
        })
    caps = sorted(norm_caps, key=lambda c: c["start"])
    rows = []

    for cap_idx, c in enumerate(caps):
        words = list(c["words"])
        if not words:
            continue
        ev_start = min(float(w.get("s", w.get("start", c["start"]))) for w in words)
        ev_end = max(c["end"], max(float(w.get("e", w.get("end", c["end"]))) for w in words))
        if cap_idx + 1 < len(caps):
            ev_end = min(ev_end, caps[cap_idx + 1]["start"])
        ev_end = max(ev_end, ev_start + 0.25)

        alt = bool(accent2_role_def) and (cap_idx % 2 == 1)
        accent_role = accent2_role_def if alt else accent_role_def

        if len(words) <= 1:
            small_words = []
            big_words = words
        else:
            small_words = words[:-1]
            big_words = [words[-1]]

        up = lambda t: t.upper() if uppercase else t
        small_text = " ".join(up(str(w.get("t") or w.get("word") or w.get("text") or "")) for w in small_words)
        big_text = " ".join(up(str(w.get("t") or w.get("word") or w.get("text") or "")) for w in big_words)

        base_font_file = find_font_file(base_role)
        accent_font_file = find_font_file(accent_role)

        font_scale = float(style.get("fontScale") or 1.0)
        scale_h = (H / 1920.0) * font_scale
        small_size_val = float(base_role.get("size", 62))
        if small_size_val <= 1.0:
            small_size = max(small_size_val * H * font_scale, 62.0 * scale_h)
        else:
            small_size = small_size_val * scale_h

        big_size_val = float(accent_role.get("size", 230))
        if big_size_val <= 1.0:
            big_size = max(big_size_val * H * font_scale, 230.0 * scale_h)
        else:
            big_size = big_size_val * scale_h

        if pos_cycle and len(pos_cycle) > 0:
            pos_y = float(pos_cycle[cap_idx % len(pos_cycle)])
        else:
            pos_y = float(style.get("posY") if style.get("posY") is not None else style.get("position", 0.67))

        is_behind = bool(
            style.get("behindPerson") or
            style.get("depthAccent") or
            (accent_role.get("layer") == "behind") or
            ("(behind)" in str(style.get("name", "")).lower())
        )

        if style.get("id") == "side_by_side_depth" or style.get("layout") == "side_by_side" or style.get("sideBySideDepth"):
            # Bilateral Side-by-Side Head Framing (Reference Video 1:1)
            clean_tokens = [re.sub(r"[^\w$€£%.,'-]", "", str(w.get("t") or w.get("word") or "")).strip() for w in words]
            clean_tokens = [t for t in clean_tokens if t]
            if not clean_tokens:
                continue

            CONNECTORS = {"a", "an", "the", "my", "your", "his", "her", "our", "their", "and", "or", "but", "so", "is", "not", "said", "get", "got", "he", "she", "we", "they", "in", "to", "for", "on", "at", "by", "from"}

            conn_txt = ""
            left_txt = ""
            right_txt = ""

            if len(clean_tokens) == 1:
                t = clean_tokens[0]
                if "/" in t:
                    parts = t.split("/", 1)
                    left_txt, right_txt = parts[0], parts[1]
                elif len(t) >= 6 and not any(c.isdigit() for c in t):
                    mid = len(t) // 2
                    left_txt = t[:mid]
                    right_txt = t[mid:]
                elif any(c.isdigit() for c in t) and any(c.isalpha() for c in t):
                    m = re.match(r"^(\D*)(\d+)(\D*)$", t)
                    if m:
                        left_txt = m.group(1) + m.group(2)
                        right_txt = m.group(3) if m.group(3) else ""
                    else:
                        left_txt = t
                else:
                    left_txt = t
            elif len(clean_tokens) == 2:
                left_txt = clean_tokens[0]
                right_txt = clean_tokens[1]
            elif len(clean_tokens) == 3:
                if clean_tokens[0].lower() in CONNECTORS:
                    conn_txt = clean_tokens[0]
                    left_txt = clean_tokens[1]
                    right_txt = clean_tokens[2]
                else:
                    left_txt = clean_tokens[0]
                    right_txt = clean_tokens[1] + " " + clean_tokens[2]
            else:
                start_i = 0
                if clean_tokens[0].lower() in CONNECTORS:
                    conn_txt = clean_tokens[0]
                    start_i = 1

                key_indices = [ki for ki, kw in enumerate(words) if kw.get("key")]
                if len(key_indices) >= 2:
                    left_txt = clean_tokens[key_indices[0]]
                    right_txt = clean_tokens[key_indices[1]]
                elif len(key_indices) == 1:
                    ki = key_indices[0]
                    left_txt = clean_tokens[ki]
                    right_txt = clean_tokens[ki+1] if ki+1 < len(clean_tokens) else (clean_tokens[ki-1] if ki > 0 else "")
                else:
                    sub_toks = clean_tokens[start_i:]
                    sorted_toks = sorted(enumerate(sub_toks), key=lambda x: (any(c.isdigit() for c in x[1]), len(x[1])), reverse=True)
                    if len(sorted_toks) >= 2:
                        idx1 = sorted_toks[0][0]
                        idx2 = sorted_toks[1][0]
                        if idx1 > idx2:
                            idx1, idx2 = idx2, idx1
                        left_txt = sub_toks[idx1]
                        right_txt = sub_toks[idx2]
                    else:
                        left_txt = sub_toks[0] if sub_toks else clean_tokens[0]
                        right_txt = sub_toks[1] if len(sub_toks) > 1 else ""

            up = lambda x: x.upper() if uppercase else x
            left_txt = up(left_txt)
            right_txt = up(right_txt)
            conn_txt = up(conn_txt)
            sub_text = " ".join(up(w.get("t") or w.get("word") or "") for w in words)

            hl_col = style.get("highlightColor") or "#FFE600"
            base_col = style.get("baseColor") or "#FFFFFF"

            accent_font_file = find_font_file(accent_role)
            base_font_file = find_font_file(base_role)
            accent_font_name, accent_ratio = get_ass_font_info(accent_font_file)
            base_font_name, base_ratio = get_ass_font_info(base_font_file)

            font_scale = float(style.get("fontScale") or 1.0)
            wing_size_raw = H * 0.125 * font_scale
            if len(left_txt) > 5:
                wing_size_raw *= (5.0 / len(left_txt))
            wing_fs = max(24.0, wing_size_raw * accent_ratio)
            conn_fs = max(14.0, wing_fs * 0.32)
            sub_fs = max(18.0, H * 0.046 * font_scale * base_ratio)

            left_x = round(W * 0.22)
            right_x = round(W * 0.78)
            wing_y = round(H * float(style.get("depthAccentY", 0.23)))
            sub_x = round(W * 0.50)
            sub_y = round(H * float(style.get("subtitlePosition", 0.46)))
            conn_y = round(wing_y - wing_fs * 0.54)
            conn_x = round(left_x - wing_fs * 0.15)

            st_ts = ts(ev_start)
            et_ts = ts(ev_end)

            anim_tags = r"\fscx88\fscy88\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,200,0.4,\fscx100\fscy100)"

            if layer_filter in ("depth", "all"):
                left_tags = f"\\an5\\pos({left_x},{wing_y})\\fn{accent_font_name}\\fs{wing_fs:.1f}\\b1\\1c{_c(hl_col)}\\bord3.5\\3c&H000000&\\shad2\\4c&H000000&" + anim_tags
                rows.append(f"Dialogue: 1,{st_ts},{et_ts},Default,,0,0,0,,{{{left_tags}}}{_esc(left_txt)}")

                if right_txt:
                    right_tags = f"\\an5\\pos({right_x},{wing_y})\\fn{accent_font_name}\\fs{wing_fs:.1f}\\b1\\1a&HFF&\\bord4.5\\3c{_c(hl_col)}\\shad0" + anim_tags
                    rows.append(f"Dialogue: 1,{st_ts},{et_ts},Default,,0,0,0,,{{{right_tags}}}{_esc(right_txt)}")

                if conn_txt:
                    conn_tags = f"\\an5\\pos({conn_x},{conn_y})\\fn{accent_font_name}\\fs{conn_fs:.1f}\\b1\\1c{_c(base_col)}\\bord2\\3c&H000000&\\shad1\\4c&H000000&" + anim_tags
                    rows.append(f"Dialogue: 1,{st_ts},{et_ts},Default,,0,0,0,,{{{conn_tags}}}{_esc(conn_txt)}")

            if layer_filter in ("subtitle", "all"):
                sub_tags = f"\\an5\\pos({sub_x},{sub_y})\\fn{base_font_name}\\fs{sub_fs:.1f}\\b1\\1c{_c(base_col)}\\bord3\\3c&H000000&\\shad1.5\\4c&H000000&" + anim_tags
                rows.append(f"Dialogue: 3,{st_ts},{et_ts},Default,,0,0,0,,{{{sub_tags}}}{_esc(sub_text)}")

            continue

        if style.get("id") in ("editorial_depth_stack", "spatial_sandwich_syne", "dimension_story"):
            # Editorial Depth Stack: Big Anchor Word comes first (or user-marked key word),
            # starts immediately at card start so it never disappears fast,
            # and stays Top behind the speaker's head crown (matching reference video).
            key_idx = -1
            for ki, kw in enumerate(words):
                if kw.get("key"):
                    key_idx = ki
                    break
            if key_idx == -1:
                # 1. Check for digits / numbers ($100, 80, 50%) or number words (eighty, million, etc.)
                for ki, kw in enumerate(words):
                    wt = str(kw.get("t") or kw.get("word") or "").lower()
                    if re.search(r"\d+", wt) or re.match(r"^(eighty|eight|nine|ninety|ten|twenty|thirty|forty|fifty|sixty|seventy|hundred|thousand|million|billion|first|second)$", wt):
                        key_idx = ki
                        break
            if key_idx == -1:
                # 2. Pick longest substantive word (excluding short stop words)
                stop_words = {"a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "from", "up", "about", "into", "over", "after", "is", "am", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do", "does", "did", "ko", "ka", "ki", "ke", "par", "se", "hai", "hain", "ho", "aur", "or", "and", "but", "if", "so"}
                best_idx = -1
                max_l = 0
                for ki, kw in enumerate(words):
                    clean = re.sub(r"[^a-zA-Z0-9]", "", str(kw.get("t") or kw.get("word") or "").lower())
                    if clean not in stop_words and len(clean) > max_l:
                        max_l = len(clean)
                        best_idx = ki
                key_idx = best_idx if best_idx != -1 else 0

            hero_word_data = dict(words[key_idx])
            hero_word_data["s"] = ev_start
            hero_w = [hero_word_data]
            supp_w = [words[i] for i in range(len(words)) if i != key_idx]

            slot_mode = style.get("editorialSlotMode") or style.get("editorialPosition") or "alternate"
            if slot_mode == "top":
                slot_is_top = True
            elif slot_mode in ("below", "waist", "torso"):
                slot_is_top = False
            else:
                slot_is_top = (cap_idx % 2 == 0)

            if slot_is_top:
                hero_pos_y = 0.20
                lead_pos_y = max(0.05, hero_pos_y - (big_size + small_size) * 0.46 / H)
                lead_above = True
            else:
                torso_y = float(style.get("depthAccentY", 0.58))
                hero_pos_y = torso_y if torso_y > 0.35 else 0.58
                lead_pos_y = max(0.42, hero_pos_y - (big_size + small_size) * 0.46 / H)
                lead_above = True

            editorial_palettes = [
                "#22C55E", # 0 Emerald Green ("EIGHTY")
                "#7C3AED", # 1 Royal Purple ("THIS", "AND")
                "#2563EB", # 2 Cobalt Blue ("DIRECT", "EASIER")
                "#84CC16", # 3 Acid Lime ("MAKE")
                "#EA580C", # 4 Amber Copper ("MUCH")
                "#E11D48", # 5 Crimson Ruby
                "#14B8A6", # 6 Jade Teal
            ]
            pal_col = editorial_palettes[cap_idx % len(editorial_palettes)]
            ed_hero_role = {**accent_role, "color": pal_col, "layer": "behind" if slot_is_top else "front"}
            ed_base_role = {**base_role, "layer": "front"}

            lay = []
            if lead_above and supp_w:
                top_txt = " ".join(up(w["t"]) for w in supp_w)
                desc_top = {
                    "text": top_txt,
                    "font_file": base_font_file,
                    "size": small_size * 0.92,
                    "track": float(base_role.get("track", 0.0)),
                    "words": supp_w,
                    "role": ed_base_role,
                    "is_hero": False,
                    "is_top": True
                }
                lay += ink_layout.layout_stack([desc_top], W, H, pos_x=pos_x, pos_y=lead_pos_y, ink_gap=ink_gap)

            hero_txt = up(hero_w[0]["t"])
            desc_hero = {
                "text": hero_txt,
                "font_file": accent_font_file,
                "size": big_size,
                "track": float(accent_role.get("track", 0.0)),
                "words": hero_w,
                "role": ed_hero_role,
                "is_hero": True,
                "is_top": False
            }
            lay += ink_layout.layout_stack([desc_hero], W, H, pos_x=pos_x, pos_y=hero_pos_y, ink_gap=ink_gap)

            if not lead_above and supp_w:
                bottom_txt = " ".join(up(w["t"]) for w in supp_w)
                desc_bottom = {
                    "text": bottom_txt,
                    "font_file": base_font_file,
                    "size": small_size * 0.92,
                    "track": float(base_role.get("track", 0.0)),
                    "words": supp_w,
                    "role": ed_base_role,
                    "is_hero": False,
                    "is_top": False
                }
                lay += ink_layout.layout_stack([desc_bottom], W, H, pos_x=pos_x, pos_y=lead_pos_y, ink_gap=ink_gap)
        elif style.get("id") == "editorial_zine_dynamic" or style.get("editorialZineDynamic"):
            # Editorial Zine Dynamic Multi-Variant Storyboard:
            # Universal bottom subtitle pill with karaoke word tracking
            # Dynamic / selectable top or mid cards (hook, zine, stat, none)
            c_variant = c.get("cardVariant") or style.get("cardVariant")
            if not c_variant or c_variant == "auto":
                cycle = ["hook", "zine", "stat", "none"]
                c_variant = cycle[cap_idx % len(cycle)]

            sub_y = 0.84 if c_variant == "stat" else 0.82
            desc_sub = {
                "text": " ".join(str(w.get("t") or w.get("word") or "") for w in words),
                "font_file": base_font_file,
                "size": small_size * 0.95,
                "track": float(base_role.get("track", 0.01)),
                "words": words,
                "role": {**base_role, "color": "#111111", "bold": True},
                "is_hero": False,
                "is_top": False
            }
            lay = ink_layout.layout_stack([desc_sub], W, H, pos_x=pos_x, pos_y=sub_y, ink_gap=ink_gap)

            if c_variant != "none":
                key_idx = -1
                for ki, kw in enumerate(words):
                    if kw.get("key"):
                        key_idx = ki
                        break
                if key_idx == -1:
                    stop_words = {"a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "from", "and", "or", "is", "am", "are", "was", "were", "it", "this", "that", "you", "your"}
                    best_idx = 0
                    max_l = 0
                    for ki, kw in enumerate(words):
                        clean = re.sub(r"[^a-zA-Z0-9]", "", str(kw.get("t") or kw.get("word") or "").lower())
                        if clean not in stop_words and len(clean) > max_l:
                            max_l = len(clean)
                            best_idx = ki
                    key_idx = best_idx

                hero_w = [words[key_idx]]
                before_w = words[:key_idx]
                after_w = words[key_idx + 1:]

                if c_variant == "hook":
                    hook_y = 0.16
                    lead_txt = " ".join(str(w.get("t") or w.get("word") or "") for w in before_w) if before_w else "RULE 01 // HOOK"
                    hero_txt = str(hero_w[0].get("t") or hero_w[0].get("word") or "").upper()
                    desc_hook_top = {
                        "text": lead_txt.upper(),
                        "font_file": find_font_file({"font": "Space Mono"}),
                        "size": max(24.0 * scale_h, small_size * 0.60),
                        "track": 0.04,
                        "words": before_w if before_w else hero_w,
                        "role": {"color": "#2E2A25", "bold": True},
                        "is_hero": False,
                        "is_top": True
                    }
                    desc_hook_main = {
                        "text": hero_txt,
                        "font_file": find_font_file({"font": "Playfair Display", "italic": True}),
                        "size": max(54.0 * scale_h, big_size * 0.70),
                        "track": 0.01,
                        "words": hero_w,
                        "role": {"color": "#181614", "bold": True, "italic": True},
                        "is_hero": True,
                        "is_top": False
                    }
                    card_lay = ink_layout.layout_stack([desc_hook_top, desc_hook_main], W, H, pos_x=pos_x, pos_y=hook_y, ink_gap=ink_gap)
                    lay = card_lay + lay

                elif c_variant == "zine":
                    badge_y = 0.18
                    script_txt = " ".join(str(w.get("t") or w.get("word") or "") for w in before_w) if before_w else "The real secret"
                    block_txt = str(hero_w[0].get("t") or hero_w[0].get("word") or "").upper()
                    desc_zine_script = {
                        "text": script_txt,
                        "font_file": find_font_file({"font": "Yellowtail"}),
                        "size": max(28.0 * scale_h, small_size * 0.72),
                        "track": 0.01,
                        "words": before_w if before_w else hero_w,
                        "role": {"color": "#FAF6ED", "bold": False, "italic": True},
                        "is_hero": False,
                        "is_top": True
                    }
                    desc_zine_block = {
                        "text": block_txt,
                        "font_file": find_font_file({"font": "Anton"}),
                        "size": max(72.0 * scale_h, big_size * 0.85),
                        "track": 0.03,
                        "words": hero_w,
                        "role": {"color": "#FFFFFF", "bold": True},
                        "is_hero": True,
                        "is_top": False
                    }
                    card_lay = ink_layout.layout_stack([desc_zine_script, desc_zine_block], W, H, pos_x=pos_x, pos_y=badge_y, ink_gap=ink_gap)
                    lay = card_lay + lay

                elif c_variant == "stat":
                    stat_y = 0.63
                    stat_step = f"STEP {cap_idx + 1:02d}"
                    stat_txt = str(hero_w[0].get("t") or hero_w[0].get("word") or "").upper()
                    desc_stat_tag = {
                        "text": stat_step,
                        "font_file": find_font_file({"font": "Space Mono"}),
                        "size": max(22.0 * scale_h, small_size * 0.55),
                        "track": 0.04,
                        "words": [hero_w[0]],
                        "role": {"color": "#1A1816", "bold": True},
                        "is_hero": False,
                        "is_top": True
                    }
                    desc_stat_main = {
                        "text": stat_txt,
                        "font_file": find_font_file({"font": "Montserrat"}),
                        "size": max(50.0 * scale_h, big_size * 0.65),
                        "track": 0.01,
                        "words": hero_w,
                        "role": {"color": "#FFFFFF", "bold": True},
                        "is_hero": True,
                        "is_top": False
                    }
                    card_lay = ink_layout.layout_stack([desc_stat_tag, desc_stat_main], W, H, pos_x=pos_x, pos_y=stat_y, ink_gap=ink_gap)
                    lay = card_lay + lay
        elif is_behind:
            hero_y = float(style.get("depthAccentY", 0.25))
            font_span = (big_size + small_size) * 0.5 / H + 0.008
            default_top = round(hero_y - font_span, 3)
            top_y = float(style.get("topY", default_top))
            sub_y = float(style.get("subtitlePosition", 0.72))

            if len(words) >= 3:
                if len(words) == 3:
                    top_w = [words[0]]
                    hero_w = [words[1]]
                    bottom_w = [words[2]]
                else:
                    mid = len(words) // 2
                    key_idx = -1
                    for ki, kw in enumerate(words):
                        if kw.get("key") and 0 < ki < len(words) - 1:
                            key_idx = ki
                            break
                    if key_idx == -1:
                        key_idx = mid
                    top_w = words[:key_idx]
                    hero_w = [words[key_idx]]
                    bottom_w = words[key_idx + 1:]
            elif len(words) == 2:
                top_w = [words[0]]
                hero_w = [words[1]]
                bottom_w = []
            else:
                top_w = []
                hero_w = words
                bottom_w = []

            lay = []
            if top_w:
                top_txt = " ".join(up(w["t"]) for w in top_w)
                desc_top = {
                    "text": top_txt,
                    "font_file": base_font_file,
                    "size": small_size * 0.92,
                    "track": float(base_role.get("track", 0.0)),
                    "words": top_w,
                    "role": base_role,
                    "is_hero": False,
                    "is_top": True
                }
                lay += ink_layout.layout_stack([desc_top], W, H, pos_x=pos_x, pos_y=top_y, ink_gap=ink_gap)

            if hero_w:
                hero_txt = " ".join(up(w["t"]) for w in hero_w)
                desc_hero = {
                    "text": hero_txt,
                    "font_file": accent_font_file,
                    "size": big_size,
                    "track": float(accent_role.get("track", 0.0)),
                    "words": hero_w,
                    "role": accent_role,
                    "is_hero": True,
                    "is_top": False
                }
                lay += ink_layout.layout_stack([desc_hero], W, H, pos_x=pos_x, pos_y=hero_y, ink_gap=ink_gap)

            if bottom_w:
                bottom_txt = " ".join(up(w["t"]) for w in bottom_w)
                desc_bottom = {
                    "text": bottom_txt,
                    "font_file": base_font_file,
                    "size": max(small_size, 80.0 * scale_h),
                    "track": float(base_role.get("track", 0.0)),
                    "words": bottom_w,
                    "role": base_role,
                    "is_hero": False,
                    "is_top": False
                }
                lay += ink_layout.layout_stack([desc_bottom], W, H, pos_x=pos_x, pos_y=sub_y, ink_gap=ink_gap)
        else:
            if style.get("dubaiLuxuryStack") or style.get("id") == "dubai_luxury_stack":
                accent2_role = (style.get("roles") or {}).get("accent2") or style.get("accent2") or accent_role
                accent2_font_file = find_font_file(accent2_role)
                accent2_size = float(accent2_role.get("size", 104))
                if accent2_size <= 1.0:
                    accent2_size = max(accent2_size * H * font_scale, 104.0 * scale_h)
                else:
                    accent2_size = accent2_size * scale_h

                hero_col = style.get("highlightColor") or accent_role.get("color") or "#FFC72C"
                line_spacing_mult = max(0.65, min(2.2, float(style.get("lineSpacing") or 1.2) / 1.2))

                def _stack_dubai_entries(entries):
                    measured = []
                    for desc_item, x_align in entries:
                        res = ink_layout.layout_stack([desc_item], W, H, pos_x=x_align, pos_y=pos_y, ink_gap=0.0)
                        if res:
                            measured.append(res[0])
                    if not measured:
                        return []
                    heights = [max(o["size"] * 0.85, float(o.get("asc") or o["size"] * 0.72) + float(o.get("desc") or o["size"] * 0.14)) for o in measured]
                    gaps = []
                    for idx_g in range(1, len(measured)):
                        max_adj = max(measured[idx_g - 1]["size"], measured[idx_g]["size"])
                        raw_g = round(max_adj * (0.28 * line_spacing_mult + (line_spacing_mult - 1.0) * 0.40))
                        gaps.append(max(round(max_adj * 0.14), raw_g))
                    total_h = sum(heights) + sum(gaps)
                    cur_y = max(H * 0.08, min(H * 0.92 - total_h, pos_y * H - total_h * 0.5))
                    for idx_m, o in enumerate(measured):
                        if idx_m > 0:
                            cur_y += gaps[idx_m - 1]
                        asc = float(o.get("asc") or o["size"] * 0.72)
                        h_val = heights[idx_m]
                        half_w = float(o.get("width") or o["size"] * 2.0) * 0.5
                        o["x"] = max(W * 0.04 + half_w, min(W * 0.96 - half_w, float(o["x"])))
                        o["ink_top"] = round(cur_y)
                        o["baseline"] = round(cur_y + asc)
                        o["ink_bottom"] = round(cur_y + h_val)
                        o["y"] = round((o["ink_top"] + o["ink_bottom"]) * 0.5)
                        cur_y += h_val
                    return measured

                if len(words) >= 3:
                    key_idx = -1
                    for ki in range(len(words) - 1, -1, -1):
                        if words[ki].get("key"):
                            key_idx = ki
                            break
                    if key_idx == -1:
                        key_idx = len(words) - 1

                    w_key = [words[key_idx]]
                    rem_words = [w for wi, w in enumerate(words) if wi != key_idx]
                    w_impact = [rem_words[0]]
                    w_conn = rem_words[1:]
                    slot_entries = []
                    desc_top = {
                        "text": " ".join(str(w.get("t") or w.get("word") or "").lower() for w in w_impact),
                        "font_file": accent2_font_file,
                        "size": accent2_size,
                        "track": float(accent2_role.get("track", -0.03)),
                        "words": w_impact,
                        "role": {**accent2_role, "color": "#FFFFFF", "lower": True, "upper": False},
                        "is_hero": False
                    }
                    slot_entries.append((desc_top, 0.42))
                    if w_conn:
                        desc_mid = {
                            "text": " ".join(str(w.get("t") or w.get("word") or "") for w in w_conn),
                            "font_file": base_font_file,
                            "size": max(small_size, 80.0 * scale_h),
                            "track": float(base_role.get("track", -0.01)),
                            "words": w_conn,
                            "role": {**base_role, "color": "#FFFFFF"},
                            "is_hero": False
                        }
                        slot_entries.append((desc_mid, 0.50))
                    desc_bot = {
                        "text": " ".join(str(w.get("t") or w.get("word") or "").upper() for w in w_key),
                        "font_file": accent_font_file,
                        "size": big_size,
                        "track": float(accent_role.get("track", -0.02)),
                        "words": w_key,
                        "role": {**accent_role, "color": hero_col},
                        "is_hero": True
                    }
                    slot_entries.append((desc_bot, 0.57))
                    lay = _stack_dubai_entries(slot_entries)
                elif len(words) == 2:
                    key_idx = 0 if words[0].get("key") else 1
                    w_key = [words[key_idx]]
                    w_top = [words[1 if key_idx == 0 else 0]]
                    desc_top = {
                        "text": str(w_top[0].get("t") or w_top[0].get("word") or "").lower(),
                        "font_file": accent2_font_file,
                        "size": accent2_size,
                        "track": float(accent2_role.get("track", -0.03)),
                        "words": w_top,
                        "role": {**accent2_role, "color": "#FFFFFF", "lower": True, "upper": False},
                        "is_hero": False
                    }
                    desc_bot = {
                        "text": str(w_key[0].get("t") or w_key[0].get("word") or "").upper(),
                        "font_file": accent_font_file,
                        "size": big_size,
                        "track": float(accent_role.get("track", -0.02)),
                        "words": w_key,
                        "role": {**accent_role, "color": hero_col},
                        "is_hero": True
                    }
                    lay = _stack_dubai_entries([(desc_top, 0.42), (desc_bot, 0.57)])
                else:
                    desc_mid = {
                        "text": str(words[0].get("t") or words[0].get("word") or "").upper(),
                        "font_file": accent_font_file,
                        "size": big_size,
                        "track": float(accent_role.get("track", -0.02)),
                        "words": words,
                        "role": {**accent_role, "color": hero_col},
                        "is_hero": True
                    }
                    lay += ink_layout.layout_stack([desc_mid], W, H, pos_x=0.50, pos_y=pos_y, ink_gap=ink_gap)
            else:
                lines_in = []
                if small_words:
                    lines_in.append({
                        "text": small_text,
                        "font_file": base_font_file,
                        "size": small_size,
                        "track": float(base_role.get("track", 0.0)),
                        "words": small_words,
                        "role": base_role,
                        "is_hero": False
                    })
                if big_words:
                    lines_in.append({
                        "text": big_text,
                        "font_file": accent_font_file,
                        "size": big_size,
                        "track": float(accent_role.get("track", 0.0)),
                        "words": big_words,
                        "role": accent_role,
                        "is_hero": True
                    })
                lay = ink_layout.layout_stack(lines_in, W, H, pos_x=pos_x, pos_y=pos_y, ink_gap=ink_gap)

        for line_idx, o in enumerate(lay):
            if layer_filter == "depth" and not o["is_hero"]:
                continue
            if layer_filter == "subtitle" and o["is_hero"]:
                continue

            font_name, ratio = get_ass_font_info(o["font_file"])
            ass_fs = o["size"] * ratio
            if _capdbg_count < 12:
                _capdbg_count += 1
                print(f"[CAPDBG-SRV] W={W} H={H} lineSpacing={style.get('lineSpacing')} fontScale={style.get('fontScale')} text={o['text']!r} size={o['size']:.1f} ratio={ratio} ass_fs={ass_fs:.1f} font={font_name}", flush=True)
            fsp = o["track"] * o["size"]

            r = o["role"]
            is_hero = o["is_hero"]

            user_hl = style.get("highlightColor") or (style.get("highlight") or {}).get("color")
            user_base = style.get("baseColor")
            grad_colors = get_gradient_colors(r, style)

            if style.get("id") == "spatial_sandwich_syne" and is_hero:
                col = r.get("color") or user_hl or "#0052FF"
            elif style.get("id") == "editorial_depth_stack" and is_hero:
                col = r.get("color") or user_hl or "#22C55E"
            elif is_hero:
                col = user_hl or r.get("color") or (grad_colors[-1] if grad_colors else "#FFE600")
            else:
                col = user_base or r.get("color") or style.get("color") or "#FFFFFF"

            bold = 1 if (r.get("bold") or r.get("weight", 500) >= 700) else 0
            italic = 1 if r.get("italic") else 0
            outline_mode = style.get("outlineMode")
            if outline_mode == "none":
                outline_px = 0.0
                outline_col = "#000000"
            elif outline_mode == "glow":
                outline_px = max(2.0, round(o["size"] * 0.06, 1))
                outline_col = user_hl or "#FFE600"
            else:
                outline_val = float(r.get("outline", 0))
                if outline_val > 0:
                    outline_px = max(2.0, round(outline_val * (o["size"] / 70.0), 1))
                else:
                    outline_px = max(2.5, round(o["size"] * (0.08 if is_hero else 0.06), 1))
                outline_col = r.get("outlineColor", "#000000")

            anim_name = str(o["role"].get("enter") or style.get("animation") or style.get("anim") or "pop").lower()

            # Word-by-word measurement and placement along line
            line_words = o["words"]
            measured = []
            for w in line_words:
                txt = up(w["t"])
                if o.get("role", {}).get("upper"):
                    txt = txt.upper()
                elif o.get("role", {}).get("lower"):
                    txt = txt.lower()
                we = ink_layout.ink_extents(o["font_file"], txt, o["size"], o["track"])
                measured.append({
                    "w": w,
                    "txt": txt,
                    "width": we["width"],
                })

            min_space = 0.16 * o["size"]
            space_extent = ink_layout.ink_extents(o["font_file"], " ", o["size"], o["track"])
            space_w = max(min_space, space_extent["width"])
            total_line_w = sum(m["width"] for m in measured) + max(0, len(measured) - 1) * space_w

            cur_x = o["x"] - total_line_w / 2.0

            is_pill_preset = bool(
                style.get("acidVoltTicker") or style.get("id") == "acid_volt_ticker" or
                style.get("holoAuraPill") or style.get("id") == "holo_aura_pill" or
                style.get("analogFilmStrip") or style.get("id") == "espresso_analog_film" or
                style.get("editorialZineDynamic") or style.get("id") == "editorial_zine_dynamic" or
                style.get("id") in ("box_pop", "yellow_box") or
                style.get("category") == "box" or
                style.get("box") or
                (style.get("highlight", {}) and style.get("highlight", {}).get("mode") == "box") or
                (style.get("pill") and style.get("id") not in ("torn_zine_cutout", "porcelain_editorial_ribbon"))
            )
            if is_pill_preset:
                if style.get("acidVoltTicker") or style.get("id") == "acid_volt_ticker":
                    pill_bg = style.get("highlightColor") or "#D4FF00"
                    pill_fg = "#0A0D14"
                elif style.get("holoAuraPill") or style.get("id") == "holo_aura_pill":
                    pill_bg = style.get("highlightColor") or "#CFFAFE"
                    pill_fg = "#0F172A"
                elif style.get("analogFilmStrip") or style.get("id") == "espresso_analog_film":
                    pill_bg = style.get("highlightColor") or "#B45309"
                    pill_fg = "#FFF7E6"
                elif style.get("editorialZineDynamic") or style.get("id") == "editorial_zine_dynamic":
                    pill_bg = "#FAF6ED"
                    pill_fg = "#111111"
                else:
                    pill_bg = style.get("highlightColor") or "#FFE600"
                    pill_fg = "#111111"

            for m_idx, m in enumerate(measured):
                w = m["w"]
                txt = m["txt"]
                w_w = m["width"]
                word_cx = cur_x + w_w / 2.0
                cur_x += w_w + space_w

                w_start = float(w.get("s", ev_start))
                w_start = max(ev_start, min(ev_end - 0.05, w_start))
                w_st_ts = ts(w_start)
                w_end_ts = ts(ev_end)

                if anim_name == "slide-up":
                    pos_tag = f"\\move({word_cx:.1f},{o['ass_y'] + 28:.1f},{word_cx:.1f},{o['ass_y']:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-down":
                    pos_tag = f"\\move({word_cx:.1f},{o['ass_y'] - 28:.1f},{word_cx:.1f},{o['ass_y']:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-left":
                    pos_tag = f"\\move({word_cx + 32:.1f},{o['ass_y']:.1f},{word_cx:.1f},{o['ass_y']:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-right":
                    pos_tag = f"\\move({word_cx - 32:.1f},{o['ass_y']:.1f},{word_cx:.1f},{o['ass_y']:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "zoom":
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx50\fscy50\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,200,0.4,\fscx100\fscy100)"]
                elif anim_name == "flip":
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx8\fscy96\alpha&HFF&\t(0,65,\alpha&H00&)\t(0,160,\fscx100\fscy100)"]
                elif anim_name == "glow":
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx92\fscy92\alpha&HFF&\t(0,150,\alpha&H00&)\t(0,200,\fscx100\fscy100)"]
                elif anim_name == "fade":
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\alpha&HFF&\t(0,200,\alpha&H00&)"]
                elif anim_name in ("none", "static"):
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx100\fscy100"]
                elif anim_name == "bounce":
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx78\fscy78\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,110,\fscx112\fscy112)\t(110,210,\fscx100\fscy100)"]
                else:  # pop
                    pos_tag = f"\\pos({word_cx:.1f},{o['ass_y']:.1f})"
                    anim_tags = [r"\fscx84\fscy84\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,200,0.4,\fscx100\fscy100)"]

                word_color = w.get("color") or col
                tags = [
                    r"\an2",
                    pos_tag,
                    f"\\fn{font_name}",
                    f"\\fs{ass_fs:.1f}",
                    f"\\fsp{fsp:.2f}",
                    f"\\b{bold}",
                    f"\\i{italic}",
                    f"\\1c{_c(word_color)}",
                ]
                if style.get("id") == "spatial_sandwich_syne" and is_hero:
                    # Translucent organic texture blend (~85% fill opacity so background video bleeds through)
                    tags.append(r"\1a&H24&")
                elif style.get("id") == "editorial_depth_stack" and is_hero:
                    # Calculate exact hex alpha from see-through opacity (default ~78% opacity -> 22% see-through)
                    op_val = float(style.get("editorialOpacity", style.get("blendOpacity", 0.78)))
                    op_val = max(0.2, min(1.0, op_val))
                    alpha_hex = int(round((1.0 - op_val) * 255))
                    tags.append(f"\\1a&H{alpha_hex:02X}&")
                if outline_px > 0:
                    tags += [f"\\bord{outline_px:.1f}", f"\\3c{_c(outline_col)}"]
                else:
                    tags.append(r"\bord0")
                shad_val = float(r.get("shadow", 0))
                if shad_val > 0:
                    shad_px = max(1.0, round(shad_val * (o["size"] / 70.0) * 0.4, 1))
                    shad_col = _c(r.get("shadowColor", "#000000"))
                    tags += [f"\\shad{shad_px:.1f}", f"\\4c{shad_col}"]
                else:
                    tags.append(r"\shad0")
                tags += anim_tags

                if is_pill_preset:
                    # Active Word-by-Word Box / Pill Karaoke:
                    # Box wraps this specific word during its spoken window, hopping word-by-word
                    box_start = ev_start if m_idx == 0 else w_start
                    if m_idx + 1 < len(measured):
                        w_word_end = float(measured[m_idx + 1]["w"].get("s", w_start + 0.35))
                    else:
                        w_word_end = ev_end
                    w_word_end = max(box_start + 0.12, min(ev_end, w_word_end))
                    box_st_ts = ts(box_start)
                    box_end_ts = ts(w_word_end)

                    box_cy = o['ass_y'] - o['size'] * 0.42
                    box_pos_tag = f"\\pos({word_cx:.1f},{box_cy:.1f})"
                    pad_x = max(8.0, round(o['size'] * 0.28, 1))
                    bw = round(w_w + pad_x * 2.0, 1)
                    bh = round(o['size'] * 1.32, 1)
                    x1 = -round(bw / 2.0, 1)
                    y1 = -round(bh / 2.0, 1)
                    x2 = round(bw / 2.0, 1)
                    y2 = round(bh / 2.0, 1)
                    box_draw = f"m {x1} {y1} l {x2} {y1} l {x2} {y2} l {x1} {y2}"
                    box_tags = [
                        r"\an5",
                        box_pos_tag,
                        r"\p1",
                        f"\\1c{_c(pill_bg)}",
                        r"\bord0",
                        r"\shad1.5\4c&H000000&",
                    ] + anim_tags
                    # 1. Box background on Layer 0 during word spoken duration
                    rows.append(f"Dialogue: 0,{box_st_ts},{box_end_ts},Default,,0,0,0,,{{{ ''.join(box_tags) }}}{box_draw}")

                    # 2. Box text on Layer 1 on top of box
                    pill_tags = [
                        r"\an2",
                        pos_tag,
                        f"\\fn{font_name}",
                        f"\\fs{ass_fs:.1f}",
                        f"\\fsp{fsp:.2f}",
                        f"\\b{bold}",
                        f"\\i{italic}",
                        f"\\1c{_c(pill_fg)}",
                        r"\bord0",
                        r"\shad0",
                    ] + anim_tags
                    rows.append(f"Dialogue: 1,{box_st_ts},{box_end_ts},Default,,0,0,0,,{{{ ''.join(pill_tags) }}}{_esc(txt)}")

                    # 3. Base text after word spoken duration until caption end
                    if w_word_end < ev_end - 0.02:
                        rows.append(f"Dialogue: 0,{box_end_ts},{w_end_ts},Default,,0,0,0,,{{{ ''.join(tags) }}}{_esc(txt)}")
                else:
                    rows.append(f"Dialogue: {line_idx},{w_st_ts},{w_end_ts},Default,,0,0,0,,{{{ ''.join(tags) }}}{_esc(txt)}")

    return header + "\n".join(rows) + "\n"
def build_depth_ass(captions, style, W, H):
    """Return a large behind-person keyword and readable foreground subtitle."""
    base = clean_style(style)
    if (base.get("sideBySideDepth") or base.get("layout") == "side_by_side" or base.get("behindPerson") or base.get("depthAccent") or base.get("layout") == "stack" or base.get("isDuo") or (base.get("isSpecial") and base.get("mode") == "emphasis")):
        return build_stack_ass(captions, base, W, H, layer_filter="depth"), build_stack_ass(captions, base, W, H, layer_filter="subtitle")
    if base.get("estateVariant"):
        line_style = copy.deepcopy(base)
        line_style["layout"] = "line"
        # Keep the rendered word at the same vertical position used by the
        # editor preview (the general subtitle position is lower on the screen).
        line_style["position"] = base.get("depthAccentY", base["position"])
        behind_caps, front_caps = [], []
        for cap in captions:
            cap_words = []
            for word in cap.get("words", []):
                item = dict(word)
                item["key"] = False
                cap_words.append(item)
            if cap_words:
                cap_words[-1]["key"] = True
                behind_words = [dict(word, _hiddenLayer=(i != len(cap_words) - 1)) for i, word in enumerate(cap_words)]
                front_words = [dict(word, _hiddenLayer=(i == len(cap_words) - 1)) for i, word in enumerate(cap_words)]
                behind_caps.append({**cap, "words": behind_words})
                front_caps.append({**cap, "words": front_words})
        return build_ass(behind_caps, line_style, W, H), build_ass(front_caps, line_style, W, H)
    if base.get("isSpecial") and base.get("mode") == "highlight":
        line_style = copy.deepcopy(base)
        line_style["layout"] = "line"
        line_style["animation"] = "none"
        line_caps = []
        for cap in captions:
            words = []
            for word in cap.get("words", []):
                item = dict(word)
                item["key"] = False
                item["_active"] = True
                words.append(item)
            if words:
                line_caps.append({**cap, "words": words})
        return build_ass([], line_style, W, H), build_ass(line_caps, line_style, W, H)

    hero_style = copy.deepcopy(base)
    hero_style["position"] = base.get("depthAccentY", 0.41)
    hero_style["layout"] = "line"
    hero_style["depthAccent"] = True
    hero_style["scaleX"] = 1.10
    hero_style["key"]["size"] = base.get("depthAccentSize", 0.22)
    hero_style["position"] = max(0.05, min(0.95, hero_style["position"]))
    hero_style["key"]["upper"] = True
    hero_caps, subtitle_caps = [], []

    subtitle_style = copy.deepcopy(base)
    subtitle_style["position"] = base.get("subtitlePosition", 0.76)
    subtitle_style["layout"] = "line"
    subtitle_style["key"] = copy.deepcopy(subtitle_style["filler"])
    subtitle_style["key"]["size"] = base.get("subtitleSize", 0.058)
    subtitle_style["filler"]["size"] = base.get("subtitleSize", 0.058)
    subtitle_style["position"] = max(0.05, min(0.95, subtitle_style["position"]))
    subtitle_style["key"]["upper"] = True
    subtitle_style["filler"]["upper"] = True
    subtitle_style["palette"] = [c for c in (base.get("big", {}).get("fill", {}).get("colors", []) or [base["highlightColor"]]) if isinstance(c, str) and c.startswith("#")]

    for cap_index, cap in enumerate(captions):
        words = cap.get("words", [])
        if not words:
            continue
        hero = dict(words[-1]); hero["key"] = True
        if base.get("accent2") and cap_index % 2:
            hero["_role"] = "accent2"
        hero_caps.append({**cap, "words": [hero]})
        if len(words) > 1:
            subtitle_words = []
            for index, word in enumerate(words[:-1]):
                item = dict(word); item["key"] = index % 2 == 1
                subtitle_words.append(item)
            subtitle_caps.append({**cap, "words": subtitle_words})
    return build_ass(hero_caps, hero_style, W, H), build_ass(subtitle_caps, subtitle_style, W, H)


def build_ass(captions, style, W, H):
    """captions: list of {'start','end','words':[{'t','key','s','e'}]} already on the OUTPUT timeline."""
    style = clean_style(style)
    if style.get("layout") in ("stack", "side_by_side") or style.get("sideBySideDepth") or style.get("isDuo") or (style.get("isSpecial") and style.get("mode") == "emphasis"):
        return build_stack_ass(captions, style, W, H, layer_filter="all")

    k_role = style.get("key") or {}
    f_role = style.get("filler") or {}
    font_file = find_font_file(k_role if k_role.get("font") else f_role)
    font_name, ratio = get_ass_font_info(font_file)
    f_font_file = find_font_file(f_role) if f_role.get("font") else font_file
    f_font_name, f_ratio = get_ass_font_info(f_font_file)

    scale = max(260.0, min(W, H)) / 1080.0
    base_fs = float(style.get("fontSize") or f_role.get("size") or k_role.get("size") or 0.082)
    if base_fs <= 1.0:
        fs = max(18.0, round(1080.0 * scale * base_fs * float(style.get("fontScale", 1.0))))
    else:
        fs = max(18.0, round(base_fs * scale * float(style.get("fontScale", 1.0))))

    ass_fs = fs * ratio
    f_base_fs = float(f_role.get("size") or base_fs)
    f_fs = max(18.0, round((1080.0 * scale * f_base_fs if f_base_fs <= 1.0 else f_base_fs * scale) * float(style.get("fontScale", 1.0)))) if f_role.get("size") else fs
    f_ass_fs = f_fs * f_ratio
    k_base_fs = float(k_role.get("size") or base_fs)
    k_fs = max(18.0, round((1080.0 * scale * k_base_fs if k_base_fs <= 1.0 else k_base_fs * scale) * float(style.get("fontScale", 1.0)))) if k_role.get("size") else fs
    k_ass_fs = k_fs * ratio
    leading = 1.18
    line_h = max(fs, k_fs, f_fs) * leading

    highlight_col = style.get("highlightColor") or k_role.get("color") or "#FFE600"
    base_col = style.get("baseColor") or f_role.get("color") or "#FFFFFF"
    anim_name = str(style.get("animation") or style.get("anim") or "pop").lower()

    pos_y_pct = float(style.get("position", 0.68))
    c_y = int(H * pos_y_pct)

    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,0,0,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    norm_caps = []
    for c in captions:
        w_list = c.get("words", [])
        if not w_list and c.get("text"):
            toks = [t for t in c.get("text", "").split() if t]
            dur = max(0.5, float(c.get("end", 1)) - float(c.get("start", 0)))
            step = dur / max(1, len(toks))
            w_list = [{
                "t": t, "word": t,
                "s": float(c.get("start", 0)) + i * step,
                "e": float(c.get("start", 0)) + (i + 1) * step,
                "key": (i == 0)
            } for i, t in enumerate(toks)]
        if not w_list:
            continue
        clean_w = []
        for w in w_list:
            t = str(w.get("t") or w.get("word") or w.get("text") or "").replace("*", "")
            s = float(w.get("s", w.get("start", c.get("start", 0))))
            e = float(w.get("e", w.get("end", c.get("end", s))))
            clean_w.append({
                "t": t,
                "key": bool(w.get("key") or w.get("isKey")),
                "s": s,
                "e": e,
                "color": w.get("color") or w.get("customColor")
            })
        norm_caps.append({
            "start": float(c.get("start", 0)),
            "end": float(c.get("end", 0)),
            "words": clean_w,
            "text": c.get("text", ""),
            "cardVariant": c.get("cardVariant")
        })
    caps = sorted(norm_caps, key=lambda c: c["start"])
    rows = []

    for cap_idx, c in enumerate(caps):
        words = list(c["words"])
        if not words:
            continue
        ev_start = min(w["s"] for w in words)
        ev_end = max(c["end"], max(w["e"] for w in words))
        if cap_idx + 1 < len(caps):
            ev_end = min(ev_end, caps[cap_idx + 1]["start"])
        ev_end = max(ev_end, ev_start + 0.25)

        if len(words) <= 3:
            lines = [words]
        else:
            mid = math.ceil(len(words) / 2)
            lines = [words[:mid], words[mid:]]

        total_h = len(lines) * line_h
        start_y = c_y - (total_h / 2.0) + (line_h / 2.0)

        for line_idx, line_words in enumerate(lines):
            line_y = start_y + line_idx * line_h

            measured = []
            for w in line_words:
                is_key = bool(w["key"])
                role = k_role if is_key else f_role
                is_upper = role.get("upper", True if is_key else False)
                txt = w["t"].upper() if is_upper else w["t"]
                w_ff = font_file if is_key else f_font_file
                w_fn = font_name if is_key else f_font_name
                w_fs_val = k_fs if is_key else f_fs
                w_ass_val = k_ass_fs if is_key else f_ass_fs
                we = ink_layout.ink_extents(w_ff, txt, w_fs_val)
                measured.append({
                    "w": w,
                    "txt": txt,
                    "is_key": is_key,
                    "width": we["width"],
                    "font_name": w_fn,
                    "ass_fs": w_ass_val,
                })

            space_extent = ink_layout.ink_extents(f_font_file, " ", f_fs)
            space_w = max(f_fs * 0.28, space_extent["width"])
            total_line_w = sum(m["width"] for m in measured) + max(0, len(measured) - 1) * space_w

            if style.get("align") == "left":
                cur_x = W * 0.09
            elif style.get("align") == "right":
                cur_x = W * 0.91 - total_line_w
            else:
                cur_x = (W - total_line_w) / 2.0

            for m_idx, m in enumerate(measured):
                w = m["w"]
                txt = m["txt"]
                is_key = m["is_key"]
                w_w = m["width"]
                word_cx = cur_x + w_w / 2.0
                cur_x += w_w + space_w

                w_start = float(w.get("s", ev_start))
                w_start = max(ev_start, min(ev_end - 0.05, w_start))
                w_st_ts = ts(w_start)
                w_end_ts = ts(ev_end)

                w_custom_col = w.get("color")
                if w_custom_col:
                    col = w_custom_col
                elif is_key:
                    k_grad = get_gradient_colors(k_role, style)
                    col = highlight_col or (k_grad[-1] if k_grad else "#FFE600")
                else:
                    f_grad = get_gradient_colors(f_role, style)
                    col = base_col or (f_grad[0] if f_grad else "#FFFFFF")
                # Check preset explicit stroke/outline
                role_dict = k_role if is_key else f_role
                explicit_stroke = role_dict.get("stroke") or role_dict.get("outline") or style.get("stroke")
                if style.get("outlineMode") == "none":
                    outline_px = 0.0
                elif explicit_stroke:
                    outline_val = float(explicit_stroke.get("w", 0.03)) if isinstance(explicit_stroke, dict) else float(explicit_stroke or 0)
                    outline_px = max(1.0, round(fs * outline_val, 1))
                else:
                    # Clean modern text without forced muddy black outlines
                    outline_px = 0.0

                outline_col = role_dict.get("outlineColor") or (explicit_stroke.get("color") if isinstance(explicit_stroke, dict) else None) or "#000000"

                bold = 1 if (role_dict.get("bold") or role_dict.get("weight", 700) >= 700) else 0
                italic = 1 if role_dict.get("italic") else 0

                if anim_name == "slide-up":
                    pos_tag = f"\\move({word_cx:.1f},{line_y + 28:.1f},{word_cx:.1f},{line_y:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-down":
                    pos_tag = f"\\move({word_cx:.1f},{line_y - 28:.1f},{word_cx:.1f},{line_y:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-left":
                    pos_tag = f"\\move({word_cx + 32:.1f},{line_y:.1f},{word_cx:.1f},{line_y:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "slide-right":
                    pos_tag = f"\\move({word_cx - 32:.1f},{line_y:.1f},{word_cx:.1f},{line_y:.1f},0,200)"
                    anim_tags = [r"\alpha&HFF&\t(0,40,\alpha&H00&)"]
                elif anim_name == "zoom":
                    pos_tag = f"\\pos({word_cx:.1f},{line_y:.1f})"
                    anim_tags = [r"\fscx50\fscy50\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,200,0.4,\fscx100\fscy100)"]
                elif anim_name == "fade":
                    pos_tag = f"\\pos({word_cx:.1f},{line_y:.1f})"
                    anim_tags = [r"\alpha&HFF&\t(0,200,\alpha&H00&)"]
                elif anim_name in ("none", "static"):
                    pos_tag = f"\\pos({word_cx:.1f},{line_y:.1f})"
                    anim_tags = [r"\fscx100\fscy100"]
                else:  # pop / bounce
                    pos_tag = f"\\pos({word_cx:.1f},{line_y:.1f})"
                    anim_tags = [r"\fscx84\fscy84\alpha&HFF&\t(0,40,\alpha&H00&)\t(0,200,0.4,\fscx100\fscy100)"]

                tags = [
                    r"\an5",
                    pos_tag,
                    f"\\fn{m['font_name']}",
                    f"\\fs{m['ass_fs']:.1f}",
                    f"\\b{bold}",
                    f"\\i{italic}",
                    f"\\1c{_c(col)}",
                ]
                if outline_px > 0:
                    tags += [f"\\bord{outline_px:.1f}", f"\\3c{_c(outline_col)}"]
                else:
                    tags.append(r"\bord0")
                tags.append(f"\\shad{max(1.0, round(fs * 0.03, 1)):.1f}\\4c&H000000&")
                w_scale = float(w.get("scale") or 1.0)
                if w_scale != 1.0:
                    scale_pct = round(100 * w_scale)
                    tags.append(f"\\fscx{scale_pct}\\fscy{scale_pct}")
                tags += anim_tags

                # Check if highlight mode is 'box' (e.g. Yellow Box Pop - word-by-word karaoke box)
                is_box_mode = bool(
                    style.get("id") in ("box_pop", "yellow_box") or
                    style.get("category") == "box" or
                    style.get("box") or
                    style.get("pill") or
                    (style.get("highlight", {}) and style.get("highlight", {}).get("mode") == "box")
                )
                if is_box_mode:
                    box_bg = (style.get("highlight", {}) and style.get("highlight", {}).get("color")) or style.get("highlightColor") or highlight_col or style.get("pill") or "#FFE600"
                    box_fg = (style.get("highlight", {}) and style.get("highlight", {}).get("textColor")) or (style.get("key", {}) and style.get("key", {}).get("textColor")) or "#111111"
                    pad_x = max(6.0, round(fs * 0.24, 1))
                    pad_y = max(4.0, round(fs * 0.16, 1))
                    bw = round(w_w + pad_x * 2.0, 1)
                    bh = round(fs * 1.25, 1)

                    box_start = ev_start if m_idx == 0 else w_start
                    if m_idx + 1 < len(measured):
                        w_word_end = float(measured[m_idx + 1]["w"].get("s", w_start + 0.35))
                    else:
                        w_word_end = ev_end
                    w_word_end = max(box_start + 0.10, min(ev_end, w_word_end))
                    box_st_ts = ts(box_start)
                    box_end_ts = ts(w_word_end)

                    # Box background drawn on Layer 0 during active word duration
                    x1 = -round(bw / 2.0, 1)
                    y1 = -round(bh / 2.0, 1)
                    x2 = round(bw / 2.0, 1)
                    y2 = round(bh / 2.0, 1)
                    box_draw = f"m {x1} {y1} l {x2} {y1} l {x2} {y2} l {x1} {y2}"
                    box_tags = [
                        r"\an5",
                        pos_tag,
                        r"\p1",
                        f"\\1c{_c(box_bg)}",
                        r"\bord0",
                        r"\shad1.5\4c&H000000&",
                    ] + anim_tags
                    rows.append(f"Dialogue: 0,{box_st_ts},{box_end_ts},Default,,0,0,0,,{{{ ''.join(box_tags) }}}{box_draw}")

                    # Box text drawn on Layer 1 on top of box during active word duration
                    txt_tags = [
                        r"\an5",
                        pos_tag,
                        f"\\fn{font_name}",
                        f"\\fs{ass_fs:.1f}",
                        f"\\b{bold}",
                        f"\\i{italic}",
                        f"\\1c{_c(box_fg)}",
                        r"\bord0",
                        r"\shad0",
                    ] + anim_tags
                    rows.append(f"Dialogue: 1,{box_st_ts},{box_end_ts},Default,,0,0,0,,{{{ ''.join(txt_tags) }}}{_esc(txt)}")

                    # Base text drawn after active word duration until caption end
                    if w_word_end < ev_end - 0.02:
                        rows.append(f"Dialogue: 0,{box_end_ts},{w_end_ts},Default,,0,0,0,,{{{ ''.join(tags) }}}{_esc(txt)}")
                else:
                    rows.append(f"Dialogue: 0,{w_st_ts},{w_end_ts},Default,,0,0,0,,{{{ ''.join(tags) }}}{_esc(txt)}")

    return header + "\n".join(rows) + "\n"
