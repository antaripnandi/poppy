# Poppy AI Engineering Guide (`AGENTS.md`)
> High-density, context-compacted technical reference for AI agents and pair-programmers working on Poppy.

---

## 1. Project Overview & Philosophy
- **What Poppy Is:** A top-bezel Dynamic Notch and Productivity Island for Windows 11/10 built with Python 3.11 and Qt 6 (`PySide6`).
- **Design Metaphor:** Desktop dashboard with direct tabs, separate player/lyrics areas, and selectable layout and appearance modes. See DESIGNS.md.
- **Appearance:** `"Soft"` is the active layout theme (legacy `"Classic"` migrates transparently via `normalize_appearance`). Home order is customizable through Settings' draggable preview and Alt + arrows; validate complete four-card permutations, save on Done and cancel on close. Reuse live widgets so rearranging never loses notes or media state.
- **Senior Developer Decision Ladder (Ponytail Rules):**
  1. **YAGNI First:** Never add scaffolding, speculative abstractions, or unused features.
  2. **Zero Bloat / Zero AI Slop:** No garish border lines, no emojis in code, no bloated external dependencies. Pure stdlib + `PySide6` + `ctypes` Win32 API only.
  3. **High Craft & Quality:** Never break accessibility, typography metrics, error handling, or test suites.

---

## 2. Directory Architecture & Responsibilities

```
poppy/
├── main.py                     # Entry point, single-instance enforcement (QLockFile + QLocalServer), tray icon & app lifecycle
├── config.json                 # Persistent JSON settings (themes, notch geometry, enabled tabs, screentime)
├── requirements.txt            # Minimal dependencies (PySide6, winsdk, pypresence, psutil, pywin32)
├── core/
│   ├── window.py               # DynamicNotchWindow: Frameless top-docked window, 4-state machine, DWM masking, animations
│   ├── live_conversation.py    # LiveConversation, LiveTools, LivePlanReview, LiveAccessibility, LiveDesktop, LiveEcho, LiveHistory (Jarvis)
│   ├── screen_assistant.py     # Gemini visual crop assistant + pointer/scroll verification
│   ├── dictation_api.py        # Voice typing APIs (dictation_api, dictation_live, dictation_windows)
│   ├── screentime_manager.py   # ScreenTimeManager: Active foreground app tracking, AFK idle detection, daily goals & streak
│   ├── lyrics_manager.py       # LyricsManager: Multi-provider lyrics client (Spotify, LRCLIB, NetEase, lyrics.ovh) & LRC parser
│   ├── media_manager.py        # GSMTC media session tracking, seek smoothing, thumbnail LRU cache
│   ├── spotify_playback.py     # Spotify OAuth PKCE + Connect playback volume control
│   ├── app_mixer.py            # Per-app Windows Core Audio session mixer
│   ├── system_controls.py      # AudioPeakMeter (Core Audio), SystemAudioController, SystemBrightnessController (WMI + DDC/CI)
│   ├── system_tools.py         # CaffeineManager (SetThreadExecutionState), ScreenSnip, Eyedropper, Workstation Lock
│   ├── pomodoro.py             # Pomodoro sprint timer state machine (work, short break, long break cycles)
│   ├── discord_rpc.py          # Minimalist Discord Rich Presence integration
│   ├── storage.py              # App data paths, atomic writes, DPAPI secret protection
│   ├── updates.py              # Signed release check via GitHub + SHA-256 verification
│   └── weather_manager.py      # Lightweight asynchronous weather provider
├── ui/
│   ├── components.py           # Reusable UI primitives: AnimatedTabStrip, CapsuleSlider, SpotifyLyricsWidget, LyricLineWidget, ToggleSwitch
│   ├── views.py                # Primary tab views: HomeTabView, MusicTabView, TimerTabView, ShelfTabView, NotesTabView
│   ├── extended_views.py       # Extended modular views: Calendar, Clipboard, Docs, Desktops, Launcher, ScreenAnnotationOverlay
│   ├── live_assistant.py       # Jarvis LiveBubble & tool orchestration controller
│   ├── screen_assistant.py     # ScreenAssistant, RegionPicker, LiveInk, ScreenMarker
│   ├── dictation.py            # DictationController, pill HUD & dictation_settings
│   ├── actions.py              # ActionPanel & ActionController
│   ├── settings_window.py      # Dedicated 12-page Settings Window (860x640) with frosted Bento cards and zero-artifact scroll
│   ├── styles.py               # Theme presets & QSS engine
│   ├── theme.py                # Surface tokens, home card order, and Light/Dark stylesheet compiler
│   └── icons.py                # Fluent icon codepoints and Segoe Fluent font family helpers
└── tests/                      # Automated pytest suite (offscreen Qt + Windows service doubles)
    ├── test_live_assistant.py              # Jarvis Live session, tools, UIA, plan review, permissions
    ├── test_dictation.py                   # Voice typing protocol, recovery, clipboard safety, cleanup
    ├── test_screen_assistant.py            # ScreenAssistant capture, highlight, pointer approval
    ├── test_lyrics_and_timeline.py         # LRC parsing, synced lyrics widget, slider scrubbing
    ├── test_screentime_and_animation.py    # Screen time tracking, streak calculation, center-pop geometry
    ├── test_extended_tabs.py               # Extended tabs instantiation, Bento layouts, CapsuleSlider APIs
    ├── test_audit_fixes.py                 # Single-instance enforcement, theme tokens, styling integrity
    └── test_audit_regressions.py           # Targeted bug-fix regression suite
```

---

## 3. Runtime Lifecycle & Process Management

### Single-Instance Enforcement
Multiple running Poppy processes cause invisible overlap, audio hook collisions, and stale UI rendering.
- `core/instance.py` uses a per-user `QLockFile` and `QLocalServer` in the app data folder.
- A second launch activates the existing app. Never terminate an app based on a PID file.
- Use `POPPY_DATA_DIR` for an isolated development profile and stub system services during tests.

### Development & Python Environment
- **Workspace Interpreter:** `C:\Users\banta\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe`
- **Run Poppy:** `python poppy/main.py`
- **Run Tests:** `python -m pytest poppy/tests/` (Use `--live-services` to include provider checks).

---

## 4. State Machine & Window Geometry

`DynamicNotchWindow` operates across 4 distinct states (`NotchState`):
1. `COLLAPSED` (`240x30`): Compact clock with artwork and visualizer bars during a media session. When hover preview is enabled, the pill opens Peek even without a media session. Battery is shown on Home only.
2. `PEEK` (`316x108`): Compact hover player with artwork on the left and metadata, transport, and seeking on the right. The speaker opens a vertical volume slider. The context menu provides media source selection, mute, and sound output. Use artwork, a fixed color, or the layout surface with readable contrast. Pill and peek clicks open Home by default and respect the Open to setting. Keep the full-size peek content centered while the native window animates.
3. `ISLAND` (`420x64`): Floating interactive notification or system prompt island.
4. `EXPANDED` (`1120x500` by default): Home supports a mini-player, four dashboard cards and a ranked Screen Time panel. Settings controls section visibility. All enabled tabs are directly visible. There is no More overflow. Clamp to the active display. Put Screen Time beside the cards on wide panels and below them on narrow panels. Scroll Home content when needed, keeping the mini-player above it.

### Smooth Center-Pop Animation
When expanding or collapsing, the notch must animate symmetrically from the horizontal center:
```python
start_x = screen.x() + (screen.width() - current_w) // 2
target_x = screen.x() + (screen.width() - target_w) // 2
```
Never animate from left/right or introduce horizontal jitter.
Keep child height-for-width constraints inside the pages. The outer layout must accept intermediate geometry on Windows so page minimums do not snap the window to its final height.

### Settings Window Interaction
When the Settings button is pressed (`open_settings`):
- The notch drawer **immediately collapses** to `NotchState.COLLAPSED` so Settings (`840x580`) is completely unobscured.
- Settings opens cleanly centered on the active screen comfortably below the collapsed pill.

---

## 5. Critical Qt Pitfalls & Architectural Invariants

### 1. ScrollArea Baseline Slicing Bug (MANDATORY RULE)
- **Problem:** If a widget inside `QScrollArea(widgetResizable=True)` does not enforce layout constraints, `QScrollArea` squishes the container down to viewport height. In a song with 30+ lyrics, each line gets compressed to 7px–17px, slicing off the bottom half of letters horizontally!
- **Rule:** Every scroll container inside `QScrollArea` **MUST** set:
  ```python
  self.lines_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
  ```
- In addition, dynamic rows (`LyricLineWidget`) must call `setMinimumHeight(44)` (or `56` when active) and account for `fontMetrics().height() + 18px` padding in `sizeHint()`.

### 2. Qt CSS Has No `line-height`
- Qt Stylesheets do not implement the CSS `line-height` property. Setting `line-height` in QSS is silently ignored or corrupts font bounding boxes.
- Always configure typography using explicit `QFont` objects on `QLabel` (`QFont("Segoe UI", 18, QFont.Weight.ExtraBold)`), letting Qt font metrics calculate accurate dimensions.

### 3. Transparent ScrollBar Corners
- Standard Qt scroll areas generate an unstyled gray checkered square in the bottom-right corner when both scrollbars are defined.
- Always standardize scroll areas using `_make_scroll_area()`:
  - `setHorizontalScrollBarPolicy(ScrollBarAlwaysOff)`
  - `QScrollBar::corner { background: transparent; border: none; }`
  - `QScrollBar:horizontal { height: 0px; }`

### 4. Background Click-Through Transparency
- Translucent frameless windows in Windows intercept clicks across their full bounding box if not masked.
- `DynamicNotchWindow` updates its click-mask dynamically via `self.setMask(QRegion(rounded_path.toFillPolygon().toPolygon()))` so clicks outside the rounded notch pass directly to the desktop or background apps.

---

## 6. Testing & Quality Verification Contract
All tests in `poppy/tests/` protect public interfaces and behaviors:
- `LyricLineWidget`: Must preserve `time_sec`, `_lbl`, `_is_active`, `clicked = Signal(float)`, `set_active(bool)`, and `font-weight: 800` / `700` in stylesheet.
- `SpotifyLyricsWidget`: Must preserve `set_synced_lyrics(list)`, `set_plain_lyrics(str)`, `update_playback_time(float)`, `seek_requested = Signal(float)`, `_line_buttons`, and `content_stack`.
- `ScreenTimeManager`: Must track foreground sessions, streak time, top application breakdown, and emit `stats_updated`.
- `CapsuleSlider`: Must maintain standard `QSlider` APIs (`value()`, `setValue()`, `setRange()`, `isSliderDown()`) with custom 30px pill painting.

Always run:
```bash
python -m pytest poppy/tests/
```
Ensure the full suite passes with zero warnings before committing changes. Commit and push each verified set of requested edits to the branch's configured upstream. Keep unrelated changes out of the commit.
