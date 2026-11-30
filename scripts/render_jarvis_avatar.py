"""Render the original Jarvis cursor drawing into a Qt-readable sprite sheet."""

import json
from pathlib import Path
import subprocess

from PySide6.QtGui import QImage, qRgba


ASSETS = Path(__file__).resolve().parents[1] / "assets" / "assistant" / "jarvis"
CELLS = 18
TILE = CELLS * 4
COLUMNS = 18
RENDER = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const Jarvis = { register: look => { Jarvis.palette = look.pal; }, ditherKit: options => options };
const context = vm.createContext({ window: { Jarvis }, Jarvis });
for (const name of ['jarvis.js', '12-sidekick.js']) vm.runInContext(fs.readFileSync(name, 'utf8'), context);
const frames = [];
for (const [mode, count] of [['idle', 1], ['listen', 288], ['think', 288], ['talk', 288]]) {
  const state = { mode, t: 0, dt: 1 / 24, open: 1, sleepy: 0 };
  if (mode === 'listen') state.heard = 0.5;
  for (let i = 0; i < count; i++) {
    const cells = Array(18 * 18).fill(0);
    state.t = i / 24;
    Jarvis.jarvis.cursor({ L: Jarvis.palette.length - 1, put(x, y, level) {
      const cell = Math.round(y) * 18 + Math.round(x);
      cells[cell] = Math.max(cells[cell], level);
    }}, 8, 8, 4, 1, state);
    frames.push(cells);
  }
}
process.stdout.write(JSON.stringify({ frames, palette: Jarvis.palette }));
"""


def main():
    source = json.loads(subprocess.run(["node", "-e", RENDER], cwd=ASSETS, capture_output=True, check=True).stdout)
    frames = source["frames"]
    image = QImage(TILE * COLUMNS, TILE * ((len(frames) + COLUMNS - 1) // COLUMNS),
                   QImage.Format.Format_ARGB32)
    image.fill(0)
    colors = [qRgba(*rgb, 255) for rgb in source["palette"]]
    for index, cells in enumerate(frames):
        tile_x, tile_y = index % COLUMNS * TILE, index // COLUMNS * TILE
        for position, level in enumerate(cells):
            if level:
                x, y = tile_x + position % CELLS * 4, tile_y + position // CELLS * 4
                for dy in range(3):
                    for dx in range(3):
                        image.setPixel(x + dx, y + dy, colors[level])
    if not image.save(str(ASSETS / "cursor.png")):
        raise RuntimeError("Could not save the Jarvis cursor sprite sheet.")


if __name__ == "__main__":
    main()
