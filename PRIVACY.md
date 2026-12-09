# Privacy Policy & Legal Notice — Poppy Dynamic Notch

**Effective Date:** December 8, 2026  
**Publisher:** Antarip Nandi (`Antarip`)  
**Product:** Poppy Dynamic Notch (`Antarip.PoppyDynamicNotch`)  
**Website:** <https://poppy.antarip.in>  
**Source Repository:** <https://github.com/antaripnandi/poppy>

---

## 1. Overview & Zero Developer Data Collection

Poppy Dynamic Notch ("Poppy") is a free, open-source Windows desktop application developed by Antarip Nandi.

**We do not operate backend servers for Poppy, and we do not collect, store, track, sell, or share your personal data, telemetry, crash analytics, or usage profiles.**

---

## 2. Data Stored Locally on Your Device

All personal workspace data created or managed by Poppy remains strictly on your Windows PC under `%LOCALAPPDATA%\Poppy`:

- **Settings & Preferences:** Theme, layout, tab configuration, and feature toggles (`config.json`).
- **Notes & Drop Shelf:** Quick notes and metadata for files you pin or drop onto the shelf.
- **Clipboard History (Disabled by Default):** When enabled by you, copied text snippets and screenshots are stored locally on your device.
- **Screen Time Statistics (Disabled by Default):** When enabled by you, active application usage durations are aggregated locally on your device.
- **User-Provided Credentials:** If you enter third-party API keys (such as Tavily, Gemini, Groq, or OpenRouter) or connect Spotify, Poppy encrypts supported secrets locally using the Windows Data Protection API (DPAPI / `CryptProtectData`) tied to your Windows user account.

---

## 3. Optional & Third-Party Network Services

Certain optional features make direct HTTPS/WebSocket requests from your device to third-party services only when those features are active or triggered:

1. **Voice Typing, Screen Assistant & Talk to Poppy (Opt-In / Bring Your Own Key):**
   - Disabled by default (`dictation.enabled: false`).
   - Only when you enable these features and provide your own API key are voice audio, dictated text, prompts, or user-selected screenshots sent directly from your PC to the provider you configured:
     - **Google Gemini** (`generativelanguage.googleapis.com`)
     - **Groq** (`api.groq.com`)
     - **OpenRouter** (`openrouter.ai`)
     - **Tavily** (`api.tavily.com`, if optional web research is enabled and configured)
   - Your use of these providers is governed by their respective terms and privacy policies.

2. **Synced Lyrics & Optional Spotify Integration:**
   - When media playback is active and lyrics lookup runs, Poppy sends the currently playing track title and artist to public lyrics services — **LRCLIB** (`lrclib.net`), **lyrics.ovh** (`api.lyrics.ovh`), and/or **NetEase Music** (`music.163.com`).
   - If you voluntarily sign in to Spotify or provide Spotify playback credentials, Poppy communicates directly with Spotify endpoints (`accounts.spotify.com`, `api.spotify.com`, `spclient.wg.spotify.com`) via localhost OAuth callback (`127.0.0.1`).

3. **Weather & Approximate City Lookup:**
   - Weather forecasts and city search query **Open-Meteo** (`api.open-meteo.com`, `geocoding-api.open-meteo.com`).
   - If no city is set manually, Poppy performs a coarse, IP-based city lookup via **GeoJS** (`get.geojs.io`) or **ipapi.co** (`ipapi.co`). Precise GPS/OS geolocation is never accessed.

4. **Discord Rich Presence (Optional):**
   - Communicates strictly via local inter-process communication (IPC) with a running Discord desktop client on your PC. No data is transmitted by Poppy to Discord servers over the internet.

5. **Update Checks:**
   - Queries GitHub Releases (`api.github.com/repos/antaripnandi/poppy/releases/latest`) to check whether a newer version is available.

---

## 4. System Permissions & Capabilities

Poppy requests only the Windows capabilities required to function as a top-of-screen desktop overlay:

- **Microphone:** Accessed only while you actively invoke Voice Typing or Talk to Poppy.
- **Screen Capture:** Accessed only when you explicitly capture a screenshot or invoke Screen Assistant.
- **Clipboard & Active Window Titles:** Opt-in features that are **disabled by default** and never leave your device.
- **Full Trust (`runFullTrust`):** Required on Windows Desktop so Poppy can render an always-on-top notch overlay, read Windows System Media Transport Controls (SMTC), adjust per-app audio volumes, switch virtual desktops, and listen for user-configured global hotkeys.

---

## 5. Data Retention & Deletion

You remain in full control of your data at all times:

- Disable optional features (Clipboard History, Screen Time, Voice Typing, Weather, Lyrics, or Discord RPC) at any time in Poppy's Settings.
- Permanently erase all locally stored settings, notes, history, and encrypted tokens by deleting `%LOCALAPPDATA%\Poppy` or uninstalling Poppy.

---

## 6. Children's Privacy

Poppy is a general-purpose desktop productivity utility and is not directed to children under 13 (or the applicable age of digital consent in your jurisdiction). We do not knowingly collect personal information from children.

---

## 7. Open-Source & Third-Party Licenses

Poppy Dynamic Notch is licensed under the **MIT License** (see [LICENSE](LICENSE)).

Poppy dynamically links **PySide6 / Qt** under the **GNU Lesser General Public License v3 (LGPLv3)** and includes other open-source components (such as Python, PyInstaller, psutil, pypresence, pywin32, winsdk, nvidia-ml-py, Open-Meteo city datasets, and Rubik Spray Paint font). Full license texts and version notices are bundled in the `Third-party/` directory inside every distribution.

---

## 8. Trademarks & Affiliation Disclaimer

Poppy Dynamic Notch is an independent open-source project and is **not** affiliated with, endorsed by, sponsored by, or officially connected with Microsoft Corporation, Apple Inc., Google LLC, Spotify AB, Discord Inc., Groq Inc., OpenRouter, or Tavily. All product names, logos, and trademarks are the property of their respective owners and are used strictly for descriptive compatibility purposes.

---

## 9. Disclaimer of Warranty & Limitation of Liability

TO THE MAXIMUM EXTENT PERMITTED BY APPLICABLE LAW, POPPY IS PROVIDED **"AS IS"**, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE, AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES, OR OTHER LIABILITY ARISING FROM THE USE OF THIS SOFTWARE, AS SET FORTH IN THE MIT LICENSE.

---

## 10. Contact

Questions, privacy requests, or legal notices can be submitted via:

- **GitHub Issues:** <https://github.com/antaripnandi/poppy/issues>
- **Website:** <https://poppy.antarip.in>
