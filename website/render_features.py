"""Render 60fps animator-grade feature demo videos with Gemini audio for Poppy's website."""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import shutil
import struct
import subprocess
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
CACHE = ROOT / ".audio-cache"
CHIME_PATH = ROOT.parent / "assets" / "sounds" / "chime.wav"
TOUR = json.loads((ROOT / "chapters.json").read_text(encoding="utf-8-sig"))

WIDTH, HEIGHT, FPS = 1280, 724, 60
SCALE = WIDTH / TOUR["screen"]["width"]
PANEL_X = round((WIDTH - TOUR["panelWidth"] * SCALE) / 2)
SAMPLE_RATE = 44100

# Tab X centers inside the 780x506 Qt panel (plus Timer between Desktops and Shelf)
TABS = {
    "home": 44,
    "music": 96,
    "calendar": 156,
    "clipboard": 225,
    "docs": 283,
    "desktops": 340,
    "timer": 409,
    "shelf": 447,
    "notes": 496,
}

MORNING_BLUE_MP3 = "https://www.joshwoodward.com/mp3/TheSimpleLife/JoshWoodward-TheSimpleLife-108-MorningBlue.mp3"
MORNING_BLUE_LRCLIB = "https://lrclib.net/api/search?track_name=Morning%20Blue&artist_name=Josh%20Woodward"
MORNING_BLUE_DURATION = 247.0

# Exact word-level chorus cues (ms) from LRCLIB for Josh Woodward - Morning Blue
FALLBACK_CHORUS_CUES = [
    {
        "text": "And the morning blue is warning you",
        "start_ms": 46870,
        "end_ms": 50510,
        "words": [
            ("And", 46870, 47110), ("the", 47110, 47530), ("morning", 47530, 48390),
            ("blue", 48390, 48990), ("is", 48990, 49370), ("warning", 49370, 50310),
            ("you", 50310, 50650),
        ],
    },
    {
        "text": "The avalanche is storming through",
        "start_ms": 51190,
        "end_ms": 54300,
        "words": [
            ("The", 51190, 51586), ("avalanche", 51586, 52656), ("is", 52656, 52993),
            ("storming", 52993, 53864), ("through", 53864, 54300),
        ],
    },
    {
        "text": "In the dawn of the morning blue",
        "start_ms": 54300,
        "end_ms": 58300,
        "words": [
            ("In", 54300, 54500), ("the", 54500, 54700), ("dawn", 54700, 55700),
            ("of", 55700, 56080), ("the", 56080, 56540), ("morning", 56540, 57860),
            ("blue", 57860, 58300),
        ],
    },
    {
        "text": "Just take me away",
        "start_ms": 60210,
        "end_ms": 62570,
        "words": [
            ("Just", 60210, 60430), ("take", 60430, 61150), ("me", 61150, 61870),
            ("away", 61870, 62570),
        ],
    },
]

VOICE_SENTENCE = (
    "Hey, quick update on the build — kal subah das baje sync karte hain, "
    "I'll push the fix before that."
)
VOICE_WORDS = [
    "Hey,", "quick", "update", "on", "the", "build", "—",
    "kal", "subah", "das", "baje", "sync", "karte", "hain,",
    "I'll", "push", "the", "fix", "before", "that.",
]

FONT_DIR = Path(os.environ["WINDIR"]) / "Fonts"
FONTS = {
    (size, bold): ImageFont.truetype(
        str(FONT_DIR / ("segoeuib.ttf" if bold else "segoeui.ttf")), size
    )
    for size, bold in [(11, False), (12, False), (12, True), (13, True), (14, False), (14, True), (22, False)]
}
FONT_CONSOLAS_48 = ImageFont.truetype(str(FONT_DIR / "consolab.ttf"), 48)


def cubic_bezier(p1x: float, p1y: float, p2x: float, p2y: float, t: float) -> float:
    t = min(1.0, max(0.0, t))
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    # Solve x(u) = t with Newton-Raphson then evaluate y(u)
    u = t
    for _ in range(6):
        inv = 1.0 - u
        x = 3.0 * inv * inv * u * p1x + 3.0 * inv * u * u * p2x + u * u * u
        dx = 3.0 * inv * inv * p1x + 6.0 * inv * u * (p2x - p1x) + 3.0 * u * u * (1.0 - p2x)
        if abs(dx) < 1e-6:
            break
        u = min(1.0, max(0.0, u - (x - t) / dx))
    inv = 1.0 - u
    return 3.0 * inv * inv * u * p1y + 3.0 * inv * u * u * p2y + u * u * u


def ease_out_expo(t: float) -> float:
    return cubic_bezier(0.16, 1.0, 0.3, 1.0, t)


def ease_in_out(t: float) -> float:
    return cubic_bezier(0.65, 0.0, 0.35, 1.0, t)


def ease_cursor(t: float) -> float:
    return cubic_bezier(0.22, 1.0, 0.36, 1.0, t)


def clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def picture(name: str) -> Image.Image:
    with Image.open(ASSETS / f"app-{name}.webp") as img:
        return img.convert("RGBA")


def scaled(image: Image.Image) -> Image.Image:
    return image.resize((round(image.width * SCALE), round(image.height * SCALE)), Image.Resampling.LANCZOS)


def rounded_image(image: Image.Image, radius: int) -> Image.Image:
    img = scaled(image)
    mask = Image.new("L", img.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width - 1, img.height - 1), radius, fill=255)
    img.putalpha(mask)
    return img


def label(draw: ImageDraw.ImageDraw, point: tuple[int, int], words: str, size: int, color, *, bold=False, anchor=None):
    draw.text(point, words, font=FONTS[(size, bold)], fill=color, anchor=anchor)


def control_point(x: float, y: float) -> tuple[int, int]:
    return PANEL_X + round(x * SCALE), round(y * SCALE)


# ---------------------------------------------------------------------------
# Audio generation & mixing (Gemini 3.8 Flash TTS + Lyria / warm fallback)
# ---------------------------------------------------------------------------

def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: int = 90) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {err.code} from {url}: {body[:500]}") from err


def _extract_audio_from_interaction(data: dict) -> tuple[bytes, str] | None:
    for step in data.get("steps", []):
        if step.get("type") == "model_output":
            for item in step.get("content", []):
                if item.get("type") == "audio" and item.get("data"):
                    return base64.b64decode(item["data"]), item.get("mime_type", "audio/wav")
    return None


def _convert_to_wav441(src: Path, dst: Path, trim_silence: bool = False) -> None:
    af = ["aresample=44100"]
    if trim_silence:
        af.append("silenceremove=start_periods=1:start_duration=0.02:start_threshold=-42dB")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-af", ",".join(af),
        "-ac", "1", "-c:a", "pcm_s16le",
        str(dst),
    ]
    subprocess.run(cmd, check=True)


def _read_mono_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        assert wf.getframerate() == SAMPLE_RATE
        channels = wf.getnchannels()
        frames = wf.readframes(wf.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples


def _write_mono_wav(path: Path, samples: np.ndarray) -> None:
    clipped = np.clip(samples, -0.98, 0.98)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def generate_voice_tts(api_key: str) -> Path:
    out_wav = CACHE / "voice_speech.wav"
    if out_wav.exists():
        return out_wav
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required for TTS generation.")

    payload = {
        "model": "gemini-3.8-flash-tts",
        "input": [{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": VOICE_SENTENCE,
                "annotations": [{
                    "type": "speech_metadata",
                    "style": "natural, relaxed, conversational Indian English speaking to a teammate, warm and unscripted",
                }],
            }],
        }],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": "Puck"}]},
    }
    resp = _post_json(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        payload,
        {"x-goog-api-key": api_key},
    )
    extracted = _extract_audio_from_interaction(resp)
    if not extracted:
        raise RuntimeError(f"Gemini TTS returned no audio: {json.dumps(resp)[:400]}")
    raw_bytes, mime = extracted
    ext = ".mp3" if "mpeg" in mime or "mp3" in mime else ".wav"
    raw_path = CACHE / f"voice_raw{ext}"
    raw_path.write_bytes(raw_bytes)
    _convert_to_wav441(raw_path, out_wav, trim_silence=True)
    # Trim trailing silence cleanly keeping 80ms tail
    samples = _read_mono_wav(out_wav)
    active = np.where(np.abs(samples) > 0.012)[0]
    if len(active):
        end = min(len(samples), int(active[-1] + 0.08 * SAMPLE_RATE))
        samples = samples[:end]
        # 15ms fade out
        fade = min(len(samples), int(0.015 * SAMPLE_RATE))
        samples[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        _write_mono_wav(out_wav, samples)
    print(f"[audio] Gemini 3.8 TTS generated: {len(samples) / SAMPLE_RATE:.2f}s")
    return out_wav


def _synth_warm_groove(duration_s: float = 12.5) -> np.ndarray:
    """Warm acoustic Rhodes + fingerpicked guitar chord progression fallback."""
    n = int(duration_s * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    out = np.zeros(n, dtype=np.float32)
    chords = [
        [174.61, 220.00, 261.63, 329.63],  # Fmaj7
        [164.81, 196.00, 246.94, 293.66],  # Em7
        [146.83, 174.61, 220.00, 261.63, 329.63],  # Dm9
        [130.81, 196.00, 246.94, 293.66, 329.63],  # Cmaj9
    ]
    bar = 2.4
    for idx, freqs in enumerate(chords * 2):
        start_s = idx * bar
        if start_s >= duration_s:
            break
        s0 = int(start_s * SAMPLE_RATE)
        s1 = min(n, int((start_s + bar + 0.25) * SAMPLE_RATE))
        lt = np.arange(s1 - s0, dtype=np.float32) / SAMPLE_RATE
        env = np.minimum(1.0, lt / 0.04) * np.exp(-lt * 0.9)
        pad = np.zeros_like(lt)
        for j, f in enumerate(freqs):
            strum = np.maximum(0.0, lt - j * 0.025)
            s_env = np.where(lt >= j * 0.025, np.minimum(1.0, strum / 0.015) * np.exp(-strum * 1.15), 0.0)
            pad += (0.55 * np.sin(2 * math.pi * f * lt) + 0.16 * np.sin(4 * math.pi * f * lt)) * s_env
        out[s0:s1] += pad * (0.14 / len(freqs))
        # Subtle warm bass pluck on beat 1 and beat 3
        for beat in (0.0, 1.2):
            bs = int((start_s + beat) * SAMPLE_RATE)
            if bs >= n:
                continue
            be = min(n, bs + int(0.85 * SAMPLE_RATE))
            bt = np.arange(be - bs, dtype=np.float32) / SAMPLE_RATE
            bf = freqs[0] * 0.5
            benv = np.minimum(1.0, bt / 0.012) * np.exp(-bt * 3.8)
            out[bs:be] += 0.16 * np.sin(2 * math.pi * bf * bt) * benv
    # Gentle soft shaker pulse every 0.3s
    rng = np.random.default_rng(7)
    for beat_idx in range(int(duration_s / 0.3)):
        bs = int(beat_idx * 0.3 * SAMPLE_RATE)
        bl = min(n - bs, int(0.045 * SAMPLE_RATE))
        if bl <= 10:
            continue
        bt = np.arange(bl, dtype=np.float32) / SAMPLE_RATE
        noise = rng.normal(0, 1, bl).astype(np.float32)
        # simple one-pole smooth for warm brush
        for k in range(1, bl):
            noise[k] = 0.65 * noise[k - 1] + 0.35 * noise[k]
        amp = 0.022 if beat_idx % 2 == 0 else 0.012
        out[bs:bs + bl] += noise * amp * np.exp(-bt * 65.0)
    peak = np.max(np.abs(out)) or 1.0
    return (out / peak) * 0.65


def fetch_morning_blue_audio() -> Path:
    out_wav = CACHE / "morning_blue_441.wav"
    if out_wav.exists():
        return out_wav
    mp3_path = CACHE / "morning_blue.mp3"
    if not mp3_path.exists():
        req = urllib.request.Request(MORNING_BLUE_MP3, headers={"User-Agent": "PoppyWebsiteDemo/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            mp3_path.write_bytes(resp.read())
        print("[audio] Downloaded Josh Woodward - Morning Blue (CC BY 4.0).")
    _convert_to_wav441(mp3_path, out_wav, trim_silence=False)
    return out_wav


def fetch_morning_blue_cues() -> list[dict]:
    """Load exact word-level millisecond timestamps from LRCLIB (with verified fallback)."""
    try:
        req = urllib.request.Request(MORNING_BLUE_LRCLIB, headers={"User-Agent": "PoppyWebsiteDemo/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        lf = items[0].get("lyricsfile", "")
        blocks = re.findall(
            r"- text: ([^\n]+)\n  start_ms: (\d+)\n  end_ms: (\d+)\n  words:\n((?:  - text: [^\n]+\n    start_ms: \d+\n)+)",
            lf,
        )
        parsed = []
        for text, start_s, end_s, words_block in blocks:
            start_ms, end_ms = int(start_s), int(end_s)
            if 46000 <= start_ms <= 62000:
                raw_words = re.findall(r"  - text: '?([^'\n]*?)'?\n    start_ms: (\d+)", words_block)
                words = []
                for idx, (w_txt, w_start) in enumerate(raw_words):
                    ws = int(w_start)
                    we = int(raw_words[idx + 1][1]) if idx + 1 < len(raw_words) else end_ms
                    words.append((w_txt.strip(), ws, max(ws + 120, we)))
                if words:
                    parsed.append({"text": text.strip(), "start_ms": start_ms, "end_ms": end_ms, "words": words})
        if len(parsed) >= 4:
            print(f"[lyrics] Loaded {len(parsed)} word-synced chorus lines from LRCLIB.")
            return parsed[:4]
    except Exception as exc:
        print(f"[lyrics] Using cached LRCLIB chorus timestamps ({exc}).")
    return FALLBACK_CHORUS_CUES


def make_soft_click() -> np.ndarray:
    """18ms subtle damped wood/glass UI click."""
    n = int(0.018 * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.minimum(1.0, t / 0.0015) * np.exp(-t * 260.0)
    tone = 0.65 * np.sin(2 * math.pi * 1150.0 * t * np.exp(-t * 25.0)) + 0.35 * np.sin(2 * math.pi * 420.0 * t)
    return (tone * env * 0.14).astype(np.float32)


def compute_rms_envelope(samples: np.ndarray, total_frames: int, start_s: float) -> list[float]:
    env = [0.0] * total_frames
    win = SAMPLE_RATE // FPS
    for f in range(total_frames):
        t_s = f / FPS - start_s
        if 0.0 <= t_s < len(samples) / SAMPLE_RATE:
            s0 = max(0, int(t_s * SAMPLE_RATE))
            s1 = min(len(samples), s0 + win)
            if s1 > s0:
                rms = float(np.sqrt(np.mean(samples[s0:s1] ** 2)))
                env[f] = clamp01((rms * 4.2) ** 0.72)
    # Exponential smoothing for organic bar motion
    smoothed = []
    cur = 0.0
    for val in env:
        rate = 0.48 if val > cur else 0.24
        cur = cur + (val - cur) * rate
        smoothed.append(cur)
    return smoothed


def mix_events(duration_s: float, clicks: list[float], chimes: list[float], chime_samples: np.ndarray, click_samples: np.ndarray) -> np.ndarray:
    n = round(duration_s * SAMPLE_RATE)
    buf = np.zeros(n, dtype=np.float32)
    for ts in clicks:
        i = round(ts * SAMPLE_RATE)
        end = min(n, i + len(click_samples))
        if i >= 0 and end > i:
            buf[i:end] += click_samples[:end - i]
    for ts in chimes:
        i = round(ts * SAMPLE_RATE)
        end = min(n, i + len(chime_samples))
        if i >= 0 and end > i:
            buf[i:end] += chime_samples[:end - i] * 0.22
    return buf


# ---------------------------------------------------------------------------
# Visual assets & animator helpers
# ---------------------------------------------------------------------------

def load_scene_assets() -> dict:
    desktop = ImageOps.fit(Image.open(ASSETS / "desktop.webp"), (WIDTH, HEIGHT)).convert("RGBA")
    desktop.alpha_composite(Image.new("RGBA", desktop.size, (15, 15, 13, 24)))
    bar = Image.new("RGBA", (WIDTH, 35), (245, 240, 229, 239))
    bar_draw = ImageDraw.Draw(bar)
    for x in (621, 629):
        for y in (11, 19):
            bar_draw.rectangle((x, y, x + 6, y + 6), fill="#3973b7")
    with Image.open(ASSETS / "poppy.png") as icon:
        icon = icon.convert("RGBA").resize((19, 19), Image.Resampling.LANCZOS)
    bar.alpha_composite(icon, (646, 8))
    label(bar_draw, (1257, 17), "4:28 PM", 11, "#393c37", anchor="rm")
    desktop.alpha_composite(bar, (0, HEIGHT - 35))

    # Supersampled Windows pointer
    ptr_big = Image.new("RGBA", (108, 132))
    shape = [(8, 5), (8, 91), (31, 68), (47, 103), (61, 96), (46, 62), (78, 62)]
    ImageDraw.Draw(ptr_big).polygon(shape, fill="#fafafa", outline="#1c1c1b", width=6)
    pointer = ptr_big.resize((19, 23), Image.Resampling.LANCZOS)

    frames = {
        name: picture(name)
        for name in (
            *TABS, "pill", "peek", "home-screen-time", "pinned-file", "pinned-note",
            "mixer", "mixer-lowered", "voice-ready", "voice-listening",
            "voice-processing", "voice-copied", "voice-caption", "timer-popout",
        )
    }
    panels = {name: scaled(frames[name]) for name in TABS}

    # Build Home vertical scroll strip (matches real Poppy Home scroll viewport)
    home_scroll_y, home_scroll_end = round(129 * SCALE), round(456 * SCALE)
    scroll_dist = round(123 * SCALE)
    home_scroll_bounds = (round(28 * SCALE), home_scroll_y, round(756 * SCALE), home_scroll_end)
    home_scroll = Image.new("RGBA", (
        home_scroll_bounds[2] - home_scroll_bounds[0],
        home_scroll_end - home_scroll_y + scroll_dist,
    ))
    home_scroll.alpha_composite(panels["home"].crop(home_scroll_bounds))
    home_scroll.alpha_composite(scaled(frames["home-screen-time"]).crop(home_scroll_bounds), (0, scroll_dist))

    # Blank caption pill from app-voice-caption.webp (keeps authentic Qt border & shadow)
    cap_bg = frames["voice-caption"].crop((0, 0, 292, 42)).copy()
    ImageDraw.Draw(cap_bg).rectangle((16, 8, 276, 33), fill=(27, 32, 40, 255))

    return {
        "desktop": desktop,
        "pointer": pointer,
        "frames": frames,
        "panels": panels,
        "pill": scaled(frames["pill"]),
        "peek": scaled(frames["peek"]),
        "mixer_raw": frames["mixer"],
        "windows": {
            "shelf": rounded_image(frames["pinned-file"], 9),
            "notes": rounded_image(frames["pinned-note"], 9),
        },
        "home_scroll": home_scroll,
        "home_scroll_bounds": home_scroll_bounds,
        "home_scroll_dist": scroll_dist,
        "cap_bg": cap_bg,
    }


def apply_camera(canvas: Image.Image, cx: float, cy: float, zoom: float) -> Image.Image:
    if zoom <= 1.0005:
        return canvas
    cw = WIDTH / zoom
    ch = HEIGHT / zoom
    x0 = max(0.0, min(WIDTH - cw, cx - cw / 2.0))
    y0 = max(0.0, min(HEIGHT - ch, cy - ch / 2.0))
    return canvas.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC, box=(x0, y0, x0 + cw, y0 + ch))


def show_panel_morph(canvas: Image.Image, assets: dict, target: Image.Image, amount: float) -> None:
    pill = assets["pill"]
    if amount <= 0.001:
        canvas.alpha_composite(pill, ((WIDTH - pill.width) // 2, 0))
        return
    if amount >= 0.999:
        canvas.alpha_composite(target, ((WIDTH - target.width) // 2, 0))
        return
    w = max(pill.width, round(pill.width + (target.width - pill.width) * amount))
    h = max(pill.height, round(pill.height + (target.height - pill.height) * amount))
    x_crop = max(0, (target.width - w) // 2)
    cropped = target.crop((x_crop, 0, x_crop + w, h))
    # Cross-fade from pill during first 25% of morph so edges never snap
    if amount < 0.25:
        canvas.alpha_composite(pill, ((WIDTH - pill.width) // 2, 0))
        alpha_scale = amount / 0.25
        a = cropped.getchannel("A").point(lambda v: round(v * alpha_scale))
        cropped.putalpha(a)
    dest_x = (WIDTH - target.width) // 2 + x_crop
    canvas.alpha_composite(cropped, (dest_x, 0))


def render_animated_mixer(assets: dict, pct: float) -> Image.Image:
    """Interpolate Spotify's slider knob & percentage readout cleanly on the real Qt mixer capture."""
    mixer = assets["mixer_raw"].copy()
    draw = ImageDraw.Draw(mixer)
    # Erase Spotify track+knob (x=136..218, y=73..87) and readout (x=232..270, y=71..89)
    bg = (24, 27, 32, 255)
    # Sample exact row background from y=71, x=150
    sample_px = mixer.getpixel((150, 69))
    bg = sample_px if len(sample_px) == 4 else (*sample_px, 255)
    draw.rectangle((136, 73, 218, 87), fill=bg)
    draw.rectangle((235, 71, 268, 89), fill=bg)

    track_x0, track_x1, ty = 138, 214, 80
    fill_x = round(track_x0 + (track_x1 - track_x0) * (pct / 100.0))
    draw.rounded_rectangle((track_x0, ty - 1, track_x1, ty + 2), 1, fill="#2e3440")
    if fill_x > track_x0:
        draw.rounded_rectangle((track_x0, ty - 1, fill_x, ty + 2), 1, fill="#9cb3c9")
    r = 4
    draw.ellipse((fill_x - r, ty - r, fill_x + r, ty + r), fill="#f2f4f7")
    label(draw, (265, 80), f"{round(pct)}%", 12, "#e2e8f0", anchor="rm")
    return scaled(mixer)


def render_music_panel(assets: dict, song_sec: float, chorus_cues: list[dict], playing: bool = True) -> Image.Image:
    panel = assets["frames"]["music"].copy()
    draw = ImageDraw.Draw(panel)
    # Timeline + time labels synced to real Morning Blue clock (4:07 total = 247s)
    draw.rectangle((46, 310, 367, 356), fill="#000000")
    x = 54
    draw.rounded_rectangle((x, 320, x + 306, 324), 2, fill="#3b3b41")
    draw.rounded_rectangle((x, 320, x + round(306 * clamp01(song_sec / MORNING_BLUE_DURATION)), 324), 2, fill="#e8e8e7")
    whole = max(0, int(song_sec))
    label(draw, (x, 339), f"{whole // 60}:{whole % 60:02d}", 11, "#dadce0")
    label(draw, (361, 354), "4:07", 11, "#dadce0", anchor="rb")

    # Word-by-word synced karaoke lyrics matched to exact LRCLIB millisecond timestamps
    song_ms = song_sec * 1000.0
    active_idx = 0
    for idx, line in enumerate(chorus_cues):
        if song_ms >= line["start_ms"] - 120:
            active_idx = idx

    for i, line in enumerate(chorus_cues):
        lx, ly = 420, 154 + i * 57
        left = lx
        is_active = i == active_idx
        font = FONTS[(14, is_active)]
        for word, w_start, w_end in line["words"]:
            w_px = font.getlength(word + " ")
            if lx + w_px > left + 297:
                lx = left
                ly += 20
            if is_active:
                frac = clamp01((song_ms - w_start) / max(120.0, (w_end - w_start) * 0.72))
                level = 104 if frac == 0.0 else round(155 + 100 * frac)
                color = (level, level, level)
            elif i < active_idx:
                color = "#6f7480"
            else:
                color = "#9499a5"
            draw.text((lx, ly), word, fill=color, font=font)
            lx += w_px

    # Transport icon (Play vs Pause)
    draw.rectangle((189, 362, 224, 397), fill="#000000")
    if not playing:
        draw.polygon([(203, 374), (213, 380), (203, 386)], fill="#f7f5f1")
    else:
        draw.rectangle((202, 374, 205, 386), fill="#f7f5f1")
        draw.rectangle((209, 374, 212, 386), fill="#f7f5f1")
    return scaled(panel)


def render_voice_listening_pill(assets: dict, rms: float, seconds: float) -> Image.Image:
    pill = assets["frames"]["voice-listening"].copy()
    draw = ImageDraw.Draw(pill)
    # Replace the 5 equalizer bars at x=24..51, y=15..32 cleanly
    bg = pill.getpixel((20, 24))
    draw.rectangle((23, 15, 52, 32), fill=bg)
    center_y = 24
    phases = (0.0, 1.3, 2.5, 3.8, 5.1)
    weights = (0.45, 0.78, 1.0, 0.82, 0.5)
    for idx, (ph, wt) in enumerate(zip(phases, weights)):
        wave_mod = 0.68 + 0.32 * math.sin(seconds * 13.5 + ph)
        half_h = max(1.5, min(7.0, 1.5 + 5.8 * rms * wt * wave_mod))
        bx = 26 + idx * 5
        draw.rounded_rectangle((bx, round(center_y - half_h), bx + 2, round(center_y + half_h)), 1, fill="#eceff4")
    return scaled(pill)


def min_jerk(t: float) -> float:
    t = clamp01(t)
    return t * t * t * (10.0 + t * (-15.0 + 6.0 * t))


def render_cursor(canvas: Image.Image, assets: dict, waypoints: list[tuple], seconds: float) -> None:
    pos = waypoints[0][1]
    last_click = None
    press_scale = 1.0
    is_dragging = False

    for idx, (cur_wp, next_wp) in enumerate(zip(waypoints, waypoints[1:])):
        t0, p0 = cur_wp[0], cur_wp[1]
        t1, p1, click = next_wp[0], next_wp[1], next_wp[2]
        mode = next_wp[3] if len(next_wp) > 3 else "move"

        if seconds >= t1:
            pos = p1
            if click:
                last_click = t1
            continue

        if mode == "drag":
            is_dragging = True
            span = max(0.05, t1 - t0)
            prog = ease_in_out(clamp01((seconds - t0) / span))
            pos = (p0[0] + (p1[0] - p0[0]) * prog, p0[1] + (p1[1] - p0[1]) * prog)
        else:
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            dist = max(1.0, math.hypot(dx, dy))
            # Human aim pause (~110ms) before clicking; smooth Fitts-law travel duration
            hover_pad = 0.11 if click and (t1 - t0) > 0.36 else 0.0
            arrive_t = t1 - hover_pad
            travel = min(max(0.28, dist / 620.0), max(0.08, arrive_t - t0))
            depart_t = arrive_t - travel
            if seconds <= depart_t:
                pos = p0
            elif seconds >= arrive_t:
                pos = p1
            else:
                local = clamp01((seconds - depart_t) / travel)
                prog = 0.72 * min_jerk(local) + 0.28 * ease_cursor(local)
                arc_sign = 1.0 if idx % 2 == 0 else -1.0
                bend = min(22.0, dist * 0.085) * math.sin(math.pi * prog) * arc_sign
                pos = (p0[0] + dx * prog - dy * bend / dist, p0[1] + dy * prog + dx * bend / dist)
        break

    if is_dragging:
        press_scale = 0.90
    elif last_click is not None:
        dt = seconds - last_click
        if 0.0 <= dt < 0.09:
            press_scale = 0.89
        elif 0.09 <= dt < 0.18:
            press_scale = 0.89 + 0.11 * ((dt - 0.09) / 0.09)

    tip_x, tip_y = round(pos[0]), round(pos[1])
    if last_click is not None and 0.0 <= (seconds - last_click) < 0.34:
        pulse = (seconds - last_click) / 0.34
        r = round(6 + 14 * ease_out_expo(pulse))
        glow = Image.new("RGBA", (r * 2 + 4, r * 2 + 4))
        ImageDraw.Draw(glow).ellipse(
            (2, 2, r * 2 + 1, r * 2 + 1),
            outline=(255, 195, 175, round(215 * (1.0 - pulse))),
            width=2,
        )
        canvas.alpha_composite(glow, (tip_x - r - 2, tip_y - r - 2))

    ptr = assets["pointer"]
    hotspot_x, hotspot_y = 1.0, 1.0
    if press_scale < 0.99:
        ptr = ptr.resize((round(ptr.width * press_scale), round(ptr.height * press_scale)), Image.Resampling.BILINEAR)
        hotspot_x *= press_scale
        hotspot_y *= press_scale
    canvas.alpha_composite(ptr, (round(tip_x - hotspot_x), round(tip_y - hotspot_y)))


def encode_clip(name: str, duration_s: float, frame_fn, audio_mono: np.ndarray, poster_t: float) -> None:
    wav_path = CACHE / f"{name}.wav"
    _write_mono_wav(wav_path, audio_mono)
    out_mp4 = ASSETS / f"{name}.mp4"
    tmp_mp4 = CACHE / f"{name}.pending.mp4"
    poster_path = ASSETS / f"{name}-poster.webp"

    total_frames = round(duration_s * FPS)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{WIDTH}x{HEIGHT}",
        "-framerate", str(FPS), "-i", "-",
        "-i", str(wav_path),
        "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30",
        "-c:a", "aac", "-b:a", "128k", "-ar", str(SAMPLE_RATE), "-ac", "2",
        "-shortest", "-movflags", "+faststart",
        str(tmp_mp4),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as enc:
        for f in range(total_frames):
            img = frame_fn(f, f / FPS).convert("RGB")
            enc.stdin.write(img.tobytes())
        enc.stdin.close()
        if enc.wait():
            raise RuntimeError(f"ffmpeg failed encoding {name}")
    try:
        tmp_mp4.replace(out_mp4)
    except PermissionError:
        shutil.copy2(tmp_mp4, out_mp4)
        tmp_mp4.unlink(missing_ok=True)
    frame_fn(round(poster_t * FPS), poster_t).convert("RGB").save(poster_path, quality=88, method=6)
    size_kb = out_mp4.stat().st_size / 1024
    print(f"[video] {out_mp4.name}: {duration_s:.1f}s @ {FPS}fps ({size_kb:.0f} KB)")


# ---------------------------------------------------------------------------
# Six Feature Demos
# ---------------------------------------------------------------------------

def build_music_clip(assets: dict, music_wav: Path, chorus_cues: list[dict], chime: np.ndarray, click: np.ndarray) -> None:
    song_offset_s = 41.60
    dur = 17.60
    music_full = _read_mono_wav(music_wav)
    start_sample = round(song_offset_s * SAMPLE_RATE)
    n_audio = round(dur * SAMPLE_RATE)
    music_pcm = music_full[start_sample:start_sample + n_audio].copy()
    if len(music_pcm) < n_audio:
        music_pcm = np.pad(music_pcm, (0, n_audio - len(music_pcm)))

    # Volume envelope: fade in on Peek -> duck smoothly during Spotify drag (3.25..4.45) -> rise for Chorus lyrics (5.25) -> fade out
    t_arr = np.arange(n_audio, dtype=np.float32) / SAMPLE_RATE
    gain = np.ones(n_audio, dtype=np.float32) * 0.85
    gain = np.where(t_arr < 0.45, 0.0, gain)
    fade_in = (t_arr >= 0.45) & (t_arr < 0.90)
    gain = np.where(fade_in, 0.85 * ((t_arr - 0.45) / 0.45), gain)
    drag = (t_arr >= 3.25) & (t_arr <= 4.45)
    drag_p = np.clip((t_arr - 3.25) / 1.20, 0.0, 1.0)
    smooth_drag = drag_p * drag_p * (3.0 - 2.0 * drag_p)
    gain = np.where(drag, 0.85 - 0.63 * smooth_drag, gain)
    gain = np.where(t_arr > 4.45, 0.22, gain)
    rise = (t_arr >= 5.25) & (t_arr <= 5.75)
    rise_p = np.clip((t_arr - 5.25) / 0.50, 0.0, 1.0)
    gain = np.where(rise, 0.22 + 0.66 * rise_p, gain)
    gain = np.where(t_arr > 5.75, 0.88, gain)
    out_mask = t_arr >= 16.70
    gain = np.where(out_mask, gain * np.clip(1.0 - (t_arr - 16.70) / 0.90, 0.0, 1.0), gain)

    clicks = [1.45, 2.35, 3.25, 4.80, 5.25]
    sfx = mix_events(dur, clicks, [], chime, click)
    audio = music_pcm * gain + sfx

    mx0, my0 = control_point(313, 243)
    knob_start = (mx0 + round(191 * SCALE), my0 + round(80 * SCALE))
    knob_end = (mx0 + round(161 * SCALE), my0 + round(80 * SCALE))
    waypoints = [
        (0.00, (480, 260), False, "move"),
        (0.50, (640, 14), False, "move"),               # Hover pill -> Peek
        (1.45, (640, 26), True, "move"),                # Click Peek -> Home
        (2.35, control_point(507, 230), True, "move"),  # Click App mixer
        (3.25, knob_start, True, "move"),               # Grab Spotify slider (75%)
        (4.45, knob_end, False, "drag"),                # Straight-line locked drag to 30%
        (4.80, control_point(717, 417), True, "move"),  # Click outside mixer to close
        (5.25, control_point(TABS["music"], 27), True, "move"),  # Switch to Music right on chorus downbeat (0:46.87)
        (6.40, (690, 320), False, "move"),              # Rest calmly as lyrics sync to vocals
        (17.50, (480, 260), False, "move"),             # Return smoothly for seamless loop
    ]

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        if s < 0.50:
            show_panel_morph(canvas, assets, assets["pill"], 0.0)
        elif s < 1.45:
            show_panel_morph(canvas, assets, assets["peek"], ease_out_expo((s - 0.50) / 0.30))
        elif s < 5.25:
            show_panel_morph(canvas, assets, assets["panels"]["home"], ease_out_expo((s - 1.45) / 0.34))
            if 2.35 <= s < 4.80:
                pct = 75.0 - 45.0 * ease_in_out(clamp01((s - 3.25) / 1.20))
                mixer_img = render_animated_mixer(assets, pct)
                open_amt = ease_out_expo(clamp01((s - 2.35) / 0.18))
                if open_amt < 0.99:
                    a = mixer_img.getchannel("A").point(lambda v: round(v * open_amt))
                    mixer_img.putalpha(a)
                canvas.alpha_composite(mixer_img, (mx0, my0 + round((1.0 - open_amt) * 8)))
        else:
            panel = render_music_panel(assets, song_offset_s + s, chorus_cues, playing=True)
            canvas.alpha_composite(panel, (PANEL_X, 0))

        render_cursor(canvas, assets, waypoints, s)

        if s < 0.42:
            cx, cy, z = 640, 220, 1.0
        elif s < 1.45:
            p = ease_in_out(clamp01((s - 0.42) / 0.50))
            cx, cy, z = 640, 220 - 155 * p, 1.0 + 0.28 * p
        elif s < 2.35:
            p = ease_in_out(clamp01((s - 1.45) / 0.45))
            cx, cy, z = 640, 65 + 135 * p, 1.28 - 0.28 * p
        elif s < 4.80:
            p = ease_in_out(clamp01((s - 2.35) / 0.42))
            cx, cy, z = 640 + 60 * p, 200 + 25 * p, 1.0 + 0.16 * p
        elif s < 5.55:
            p = ease_in_out(clamp01((s - 4.80) / 0.50))
            cx, cy, z = 700 - 60 * p, 225 - 35 * p, 1.16 - 0.16 * p
        else:
            cx, cy, z = 640, 190, 1.0
        return apply_camera(canvas, cx, cy, z)

    encode_clip("feature-music", dur, frame, audio, poster_t=10.6)


def render_timer_popout(assets: dict, remaining_sec: int) -> Image.Image:
    pop = assets["frames"]["timer-popout"].copy()
    draw = ImageDraw.Draw(pop)
    # Erase static 18:40 readout area and draw live Consolas 48px countdown
    draw.rectangle((18, 10, 154, 58), fill=(21, 23, 24, 255))
    mins, secs = divmod(max(0, remaining_sec), 60)
    draw.text((88, 36), f"{mins:02d}:{secs:02d}", font=FONT_CONSOLAS_48, fill="#f0f2f2", anchor="mm")
    return scaled(pop)


def build_voice_clip(assets: dict, voice_wav: Path, chime: np.ndarray, click: np.ndarray) -> None:
    speech = _read_mono_wav(voice_wav)
    speech_dur = len(speech) / SAMPLE_RATE
    # Beat 1: Notch is open on Home; cursor clicks Microphone icon in Poppy footer (1.15s) -> collapses & Voice pill pops in -> speaks
    mic_click_at = 1.15
    speak_start = 1.75
    stop_at = speak_start + speech_dur + 0.25
    copied_at = stop_at + 0.65
    paste_at = copied_at + 0.65
    dur = paste_at + 1.65

    n_audio = round(dur * SAMPLE_RATE)
    audio = np.zeros(n_audio, dtype=np.float32)
    s0 = round(speak_start * SAMPLE_RATE)
    audio[s0:min(n_audio, s0 + len(speech))] += speech[:max(0, min(len(speech), n_audio - s0))] * 0.92
    audio += mix_events(dur, [mic_click_at, stop_at], [copied_at], chime, click)

    total_frames = round(dur * FPS)
    rms_env = compute_rms_envelope(speech, total_frames, speak_start)

    voice_top = 468
    pills = {k: scaled(assets["frames"]["voice-" + k]) for k in ("ready", "copied")}
    pill_w_listen = round(140 * SCALE)
    stop_pt = ((WIDTH - pill_w_listen) // 2 + round(106.5 * SCALE), voice_top + round(22.5 * SCALE))
    mic_pt = control_point(742, 480)
    waypoints = [
        (0.00, (480, 290), False, "move"),
        (mic_click_at, mic_pt, True, "move"),      # Click real Microphone icon in Poppy footer
        (stop_at, stop_pt, True, "move"),          # Click Stop on floating Voice pill
        (paste_at + 0.35, (790, 320), False, "move"),
        (dur - 0.10, (480, 290), False, "move"),
    ]

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        draw = ImageDraw.Draw(canvas)
        # Clean light Draft window sits ready in lower-center of desktop
        draw.rounded_rectangle((335, 224, 945, 444), 16, fill="#faf7ef", outline="#d8d2c7", width=1)
        draw.line((336, 268, 944, 268), fill="#e4dfd5")
        label(draw, (364, 246), "Draft — Team Sync", 14, "#574f48", bold=True, anchor="lm")

        # Open Poppy Home notch collapses smoothly once user clicks Microphone
        if s < mic_click_at:
            show_panel_morph(canvas, assets, assets["panels"]["home"], 1.0)
        elif s < mic_click_at + 0.34:
            amt = 1.0 - ease_out_expo(clamp01((s - mic_click_at) / 0.34))
            show_panel_morph(canvas, assets, assets["panels"]["home"], amt)
        else:
            canvas.alpha_composite(assets["pill"], ((WIDTH - assets["pill"].width) // 2, 0))

        # Voice pill pops onto desktop right as Microphone is clicked
        if s >= mic_click_at + 0.08:
            if s < mic_click_at + 0.32:
                state = "ready"
            elif s < stop_at:
                state = "listening"
            elif s < copied_at:
                state = "processing"
            else:
                state = "copied"

            if state == "listening":
                vp = render_voice_listening_pill(assets, rms_env[f], s)
            elif state == "processing":
                vp = scaled(assets["frames"]["voice-processing"])
            else:
                vp = pills[state]

            pop_p = ease_out_expo(clamp01((s - (mic_click_at + 0.08)) / 0.24))
            vp_y = voice_top + round((1.0 - pop_p) * 14)
            if pop_p < 0.99:
                vp = vp.copy()
                vp.putalpha(vp.getchannel("A").point(lambda v: round(v * pop_p)))
            canvas.alpha_composite(vp, ((WIDTH - vp.width) // 2, vp_y))

            spoken_prog = clamp01((s - speak_start) / max(0.5, speech_dur))
            word_count = min(len(VOICE_WORDS), round(spoken_prog * len(VOICE_WORDS)))

            if state == "listening":
                draw.ellipse((816, 242, 824, 250), fill="#b53932")
                label(draw, (832, 246), "Listening", 12, "#79332d", bold=True, anchor="lm")
            elif state == "processing":
                label(draw, (918, 246), "Finishing…", 12, "#675e56", bold=True, anchor="rm")
            elif s >= paste_at:
                label(draw, (918, 246), "Pasted", 12, "#2f5d42", bold=True, anchor="rm")
            elif state == "copied":
                label(draw, (918, 246), "Copied", 12, "#675e56", bold=True, anchor="rm")

            if s >= paste_at:
                lines = [
                    " ".join(VOICE_WORDS[:7]),
                    " ".join(VOICE_WORDS[7:14]),
                    " ".join(VOICE_WORDS[14:]),
                ]
                for li, line_text in enumerate(lines):
                    label(draw, (364, 302 + li * 34), line_text, 22, "#1f1e1c")

            if state == "listening" and word_count > 0:
                cap_text = " ".join(VOICE_WORDS[max(0, word_count - 5):word_count])
                cap = assets["cap_bg"].copy()
                cd = ImageDraw.Draw(cap)
                label(cd, (146, 20), cap_text, 12, "#f3f5f8", bold=True, anchor="mm")
                cap_s = scaled(cap)
                fade_cap = clamp01((s - speak_start) / 0.25)
                if fade_cap < 0.99:
                    a = cap_s.getchannel("A").point(lambda v: round(v * fade_cap))
                    cap_s.putalpha(a)
                canvas.alpha_composite(cap_s, ((WIDTH - cap_s.width) // 2, voice_top - cap_s.height + 4))

            if state == "copied":
                badge = "Copied to clipboard" if s < paste_at else "Pasted into Draft"
                draw.rounded_rectangle((535, 598, 745, 628), 8, fill="#14181e")
                label(draw, (640, 613), badge, 13, "#faf9f4", bold=True, anchor="mm")

        render_cursor(canvas, assets, waypoints, s)

        if s < mic_click_at:
            cx, cy, z = 640, 220, 1.0
        elif s < speak_start:
            p = ease_in_out(clamp01((s - mic_click_at) / 0.55))
            cx, cy, z = 640, 220 + 135 * p, 1.0 + 0.05 * p
        elif s < paste_at:
            cx, cy, z = 640, 355, 1.05
        else:
            p = ease_in_out(clamp01((s - paste_at) / 0.55))
            cx, cy, z = 640, 355 - 25 * p, 1.05 - 0.05 * p
        return apply_camera(canvas, cx, cy, z)

    encode_clip("feature-voice", dur, frame, audio, poster_t=min(dur - 0.2, speak_start + speech_dur * 0.6))


def build_home_clip(assets: dict, chime: np.ndarray, click: np.ndarray) -> None:
    dur = 8.0
    audio = mix_events(dur, [1.45], [], chime, click)
    waypoints = [
        (0.00, (460, 230), False, "move"),
        (0.55, (640, 14), False, "move"),
        (1.45, (640, 26), True, "move"),
        (3.40, control_point(580, 270), False, "move"),
        (6.70, control_point(580, 330), False, "move"),
        (7.90, (460, 230), False, "move"),
    ]

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        if s < 0.55:
            show_panel_morph(canvas, assets, assets["pill"], 0.0)
        elif s < 1.45:
            show_panel_morph(canvas, assets, assets["peek"], ease_out_expo((s - 0.55) / 0.30))
        else:
            show_panel_morph(canvas, assets, assets["panels"]["home"], ease_out_expo((s - 1.45) / 0.36))
            if s >= 3.80:
                offset = round(assets["home_scroll_dist"] * ease_in_out(clamp01((s - 3.80) / 0.72)))
                x, y, _, end = assets["home_scroll_bounds"]
                hs = assets["home_scroll"]
                canvas.alpha_composite(hs.crop((0, offset, hs.width, end - y + offset)), (PANEL_X + x, y))
        render_cursor(canvas, assets, waypoints, s)
        if s < 1.45:
            p = ease_in_out(clamp01((s - 0.55) / 0.45))
            return apply_camera(canvas, 640, 200 - 130 * p, 1.0 + 0.22 * p)
        p = ease_in_out(clamp01((s - 1.45) / 0.48))
        return apply_camera(canvas, 640, 70 + 130 * p, 1.22 - 0.22 * p)

    encode_clip("feature-home", dur, frame, audio, poster_t=5.2)


def build_shelf_clip(assets: dict, chime: np.ndarray, click: np.ndarray) -> None:
    dur = 6.2
    audio = mix_events(dur, [1.35], [1.50], chime, click)
    waypoints = [
        (0.00, (420, 320), False, "move"),
        (1.35, control_point(611, 145), True, "move"),
        (3.80, (940, 360), False, "move"),
        (6.10, (420, 320), False, "move"),
    ]

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        canvas.alpha_composite(assets["panels"]["shelf"], (PANEL_X, 0))
        if s >= 1.45:
            p = ease_out_expo(clamp01((s - 1.45) / 0.50))
            win = assets["windows"]["shelf"]
            offset = round(30 * (1.0 - p))
            if p < 0.99:
                w2 = win.copy()
                w2.putalpha(w2.getchannel("A").point(lambda v: round(v * p)))
                win = w2
            canvas.alpha_composite(win, (834, 264 + offset))
        render_cursor(canvas, assets, waypoints, s)
        return canvas

    encode_clip("feature-shelf", dur, frame, audio, poster_t=3.4)


def build_notes_clip(assets: dict, chime: np.ndarray, click: np.ndarray) -> None:
    dur = 6.2
    audio = mix_events(dur, [1.35], [1.50], chime, click)
    waypoints = [
        (0.00, (420, 320), False, "move"),
        (1.35, control_point(706, 78), True, "move"),
        (3.80, (940, 340), False, "move"),
        (6.10, (420, 320), False, "move"),
    ]

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        canvas.alpha_composite(assets["panels"]["notes"], (PANEL_X, 0))
        if s >= 1.45:
            p = ease_out_expo(clamp01((s - 1.45) / 0.50))
            win = assets["windows"]["notes"]
            offset = round(30 * (1.0 - p))
            if p < 0.99:
                w2 = win.copy()
                w2.putalpha(w2.getchannel("A").point(lambda v: round(v * p)))
                win = w2
            canvas.alpha_composite(win, (842, 246 + offset))
        render_cursor(canvas, assets, waypoints, s)
        return canvas

    encode_clip("feature-notes", dur, frame, audio, poster_t=3.4)


def build_workspace_clip(assets: dict, chime: np.ndarray, click: np.ndarray) -> None:
    dur = 12.2
    # Clipboard (click Copy clean link) -> Timer -> click Pop-out (TimerPopout appears & ticks!) -> Calendar -> Docs -> Desktops -> collapse
    switches = [
        (0.00, "clipboard"),
        (2.35, "timer"),
        (5.45, "calendar"),
        (7.25, "docs"),
        (8.95, "desktops"),
    ]
    popout_click_at = 3.65
    close_at = 10.65
    audio = mix_events(dur, [1.10, 2.35, popout_click_at, 5.45, 7.25, 8.95, close_at], [1.18, popout_click_at + 0.08], chime, click)
    waypoints = [
        (0.00, (440, 260), False, "move"),
        (1.10, control_point(621, 129), True, "move"),            # Click Copy clean link
        (2.35, control_point(TABS["timer"], 27), True, "move"),   # Click Timer tab
        (popout_click_at, control_point(646, 480), True, "move"), # Click Pop out button in footer
        (5.45, control_point(TABS["calendar"], 27), True, "move"),
        (7.25, control_point(TABS["docs"], 27), True, "move"),
        (8.95, control_point(TABS["desktops"], 27), True, "move"),
        (close_at, (240, 380), True, "move"),
        (12.05, (440, 260), False, "move"),
    ]

    pop_sample = scaled(assets["frames"]["timer-popout"])
    pop_x = WIDTH - pop_sample.width - 28
    pop_y = HEIGHT - 35 - pop_sample.height - 20

    def frame(f: int, s: float) -> Image.Image:
        canvas = assets["desktop"].copy()
        if s >= close_at:
            amt = 1.0 - ease_out_expo(clamp01((s - close_at) / 0.42))
            show_panel_morph(canvas, assets, assets["panels"]["desktops"], amt)
        else:
            active_tab = "clipboard"
            for ts, name in switches:
                if s >= ts:
                    active_tab = name
            canvas.alpha_composite(assets["panels"][active_tab], (PANEL_X, 0))
            if active_tab == "clipboard" and 1.10 <= s < 2.35:
                bx, by = control_point(621, 129)
                draw = ImageDraw.Draw(canvas)
                draw.rounded_rectangle((bx - 30, by - 9, bx + 30, by + 9), 4, fill="#222a35", outline="#445266")
                label(draw, (bx, by), "Copied", 11, "#f2f4f7", anchor="mm")

        # Floating TimerPopout window stays visible and counts down live after pop-out click
        if s >= popout_click_at + 0.08:
            elapsed_since = max(0.0, s - (popout_click_at + 0.08))
            remaining = 1120 - int(elapsed_since)  # 18:40 counting down live
            pop_img = render_timer_popout(assets, remaining)
            pop_p = ease_out_expo(clamp01(elapsed_since / 0.42))
            offset_y = round(26 * (1.0 - pop_p))
            if pop_p < 0.99:
                pop_img = pop_img.copy()
                pop_img.putalpha(pop_img.getchannel("A").point(lambda v: round(v * pop_p)))
            canvas.alpha_composite(pop_img, (pop_x, pop_y + offset_y))

        render_cursor(canvas, assets, waypoints, s)
        return canvas

    encode_clip("feature-workspace", dur, frame, audio, poster_t=4.55)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=("music", "voice", "home", "shelf", "notes", "workspace"), default=None)
    args = parser.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    chime_wav = CACHE / "chime_441.wav"
    if not chime_wav.exists():
        _convert_to_wav441(CHIME_PATH, chime_wav)
    chime = _read_mono_wav(chime_wav)
    click = make_soft_click()
    assets = load_scene_assets()

    only = args.only
    if only in (None, "music"):
        music_wav = fetch_morning_blue_audio()
        chorus_cues = fetch_morning_blue_cues()
        build_music_clip(assets, music_wav, chorus_cues, chime, click)
    if only in (None, "voice"):
        voice_wav = generate_voice_tts(api_key)
        build_voice_clip(assets, voice_wav, chime, click)
    if only in (None, "home"):
        build_home_clip(assets, chime, click)
    if only in (None, "shelf"):
        build_shelf_clip(assets, chime, click)
    if only in (None, "notes"):
        build_notes_clip(assets, chime, click)
    if only in (None, "workspace"):
        build_workspace_clip(assets, chime, click)
    print("[done] Feature video render complete.")


if __name__ == "__main__":
    main()
