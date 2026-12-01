# Poppy website

The dark hero uses a one-time particle reveal and a full-page Liquid Chrome background. Feature headings decode as they enter view, and the cards tilt when hovered. Motion respects reduced-motion preferences. The Liquid Chrome shader is adapted from React Bits under its [license notice](public/react-bits-license.txt), with a silent video fallback for browsers without WebGL2.

The site bundles Bricolage Grotesque and Instrument Sans under the SIL Open Font License. See the [Bricolage Grotesque](assets/bricolage-grotesque-OFL.txt) and [Instrument Sans](assets/instrument-sans-OFL.txt) notices.

Run the local preview from this directory with Node.js 22.12 or later.

```powershell
npm ci
npm run dev
```

Vite prints the local URL. Run `npm run build` to produce a static site in `dist/`.

Local development serves the matching Windows installer from the project's `dist/` directory when it exists. The production build links to GitHub Releases by default. Set `POPPY_INSTALLER_URL` to a published HTTPS installer URL and `POPPY_SITE_URL` to the public HTTPS site URL at build time to enable direct download and an absolute social-preview image URL. The local installer is never included in the static site build.

The site uses one silent video that plays when in view. Use the segmented timeline to jump to a feature or select the video to pause or resume. The film combines native Qt captures from an isolated Poppy profile with fictional content. The full desktop shots preserve the notch proportions from the reference screenshot, with brief close-ups at the start and end. The voice scene is an illustrative English and Roman Hindi transcript.

The finished MP4 ships with the site. To regenerate it on Windows with Pillow and FFmpeg installed, run `python render_walkthrough.py` from this directory. Chapter order and durations live in `chapters.json`.

The Music chapter displays lyrics from [Morning Blue](https://www.joshwoodward.com/song/MorningBlue) by Josh Woodward under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The original [cover art](https://commons.wikimedia.org/wiki/File:Josh_Wooward_-_The_Simple_Life.jpg) by Josh Woodward was resized under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

The poppy mark comes from the desktop app. The wallpaper was generated for the preview.
