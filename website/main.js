import "lenis/dist/lenis.css";
import Lenis from "lenis";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import tourData from "./chapters.json";
import { openingReady } from "./intro-effects.js";
import { inject } from "@vercel/analytics";

// Initialize Vercel Web Analytics
inject();

gsap.registerPlugin(ScrollTrigger);

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

const siteHeader = document.querySelector(".site-header");
if (siteHeader) {
  const syncHeader = () => siteHeader.toggleAttribute("data-scrolled", window.scrollY > 24);
  window.addEventListener("scroll", syncHeader, { passive: true });
  syncHeader();
}

// ---------------------------------------------------------------------------
// 41-Second Full Walkthrough (#tour)
// ---------------------------------------------------------------------------
const tour = document.querySelector(".tour");
const tourVideo = document.querySelector("#walkthrough");
const tourControls = document.querySelector(".tour-controls");
const tourSurface = tour?.querySelector(".video-surface");
const scrubber = document.querySelector(".scrubber");
const wheel = document.querySelector(".wheel");
const marker = document.querySelector(".wheel-marker");
const chapterNav = document.querySelector(".chapters");
const chapterName = document.querySelector("#chapter-name");
const chapterDetail = document.querySelector("#chapter-detail");
const hotspots = document.querySelector(".video-hotspots");

if (tour && tourVideo && tourControls && tourSurface && scrubber && wheel && marker && chapterNav && chapterName && chapterDetail && hotspots) {
  const { screen, panelWidth, tabs: tabBounds } = tourData;
  const previewOffsets = { home: 1.95, music: 2.25, voice: 1.55, shelf: 2.75, notes: 2.15 };
  let duration = 0;
  const chapters = tourData.chapters.map((chapter) => {
    const start = duration;
    duration += chapter.seconds;
    return { ...chapter, start, preview: start + (previewOffsets[chapter.id] ?? 0.95) };
  });

  let activeChapter;
  let wantedTime = null;
  let playbackFrame = 0;
  let pausedByUser = false;
  let hasStarted = false;

  const setPlaying = (playing) => {
    tourSurface.setAttribute("aria-label", playing ? "Pause walkthrough" : "Play walkthrough");
  };

  const formatTime = (seconds) => {
    const whole = Math.floor(seconds);
    return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  };

  const chapterAt = (time) => chapters.findLast((c) => c.start <= time) ?? chapters[0];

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
    const valueText = formatTime(time) + ", " + chapter.name;
    if (scrubber.getAttribute("aria-valuetext") !== valueText) scrubber.setAttribute("aria-valuetext", valueText);
    const zoomed = (time < 3.9 && hasStarted) ||
      (chapter === chapters.at(-1) && time > chapter.start + 0.6 && time < chapter.start + 2.4);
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
    if (wantedTime === null || tourVideo.readyState < HTMLMediaElement.HAVE_METADATA || tourVideo.seeking) return;
    const target = wantedTime;
    wantedTime = null;
    if (Math.abs(tourVideo.currentTime - target) > 0.035) tourVideo.currentTime = target;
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
    const id = location.hash.slice(1);
    if (!id || document.getElementById(id)) return;
    const chapter = chapters.find((item) => item.id === id);
    if (!chapter) return;
    seek(chapter.preview);
    tour.scrollIntoView({ behavior: reducedMotion.matches ? "instant" : "smooth" });
  }

  tourSurface.addEventListener("click", () => {
    if (!tourVideo.paused) {
      pausedByUser = true;
      tourVideo.pause();
      return;
    }
    pausedByUser = false;
    if (tourVideo.ended || tourVideo.currentTime >= duration - 0.05) seek(0);
    tourVideo.play().catch(() => {
      tourSurface.dataset.cue = "Play walkthrough";
    });
  });

  scrubber.max = String(duration);
  scrubber.addEventListener("input", () => seek(Number(scrubber.value)));
  tourVideo.addEventListener("loadedmetadata", flushSeek);
  tourVideo.addEventListener("waiting", () => {
    if (!tourVideo.paused) tourSurface.dataset.cue = "Loading walkthrough…";
  });
  tourVideo.addEventListener("playing", () => delete tourSurface.dataset.cue);
  tourVideo.addEventListener("error", () => {
    tourSurface.dataset.cue = "Walkthrough unavailable";
    tourSurface.disabled = true;
  });
  tourVideo.addEventListener("seeked", flushSeek);
  tourVideo.addEventListener("timeupdate", () => {
    if (!tourVideo.seeking && wantedTime === null) paint(tourVideo.currentTime);
  });

  function followPlayback() {
    paint(tourVideo.currentTime);
    if (!tourVideo.paused) playbackFrame = requestAnimationFrame(followPlayback);
  }

  tourVideo.addEventListener("play", () => {
    hasStarted = true;
    setPlaying(true);
    cancelAnimationFrame(playbackFrame);
    followPlayback();
  });
  tourVideo.addEventListener("pause", () => {
    if (!hasStarted) tourSurface.dataset.cue = "Play walkthrough";
    else delete tourSurface.dataset.cue;
    setPlaying(false);
    cancelAnimationFrame(playbackFrame);
  });
  tourVideo.addEventListener("ended", () => {
    setPlaying(false);
    paint(duration);
  });
  window.addEventListener("hashchange", onHash);

  tourVideo.controls = false;
  tourControls.hidden = false;
  tourSurface.hidden = false;
  paint(0);
  onHash();

  openingReady.then(() => {
    new IntersectionObserver(([entry]) => {
      if (entry.intersectionRatio < 0.5) {
        tourVideo.pause();
      } else if (!reducedMotion.matches && !pausedByUser) {
        tourVideo.play().catch(() => {});
      }
    }, { threshold: 0.5 }).observe(tourVideo);
  });
}

// ---------------------------------------------------------------------------
// Per-Feature Sticky Scroll Showcase (#features) + Lenis + GSAP ScrollTrigger
// ---------------------------------------------------------------------------
const stages = [...document.querySelectorAll("[data-feature-stage]")];
const dwells = [...document.querySelectorAll("[data-feature-dwell]")];
const featureVideos = [];

function clamp01(value) {
  return value < 0 ? 0 : value > 1 ? 1 : value;
}

function setActiveSound(targetVideo) {
  for (const item of featureVideos) {
    const active = item.video === targetVideo && !targetVideo.muted;
    if (item.video !== targetVideo) {
      item.video.muted = true;
    }
    item.soundBtn.setAttribute("aria-pressed", String(active));
    item.soundBtn.querySelector("span").textContent = active ? "Sound on" : "Sound";
  }
}

for (const stage of stages) {
  const video = stage.querySelector(".demo-video");
  const surface = stage.querySelector(".video-surface");
  const soundBtn = stage.querySelector(".sound-toggle");
  if (!video || !surface || !soundBtn) continue;

  const entry = {
    video,
    surface,
    soundBtn,
    pausedByUser: false,
    hasStarted: false,
  };
  featureVideos.push(entry);

  video.controls = false;
  surface.hidden = false;
  soundBtn.hidden = false;

  const setPlayingLabel = (playing) => {
    const title = stage.querySelector("h3")?.textContent ?? "feature";
    surface.setAttribute("aria-label", `${playing ? "Pause" : "Play"} ${title} demo`);
  };

  surface.addEventListener("click", () => {
    if (!video.paused) {
      entry.pausedByUser = true;
      video.pause();
      return;
    }
    entry.pausedByUser = false;
    video.play().catch(() => {
      surface.dataset.cue = "Play demo";
    });
  });

  soundBtn.addEventListener("click", () => {
    const willUnmute = video.muted;
    video.muted = !willUnmute;
    setActiveSound(video);
    if (willUnmute && video.paused) {
      entry.pausedByUser = false;
      video.play().catch(() => {});
    }
  });

  video.addEventListener("playing", () => {
    entry.hasStarted = true;
    delete surface.dataset.cue;
    setPlayingLabel(true);
  });
  video.addEventListener("pause", () => {
    if (!entry.hasStarted) surface.dataset.cue = "Play demo";
    else if (entry.pausedByUser) surface.dataset.cue = "Paused — click to play";
    setPlayingLabel(false);
  });
  video.addEventListener("error", () => {
    surface.dataset.cue = "Demo unavailable";
    surface.disabled = true;
    soundBtn.hidden = true;
  });
}

openingReady.then(() => {
  const videoObserver = new IntersectionObserver((entries) => {
    for (const ioEntry of entries) {
      const item = featureVideos.find((v) => v.video === ioEntry.target);
      if (!item) continue;
      if (ioEntry.intersectionRatio < 0.42) {
        item.video.pause();
      } else if (!reducedMotion.matches && !item.pausedByUser) {
        item.video.play().catch(() => {});
      }
    }
  }, { threshold: [0, 0.42, 0.75] });

  for (const item of featureVideos) {
    videoObserver.observe(item.video);
  }
});

// Subtle pointer 3D tilt & spotlight glare on each card (WorkSection.tsx)
for (const card of document.querySelectorAll("[data-tilt-card]")) {
  card.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch" || reducedMotion.matches) return;
    const rect = card.getBoundingClientRect();
    const x = clamp01((event.clientX - rect.left) / Math.max(1, rect.width));
    const y = clamp01((event.clientY - rect.top) / Math.max(1, rect.height));
    card.style.setProperty("--tilt-x", ((0.5 - y) * 4).toFixed(2) + "deg");
    card.style.setProperty("--tilt-y", ((x - 0.5) * 4).toFixed(2) + "deg");
    card.style.setProperty("--card-scale", "1.004");
    card.style.setProperty("--glare-x", Math.round(x * 100) + "%");
    card.style.setProperty("--glare-y", Math.round(y * 100) + "%");
    card.style.setProperty("--glare-opacity", "1");
  });
  card.addEventListener("pointerleave", () => {
    card.style.removeProperty("--tilt-x");
    card.style.removeProperty("--tilt-y");
    card.style.removeProperty("--card-scale");
    card.style.removeProperty("--glare-opacity");
  });
}

// Lenis smooth inertia scrolling + GSAP ScrollTrigger choreography (matching portfolio)
if (!reducedMotion.matches) {
  const lenis = new Lenis({
    duration: 1.2,
    easing: (t) => Math.min(1, 1.001 - Math.pow(2, -10 * t)),
    orientation: "vertical",
    gestureOrientation: "vertical",
    smoothWheel: true,
    wheelMultiplier: 1.0,
    touchMultiplier: 1.2,
    prevent: (node) => Boolean(node.closest(".wheel")),
  });

  lenis.on("scroll", ScrollTrigger.update);
  gsap.ticker.add((time) => {
    lenis.raf(time * 1000);
  });
  gsap.ticker.lagSmoothing(0);

  for (const link of document.querySelectorAll('.site-header a[href^="#"]')) {
    link.addEventListener("click", (event) => {
      const target = document.querySelector(link.getAttribute("href"));
      if (!target) return;
      event.preventDefault();
      lenis.scrollTo(target, { offset: -(document.querySelector(".site-header")?.offsetHeight ?? 64) });
    });
  }

  const mm = gsap.matchMedia();
  mm.add("(min-width: 651px) and (prefers-reduced-motion: no-preference)", () => {
    for (const stage of stages) {
      const titleStage = stage.querySelector("[data-title-stage]");
      const titleInner = stage.querySelector(".feature-stage-title-inner");
      const titleHeading = stage.querySelector("[data-title-reveal]");
      const dwell = stage.querySelector("[data-feature-dwell]");
      const cardShell = stage.querySelector(".feature-card-shell");

      if (titleStage && titleHeading) {
        gsap.fromTo(
          titleHeading,
          { clipPath: "inset(0 100% 0 0)", opacity: 0.15 },
          {
            clipPath: "inset(0 0% 0 0)",
            opacity: 1,
            duration: 0.95,
            ease: "expo.out",
            scrollTrigger: {
              trigger: titleStage,
              start: "top 75%",
              toggleActions: "play none none reverse",
            },
          }
        );
      }

      if (titleInner) {
        gsap.to(titleInner, {
          scale: 0.91,
          opacity: 0.16,
          y: -28,
          ease: "none",
          scrollTrigger: {
            trigger: stage,
            start: "top 20%",
            end: "center top",
            scrub: 0.5,
          },
        });
      }

      if (dwell && cardShell) {
        gsap.fromTo(
          cardShell,
          { scale: 0.93, y: 52, opacity: 0.84 },
          {
            scale: 1,
            y: 0,
            opacity: 1,
            ease: "none",
            scrollTrigger: {
              trigger: dwell,
              start: "top bottom",
              end: "top top",
              scrub: 0.65,
            },
          }
        );
      }
    }
  });

  // Gentle scroll-idle dwell settle matching WorkSection.tsx
  let idleTimer = 0;
  let settleCooldown = 0;
  let isSettling = false;

  const clearSettle = () => {
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = 0;
    }
  };

  window.addEventListener("scroll", () => {
    if (isSettling || window.innerWidth <= 650) return;
    clearSettle();
    idleTimer = setTimeout(() => {
      let bestTargetY = null;
      let bestDistance = Infinity;
      const headerHeight = document.querySelector(".site-header")?.offsetHeight ?? 0;
      for (const dwell of dwells) {
        const rect = dwell.getBoundingClientRect();
        const offsetTop = rect.top - headerHeight;
        if (offsetTop >= -150 && offsetTop <= 150) {
          const dist = Math.abs(offsetTop);
          if (dist > 12 && dist < bestDistance) {
            bestDistance = dist;
            bestTargetY = window.scrollY + offsetTop;
          }
        }
      }
      if (bestTargetY !== null) {
        isSettling = true;
        lenis.scrollTo(bestTargetY, { duration: 0.55 });
        clearTimeout(settleCooldown);
        settleCooldown = setTimeout(() => {
          isSettling = false;
        }, 600);
      }
    }, 180);
  }, { passive: true });

  for (const eventName of ["wheel", "touchstart", "keydown"]) {
    window.addEventListener(eventName, () => {
      clearSettle();
      isSettling = false;
    }, { passive: true });
  }
}
