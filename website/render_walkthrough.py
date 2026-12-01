"""Render the silent Poppy walkthrough from the native capture assets."""

import json
from math import hypot, pi, sin
import os
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
TOUR = json.loads((ROOT / "chapters.json").read_text(encoding="utf-8-sig"))
CHAPTERS = TOUR["chapters"]
WIDTH, HEIGHT, FPS = TOUR["frame"]["width"], TOUR["frame"]["height"], 30
SCALE = WIDTH / TOUR["screen"]["width"]
PANEL_X = round((WIDTH - TOUR["panelWidth"] * SCALE) / 2)
UI_DELAY = .12
PEEK_AT = .46
OPEN_AT = 1.52
TAB_AT = .60
ACTION_AT = 1.45
SHELF_OPEN_AT = .56
SHELF_TAB_AT = 1.18
PIN_AT = 2.16
STOP_AT = 4.55
COPIED_AT = 5.33
PASTE_AT = 6.12
VOICE_TOP = 458
MIXER_OPEN_AT = 2.62
MIXER_CHANGE_AT = 3.61
MIXER_CLOSE_AT = 4.72
HOME_SCROLL_AT = 5.15
TABS = {name: bounds[0] for name, bounds in TOUR["tabs"].items()}
WORDS = "Hey, this is Poppy. Abe, kal subah nau baje milte hain.".split()
LYRICS = [
    "I woke up this morning on the wrong side of the bed",
    "The hazy sunrise wraps a veil around my head",
    "I can't get motivated, the swimming thoughts are drowning in my head",
    "And if by some coincidence I do just what they said",
]

FONT_DIR = Path(os.environ["WINDIR"]) / "Fonts"
FONTS = {
    (size, bold): ImageFont.truetype(str(FONT_DIR / ("segoeuib.ttf" if bold else "segoeui.ttf")), size)
    for size, bold in [(11, False), (12, True), (14, False), (14, True), (24, False)]
}


def picture(name):
    with Image.open(ASSETS / f"app-{name}.webp") as image:
        return image.convert("RGBA")


def ease(progress):
    progress = min(1, max(0, progress))
    return progress * progress * (3 - 2 * progress)


def scaled(image):
    return image.resize((round(image.width * SCALE), round(image.height * SCALE)), Image.Resampling.LANCZOS)


def rounded_image(image, radius):
    image = scaled(image)
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius, fill=255)
    image.putalpha(mask)
    return image


def label(draw, point, words, size, color, *, bold=False, anchor=None):
    draw.text(point, words, font=FONTS[size, bold], fill=color, anchor=anchor)


frames = {name: picture(name) for name in (*TABS, "pill", "peek", "home-screen-time", "pinned-file", "pinned-note")}
panels = {name: scaled(frames[name]) for name in TABS}
windows = {
    "shelf": rounded_image(frames["pinned-file"], 9),
    "notes": rounded_image(frames["pinned-note"], 9),
}
pill = scaled(frames["pill"])
peek = scaled(frames["peek"])
# Rebuild the scroll viewport from the top and bottom native captures. The
# header and footer stay in place while the Home cards move by 123 Qt pixels.
home_scroll_y, home_scroll_end = round(129 * SCALE), round(456 * SCALE)
scroll_distance = round(123 * SCALE)
home_scroll_bounds = (round(28 * SCALE), home_scroll_y, round(756 * SCALE), home_scroll_end)
home_scroll = Image.new("RGBA", (
    home_scroll_bounds[2] - home_scroll_bounds[0],
    home_scroll_end - home_scroll_y + scroll_distance,
))
home_scroll.alpha_composite(panels["home"].crop(home_scroll_bounds))
home_scroll.alpha_composite(scaled(frames["home-screen-time"]).crop(home_scroll_bounds), (0, scroll_distance))
voice_pills = {state: scaled(picture("voice-" + state)) for state in ("ready", "listening", "processing", "copied")}
mixer_states = [scaled(picture(name)) for name in ("mixer", "mixer-lowered")]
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

# Supersample the Windows-style pointer to keep its outline crisp.
pointer = Image.new("RGBA", (108, 132))
shape = [(8, 5), (8, 91), (31, 68), (47, 103), (61, 96), (46, 62), (78, 62)]
ImageDraw.Draw(pointer).polygon(shape, fill="#fafafa", outline="#1c1c1b", width=6)
pointer = pointer.resize((19, 23), Image.Resampling.LANCZOS)


def show_pill(canvas):
    canvas.alpha_composite(pill, ((WIDTH - pill.width) // 2, 0))


def music(seconds):
    panel = frames["music"].copy()
    draw = ImageDraw.Draw(panel)
    progress = max(0, min(1, (seconds - ACTION_AT - UI_DELAY) / 4.7))
    draw.rectangle((46, 310, 367, 356), fill="#000000")
    x = 54
    draw.rounded_rectangle((x, 320, x + 306, 324), 2, fill="#3b3b41")
    draw.rounded_rectangle((x, 320, x + round(306 * (54 + progress * 5) / 247), 324), 2, fill="#e8e8e7")
    label(draw, (x, 339), f"0:{54 + round(progress * 5):02}", 11, "#dadce0")
    label(draw, (361, 354), "4:07", 11, "#dadce0", anchor="rb")
    lyric_position = progress * len(LYRICS)
    active = min(len(LYRICS) - 1, int(lyric_position))
    for i, lyric in enumerate(LYRICS):
        words = lyric.split()
        weights = [max(2, len(word)) + 1 for word in words]
        voiced = min(1, lyric_position - i) * sum(weights)
        x, y = 420, 154 + i * 57
        left = x
        font = FONTS[14, i == active]
        elapsed = 0
        for word, weight in zip(words, weights):
            width = font.getlength(word + " ")
            if x + width > left + 297:
                x = left
                y += 20
            if i == active:
                fraction = max(0, min(1, (voiced - elapsed) / weight))
                level = 92 if fraction == 0 else round(153 + 102 * fraction)
                color = (level, level, level)
            else:
                color = "#a2a1aa"
            draw.text((x, y), word, fill=color, font=font)
            x += width
            elapsed += weight
    draw.rectangle((189, 362, 224, 397), fill="#000000")
    if seconds < ACTION_AT + UI_DELAY:
        draw.polygon([(203, 374), (213, 380), (203, 386)], fill="#f7f5f1")
    else:
        draw.rectangle((202, 374, 205, 386), fill="#f7f5f1")
        draw.rectangle((209, 374, 212, 386), fill="#f7f5f1")
    return panel


def dictation(canvas, seconds):
    show_pill(canvas)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((355, 155, 925, 380), 16, fill="#faf7ef")
    draw.line((356, 198, 924, 198), fill="#e4dfd5")
    label(draw, (381, 176), "Draft", 14, "#675e56", bold=True, anchor="lm")
    if seconds < ACTION_AT + UI_DELAY:
        state = "ready"
    elif seconds < STOP_AT + UI_DELAY:
        state = "listening"
    elif seconds < COPIED_AT:
        state = "processing"
    else:
        state = "copied"
    voice_pill = voice_pills[state]
    canvas.alpha_composite(voice_pill, ((WIDTH - voice_pill.width) // 2, VOICE_TOP))

    count = min(len(WORDS), max(0, int((seconds - 1.68) * 4) + 1))
    if state == "listening":
        draw.ellipse((789, 172, 797, 180), fill="#b53932")
        label(draw, (806, 176), "Speaking", 12, "#79332d", bold=True, anchor="lm")
    elif state == "processing":
        label(draw, (901, 176), "Finishing…", 12, "#675e56", bold=True, anchor="rm")
    elif seconds >= PASTE_AT:
        label(draw, (901, 176), "Pasted into draft", 12, "#3b5947", bold=True, anchor="rm")
    elif state == "copied":
        label(draw, (901, 176), "Copied to clipboard", 12, "#675e56", bold=True, anchor="rm")

    if state != "ready":
        text_color = "#20201e" if seconds >= PASTE_AT else "#665850"
        label(draw, (381, 231), " ".join(WORDS[:min(4, count)]), 24, text_color)
        label(draw, (381, 271), " ".join(WORDS[4:count]), 24, text_color)
    caption = " ".join(WORDS[max(0, count - 5):count]) if state == "listening" else ""
    if caption:
        draw.rounded_rectangle((539, 423, 741, 446), 6, fill="#1a1e25")
        label(draw, (640, 435), caption, 11, "#faf9f4", anchor="mm")
    if state == "copied":
        result = "Copied to clipboard" if seconds < PASTE_AT else "Ctrl+V · Pasted from clipboard"
        draw.rounded_rectangle((503, 628, 777, 660), 6, fill="#14181e")
        label(draw, (640, 644), result, 14, "#faf9f4", anchor="mm")



def show_panel_amount(canvas, name, amount):
    if amount <= 0:
        show_pill(canvas)
        return
    panel = panels[name]
    width = round(pill.width + (panel.width - pill.width) * amount)
    height = round(pill.height + (panel.height - pill.height) * amount)
    x = (panel.width - width) // 2
    canvas.alpha_composite(panel.crop((x, 0, x + width, height)), (PANEL_X + x, 0))


def show_scene(canvas, name, seconds):
    if name == "home":
        if PEEK_AT + UI_DELAY <= seconds < OPEN_AT + UI_DELAY:
            canvas.alpha_composite(peek, ((WIDTH - peek.width) // 2, 0))
        else:
            show_panel_amount(canvas, name, ease((seconds - OPEN_AT - UI_DELAY) / .38))
        if MIXER_OPEN_AT + UI_DELAY <= seconds < MIXER_CLOSE_AT + UI_DELAY:
            canvas.alpha_composite(mixer_states[int(seconds >= MIXER_CHANGE_AT + UI_DELAY)], control_point(313, 243))
        if seconds >= HOME_SCROLL_AT:
            offset = round(scroll_distance * ease((seconds - HOME_SCROLL_AT) / .53))
            x, y, _, end = home_scroll_bounds
            canvas.alpha_composite(home_scroll.crop((0, offset, home_scroll.width, end - y + offset)), (PANEL_X + x, y))
        return
    if name == "voice":
        dictation(canvas, seconds)
        return
    canvas.alpha_composite(scaled(music(seconds)) if name == "music" else panels[name], (PANEL_X, 0))
    reveal_at = (PIN_AT if name == "shelf" else ACTION_AT) + UI_DELAY
    if name in ("notes", "shelf") and seconds >= reveal_at:
        item = windows[name]
        offset = round(28 * (1 - ease((seconds - reveal_at) / .5)))
        canvas.alpha_composite(item, (826, 266 + offset))


def control_point(x, y):
    return PANEL_X + round(x * SCALE), round(y * SCALE)


CURSOR_ORIGIN = (420, 229)
CLOSE_AT = 3.2
routes = []
previous = CURSOR_ORIGIN
action_targets = {
    "music": control_point(207, 380),
    "voice": (640, VOICE_TOP + round(23 * SCALE)),
    "notes": control_point(700, 75),
}
for index, chapter in enumerate(CHAPTERS):
    name = chapter["id"]
    route = [(0, previous, False)]
    if name == "home":
        route.extend([(PEEK_AT, (640, 11), False), (OPEN_AT, (640, 11), True),
                      (MIXER_OPEN_AT, control_point(507, 227), True),
                      (MIXER_CHANGE_AT, control_point(473, 323), True),
                      (MIXER_CLOSE_AT, control_point(717, 417), True),
                      (HOME_SCROLL_AT, control_point(663, 349), False)])
    elif name == "shelf":
        route.extend([
            (SHELF_OPEN_AT, (640, 13), True),
            (SHELF_TAB_AT, control_point(TABS["shelf"], 27), True),
            (PIN_AT, control_point(611, 144), True),
        ])
    else:
        target = control_point(741, 479) if name == "voice" else control_point(TABS[name], 27)
        route.append((TAB_AT, target, True))
    if name in action_targets:
        route.append((ACTION_AT, action_targets[name], True))
    if name == "voice":
        listening = voice_pills["listening"]
        stop = ((WIDTH - listening.width) // 2 + round(106 * SCALE), VOICE_TOP + round(22 * SCALE))
        route.append((STOP_AT, stop, True))
    if index == len(CHAPTERS) - 1:
        route.extend([(CLOSE_AT, (505, 391), True), (chapter["seconds"] - .1, CURSOR_ORIGIN, False)])
    previous = route[-1][1]
    routes.append(route)


def cursor(canvas, route, seconds):
    position = route[0][1]
    last_click = None
    for (departure, start, _), (arrival, end, click) in zip(route, route[1:]):
        if seconds >= arrival:
            position = end
            if click:
                last_click = arrival
            continue
        dx, dy = end[0] - start[0], end[1] - start[1]
        distance = max(1, hypot(dx, dy))
        travel = min(arrival - departure, max(.23, distance / 590))
        progress = ease((seconds - arrival + travel) / travel)
        bend = min(28, distance * .11) * sin(pi * progress)
        position = (start[0] + dx * progress - dy * bend / distance,
                    start[1] + dy * progress + dx * bend / distance)
        break
    x, y = round(position[0]), round(position[1])
    if last_click is not None and 0 <= (seconds - last_click) / .34 < 1:
        pulse = (seconds - last_click) / .34
        radius = round(7 + 13 * pulse)
        glow = Image.new("RGBA", (radius * 2 + 4, radius * 2 + 4))
        ImageDraw.Draw(glow).ellipse((2, 2, radius * 2 + 1, radius * 2 + 1), outline=(255, 213, 190, round(210 * (1 - pulse))), width=2)
        canvas.alpha_composite(glow, (x - radius - 2, y - radius - 2))
    canvas.alpha_composite(pointer, (x, y))


def frame_at(index, seconds):
    name = CHAPTERS[index]["id"]
    canvas = desktop.copy()
    if name == "shelf" and seconds < SHELF_TAB_AT + UI_DELAY:
        if seconds < SHELF_OPEN_AT + UI_DELAY:
            show_scene(canvas, "voice", CHAPTERS[index - 1]["seconds"])
        else:
            show_panel_amount(canvas, "home", ease((seconds - SHELF_OPEN_AT - UI_DELAY) / .30))
    elif index == len(CHAPTERS) - 1 and seconds >= CLOSE_AT + UI_DELAY:
        show_panel_amount(canvas, name, 1 - ease((seconds - CLOSE_AT - UI_DELAY) / .34))
    elif index > 0 and seconds < TAB_AT + UI_DELAY:
        previous = CHAPTERS[index - 1]
        show_scene(canvas, previous["id"], previous["seconds"])
    else:
        show_scene(canvas, name, seconds)
    cursor(canvas, routes[index], seconds)
    scale = 1
    if name == "home":
        scale += .35 * ease((seconds - .4) / 1.13) * (1 - ease((seconds - 2.1) / 1.4))
    elif index == len(CHAPTERS) - 1:
        scale += .25 * ease((seconds - .60) / .45) * (1 - ease((seconds - 1.06) / 1.33))
    if scale > 1:
        crop_width = WIDTH / scale
        x = (WIDTH - crop_width) / 2
        canvas = canvas.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC, box=(x, 0, x + crop_width, HEIGHT / scale))
    return canvas.convert("RGB")


def main():
    music(3.1).save(ASSETS / "app-music-lyrics.webp", quality=92, method=6)
    poster = frame_at(0, .94)
    poster.save(ROOT / "public" / "poppy-preview.webp", quality=88, method=6)
    target = ASSETS / "poppy-walkthrough-draft.mp4"
    temp = target.with_suffix(".pending.mp4")
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{WIDTH}x{HEIGHT}",
        "-framerate", str(FPS), "-i", "-", "-an", "-c:v", "libx264", "-preset", "fast",
        "-crf", "20", "-pix_fmt", "yuv420p", "-g", "12", "-keyint_min", "12", "-movflags", "+faststart",
        str(temp),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for i, chapter in enumerate(CHAPTERS):
            for number in range(round(chapter["seconds"] * FPS)):
                encoder.stdin.write(frame_at(i, number / FPS).tobytes())
            print(chapter["name"], flush=True)
        encoder.stdin.close()
        if encoder.wait():
            raise SystemExit("FFmpeg could not encode the walkthrough")
    temp.replace(target)


if __name__ == "__main__":
    main()
