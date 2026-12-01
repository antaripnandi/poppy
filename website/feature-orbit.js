// Elliptical card motion inspired by OrbitImages by Dominik Koch (React Bits).
const stage = document.querySelector(".feature-grid");
const cards = [...stage.querySelectorAll(".feature-card")];
const enabled = matchMedia("(min-width: 700px) and (prefers-reduced-motion: no-preference)");
const lap = Math.PI * 2;
const rotation = -.045;
let angle = Math.PI / 2;
let radiusX = 0;
let radiusY = 0;
let frame = 0;
let lastTime = 0;
let visible = false;
let drag = null;
let suppressClick = false;

function draw() {
  const hovered = drag?.moved ? null : stage.querySelector(".feature-card:hover");
  const positions = cards.map((card, index) => {
    const phase = angle + index * lap / cards.length;
    const x = Math.cos(phase) * radiusX;
    const y = Math.sin(phase) * radiusY;
    return {
      card,
      x: x * Math.cos(rotation) - y * Math.sin(rotation),
      y: x * Math.sin(rotation) + y * Math.cos(rotation),
      depth: (Math.sin(phase) + 1) / 2,
    };
  });
  const center = positions.find(({ card }) => card === hovered);
  for (const { card, x, y, depth } of positions) {
    const active = card === hovered;
    const dx = center && !active ? x - center.x : 0;
    const dy = center && !active ? y - center.y : 0;
    const distance = Math.hypot(dx, dy);
    const push = distance ? Math.max(4, 43 - distance * .065) / distance : 0;
    card.style.setProperty("--orbit-x", `${x}px`);
    card.style.setProperty("--orbit-y", `${y}px`);
    card.style.setProperty("--orbit-shift-x", `${dx * push}px`);
    card.style.setProperty("--orbit-shift-y", `${dy * push}px`);
    card.style.setProperty("--orbit-scale", .86 + .14 * depth);
    card.style.setProperty("--orbit-light", active ? 1 : .83 + .17 * depth);
    card.style.zIndex = active ? 11 : Math.round(depth * 8);
  }
}

function update(time) {
  frame = 0;
  if (lastTime) angle = (angle + Math.min(50, time - lastTime) * lap / 56000) % lap;
  lastTime = time;
  draw();
  syncMotion();
}

function syncMotion() {
  const running = enabled.matches && visible && !drag &&
    !document.hidden && !stage.querySelector(".feature-card:hover, .feature-card:focus-visible");
  if (running) {
    if (!frame) frame = requestAnimationFrame(update);
  } else {
    cancelAnimationFrame(frame);
    frame = 0;
    lastTime = 0;
  }
}

function resize() {
  if (!enabled.matches) return;
  const maxHeight = Math.max(...cards.map((card) => card.offsetHeight));
  radiusX = Math.max(0, (stage.clientWidth - cards[0].offsetWidth) / 2 - 20);
  radiusY = Math.max(0, (stage.clientHeight - maxHeight) / 2 - 12);
  draw();
}

function configure() {
  stage.classList.toggle("is-orbiting", enabled.matches);
  resize();
  syncMotion();
}

for (const card of cards) {
  for (const event of ["pointerenter", "pointerleave"]) {
    card.addEventListener(event, () => {
      if (enabled.matches) draw();
      syncMotion();
    });
  }
}
for (const event of ["focusin", "focusout"]) {
  stage.addEventListener(event, () => queueMicrotask(syncMotion));
}

stage.addEventListener("dragstart", (event) => {
  if (enabled.matches) event.preventDefault();
});
stage.addEventListener("pointerdown", (event) => {
  if (!enabled.matches || !event.isPrimary || event.button !== 0) return;
  suppressClick = false;
  drag = { id: event.pointerId, start: event.clientX, angle, moved: false };
  syncMotion();
});
window.addEventListener("pointermove", (event) => {
  if (drag?.id !== event.pointerId) return;
  const distance = event.clientX - drag.start;
  if (!drag.moved && Math.abs(distance) < 7) return;
  drag.moved = true;
  stage.classList.add("is-dragging");
  angle = (drag.angle - distance / Math.max(1, radiusX)) % lap;
  draw();
});
function finishDrag(event) {
  if (drag?.id !== event.pointerId) return;
  suppressClick = event.type === "pointerup" && drag.moved;
  drag = null;
  stage.classList.remove("is-dragging");
  if (enabled.matches) draw();
  syncMotion();
}
window.addEventListener("pointerup", finishDrag);
window.addEventListener("pointercancel", finishDrag);
stage.addEventListener("click", (event) => {
  if (!suppressClick || event.detail === 0) return;
  suppressClick = false;
  event.preventDefault();
  event.stopPropagation();
}, true);

new ResizeObserver(resize).observe(stage);
new IntersectionObserver(([entry]) => {
  visible = entry.isIntersecting;
  syncMotion();
}).observe(stage);
enabled.addEventListener("change", configure);
document.addEventListener("visibilitychange", syncMotion);
configure();
