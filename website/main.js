import tourData from "./chapters.json";
import { openingReady } from "./intro-effects.js";
import "./feature-orbit.js";

const tour = document.querySelector(".tour");
const video = document.querySelector("#walkthrough");
const controls = document.querySelector(".tour-controls");
const surface = document.querySelector(".video-surface");
const scrubber = document.querySelector(".scrubber");
const wheel = document.querySelector(".wheel");
const marker = document.querySelector(".wheel-marker");
const chapterNav = document.querySelector(".chapters");
const chapterName = document.querySelector("#chapter-name");
const chapterDetail = document.querySelector("#chapter-detail");
const hotspots = document.querySelector(".video-hotspots");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

const { screen, panelWidth, tabs: tabBounds } = tourData;
const previewOffsets = { home: 1.95, music: 2.25, voice: 1.55, shelf: 2.75, notes: 2.15 };
let duration = 0;
const chapters = tourData.chapters.map((chapter) => {
  const start = duration;
  duration += chapter.seconds;
  return { ...chapter, start, preview: start + (previewOffsets[chapter.id] ?? .95) };
});

let activeChapter;
let wantedTime = null;
let playbackFrame = 0;
let pausedByUser = false;
let hasStarted = false;

function setPlaying(playing) {
  surface.setAttribute("aria-label", playing ? "Pause walkthrough" : "Play walkthrough");
}

function formatTime(seconds) {
  const whole = Math.floor(seconds);
  return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
}

function chapterAt(time) {
  return chapters.findLast((chapter) => chapter.start <= time) ?? chapters[0];
}

function paint(time) {
  const chapter = chapterAt(time);
  scrubber.value = String(time);
  marker.style.setProperty("--position", (time / duration * 100) + "%");
  for (const item of chapters) {
    const played = Math.max(0, Math.min(1, (time - item.start) / item.seconds));
    if (played !== item.played) {
      item.played = played;
      item.button.style.setProperty("--played", (played * 100) + "%");
    }
  }
  const formatted = formatTime(time);
  const valueText = formatted + ", " + chapter.name;
  if (scrubber.getAttribute("aria-valuetext") !== valueText) scrubber.setAttribute("aria-valuetext", valueText);
  const zoomed = (time < 3.9 && hasStarted) ||
    (chapter === chapters.at(-1) && time > chapter.start + .6 && time < chapter.start + 2.4);
  const closed = chapter === chapters.at(-1) && time >= chapter.start + 3.2;
  hotspots.hidden = !tabBounds[chapter.id] || zoomed || closed;
  if (activeChapter === chapter) return;
  activeChapter?.button.removeAttribute("aria-current");
  chapter.button.setAttribute("aria-current", "true");
  chapterName.textContent = chapter.name;
  chapterDetail.textContent = chapter.detail;
  activeChapter = chapter;
  const buttonLeft = chapter.button.offsetLeft;
  const buttonRight = buttonLeft + chapter.button.offsetWidth;
  const maxLeft = wheel.scrollLeft + wheel.clientWidth;
  if (buttonLeft < wheel.scrollLeft || buttonRight > maxLeft) {
    wheel.scrollLeft = Math.max(0, buttonLeft - (wheel.clientWidth - chapter.button.offsetWidth) / 2);
  }
}

function flushSeek() {
  if (wantedTime === null || video.readyState < HTMLMediaElement.HAVE_METADATA || video.seeking) return;
  const target = wantedTime;
  wantedTime = null;
  if (Math.abs(video.currentTime - target) > .035) video.currentTime = target;
}

function seek(time) {
  wantedTime = Math.max(0, Math.min(time, duration - 1 / 30));
  paint(wantedTime);
  flushSeek();
}

for (const chapter of chapters) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = chapter.name;
  button.style.setProperty("--length", chapter.seconds);
  button.addEventListener("click", () => seek(chapter.preview));
  chapter.button = button;
  chapterNav.append(button);

  const bounds = tabBounds[chapter.id];
  if (!bounds) continue;
  const [x, width] = bounds;
  const hotspot = document.createElement("button");
  hotspot.type = "button";
  hotspot.tabIndex = -1;
  hotspot.setAttribute("aria-label", "Jump to " + chapter.name);
  Object.assign(hotspot.style, {
    left: (0.5 + (x - (panelWidth + width) / 2) / screen.width) * 100 + "%",
    width: width / screen.width * 100 + "%",
    top: 14 / screen.height * 100 + "%",
    height: 27 / screen.height * 100 + "%",
  });
  hotspot.addEventListener("click", () => {
    seek(chapter.preview);
    chapter.button.focus({ preventScroll: true });
  });
  hotspots.append(hotspot);
}

function onHash() {
  const chapter = chapters.find((item) => "#" + item.id === location.hash);
  if (!chapter) return;
  seek(chapter.preview);
  tour.scrollIntoView({ behavior: reducedMotion.matches ? "instant" : "smooth" });
}

surface.addEventListener("click", () => {
  if (!video.paused) {
    pausedByUser = true;
    video.pause();
    return;
  }
  pausedByUser = false;
  if (video.ended || video.currentTime >= duration - .05) seek(0);
  video.play().catch(() => {
    surface.dataset.cue = "Play walkthrough";
  });
});

scrubber.max = String(duration);
scrubber.addEventListener("input", () => seek(Number(scrubber.value)));
video.addEventListener("loadedmetadata", flushSeek);
video.addEventListener("waiting", () => {
  if (!video.paused) surface.dataset.cue = "Loading walkthrough…";
});
video.addEventListener("playing", () => delete surface.dataset.cue);
video.addEventListener("error", () => {
  surface.dataset.cue = "Walkthrough unavailable";
  surface.disabled = true;
});
video.addEventListener("seeked", flushSeek);
video.addEventListener("timeupdate", () => {
  if (!video.seeking && wantedTime === null) paint(video.currentTime);
});
function followPlayback() {
  paint(video.currentTime);
  if (!video.paused) playbackFrame = requestAnimationFrame(followPlayback);
}

video.addEventListener("play", () => {
  hasStarted = true;
  setPlaying(true);
  cancelAnimationFrame(playbackFrame);
  followPlayback();
});
video.addEventListener("pause", () => {
  if (!hasStarted) surface.dataset.cue = "Play walkthrough";
  else delete surface.dataset.cue;
  setPlaying(false);
  cancelAnimationFrame(playbackFrame);
});
video.addEventListener("ended", () => {
  setPlaying(false);
  paint(duration);
});
window.addEventListener("hashchange", onHash);
for (const card of document.querySelectorAll(".feature-card[href]")) {
  card.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch" || reducedMotion.matches) return;
    const bounds = card.getBoundingClientRect();
    const x = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width));
    const y = Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height));
    card.style.setProperty("--tilt-x", ((.5 - y) * 13) + "deg");
    card.style.setProperty("--tilt-y", ((x - .5) * 13) + "deg");
    card.style.setProperty("--glare-x", (x * 100) + "%");
    card.style.setProperty("--glare-y", (y * 100) + "%");
  });
  card.addEventListener("pointerleave", () => {
    card.style.removeProperty("--tilt-x");
    card.style.removeProperty("--tilt-y");
  });
  card.addEventListener("click", (event) => {
    if (card.hash !== location.hash || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onHash();
  });
}

video.controls = false;
controls.hidden = false;
surface.hidden = false;
paint(0);
onHash();

openingReady.then(() => {
  new IntersectionObserver(([entry]) => {
    if (entry.intersectionRatio < .5) {
      video.pause();
    } else if (!reducedMotion.matches && !pausedByUser) {
      video.play().catch(() => {});
    }
  }, { threshold: .5 }).observe(video);
});
