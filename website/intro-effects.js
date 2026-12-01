import chromeSource from "./liquid-chrome.glsl?raw";

const motion = matchMedia("(prefers-reduced-motion: reduce)");

function playChromeFallback(background) {
  const video = background.querySelector(".chrome-flow");
  function sync() {
    if (motion.matches || document.hidden) {
      video.pause();
      return;
    }
    video.play().catch(() => {});
  }
  video.addEventListener("playing", () => background.setAttribute("data-flowing", ""));
  video.addEventListener("error", () => background.removeAttribute("data-flowing"));
  document.addEventListener("visibilitychange", sync);
  motion.addEventListener("change", sync);
  sync();
}

function installChrome(canvas) {
  const gl = canvas.getContext("webgl2", { antialias: false, powerPreference: "low-power" });
  const background = canvas.parentElement;
  if (!gl) {
    playChromeFallback(background);
    return;
  }

  const vertex = `#version 300 es
    const vec2 corners[3] = vec2[3](vec2(-1., -1.), vec2(3., -1.), vec2(-1., 3.));
    void main() { gl_Position = vec4(corners[gl_VertexID], 0., 1.); }`;
  const program = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, chromeSource]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    playChromeFallback(background);
    return;
  }
  gl.useProgram(program);
  const uniform = (name) => gl.getUniformLocation(program, name);
  for (const [name, value] of Object.entries({
    uAmplitude: .34, uDetail: 4, uSharpness: 1.35, uDepth: .83, uPresence: 1,
    uRoughness: .4, uExposure: .75, uLight: 0,
  })) gl.uniform1f(uniform(name), value);
  gl.uniform2f(uniform("uFrequency"), 3.2, 3);
  gl.uniform2f(uniform("uShift"), .08, -.04);
  gl.uniform3f(uniform("uTint"), .58, .66, .8);
  const time = uniform("uTime");
  let frame;
  let visible = false;
  let lastPaint = 0;

  function draw(now) {
    if (gl.isContextLost()) return;
    gl.uniform1f(time, motion.matches ? .55 : now * .00058);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function animate(now) {
    if (now - lastPaint >= 42) {
      draw(now);
      lastPaint = now;
    }
    frame = requestAnimationFrame(animate);
  }

  function syncMotion() {
    cancelAnimationFrame(frame);
    if (gl.isContextLost()) return;
    if (visible && !document.hidden && !motion.matches) frame = requestAnimationFrame(animate);
    else if (visible && motion.matches) draw(0);
  }

  new ResizeObserver(() => {
    if (gl.isContextLost()) return;
    const ratio = canvas.clientHeight / Math.max(1, canvas.clientWidth);
    const width = Math.min(900, Math.round(canvas.clientWidth * .8), Math.floor(Math.sqrt(540000 / ratio)));
    const height = Math.round(width * canvas.clientHeight / Math.max(1, canvas.clientWidth));
    if (!width || !height) return;
    canvas.width = width;
    canvas.height = height;
    gl.viewport(0, 0, width, height);
    gl.uniform2f(uniform("uResolution"), width, height);
    gl.uniform1f(uniform("uUnit"), Math.max(height * 1.9, width * .64));
    draw(performance.now());
    canvas.dataset.rendered = "true";
  }).observe(canvas);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    syncMotion();
  }).observe(canvas);
  canvas.addEventListener("webglcontextlost", () => {
    cancelAnimationFrame(frame);
    delete canvas.dataset.rendered;
    playChromeFallback(background);
  }, { once: true });
  document.addEventListener("visibilitychange", syncMotion);
  motion.addEventListener("change", syncMotion);
}

function installParticleTitle(root) {
  const heading = root.querySelector("h1");
  const canvas = root.querySelector("canvas");
  const context = canvas.getContext("2d");
  if (!context) return Promise.resolve();
  let playing = false;
  let frame;
  let finish;

  function gather(onFinish) {
    if (motion.matches) {
      onFinish();
      return;
    }
    const bounds = canvas.getBoundingClientRect();
    if (bounds.bottom <= 0 || bounds.top >= innerHeight || !bounds.width) {
      onFinish();
      return;
    }
    canvas.width = Math.round(bounds.width);
    canvas.height = Math.round(bounds.height);
    for (const word of heading.children) {
      const rect = word.getBoundingClientRect();
      const style = getComputedStyle(word);
      context.font = style.fontWeight + " " + style.fontSize + " " + style.fontFamily;
      context.letterSpacing = style.letterSpacing;
      context.fillStyle = style.color;
      const metrics = context.measureText(word.textContent);
      const baseline = rect.top - bounds.top + (rect.height + metrics.actualBoundingBoxAscent - metrics.actualBoundingBoxDescent) / 2;
      context.fillText(word.textContent, rect.left - bounds.left, baseline);
    }

    const { width, height } = canvas;
    const pixels = context.getImageData(0, 0, width, height).data;
    const groups = [[], []];
    const step = Math.max(2, Math.round(width / 310));
    for (let y = 0; y < height; y += step) {
      for (let x = 0; x < width; x += step) {
        const index = (y * width + x) * 4;
        if (pixels[index + 3] < 140) continue;
        const red = pixels[index] - pixels[index + 1] > 50;
        groups[Number(red)].push([x, y, (Math.random() - .5) * 156, (Math.random() - .5) * 82, Math.random() * 135]);
      }
    }
    if (!groups[0].length) {
      onFinish();
      return;
    }
    playing = true;
    root.classList.add("is-gathering");
    const start = performance.now();
    finish = () => {
      cancelAnimationFrame(frame);
      context.clearRect(0, 0, width, height);
      root.classList.remove("is-gathering");
      playing = false;
      onFinish();
    };

    function draw(now) {
      context.clearRect(0, 0, width, height);
      if (motion.matches || now - start > 1010 || root.clientWidth !== Math.round(bounds.width) - 64) {
        finish();
        return;
      }
      groups.forEach((points, index) => {
        context.fillStyle = index ? "#ff7877" : "#f2f4f7";
        const size = step * .78;
        for (const [x, y, dx, dy, delay] of points) {
          const progress = Math.max(0, Math.min(1, (now - start - delay) / 820));
          const scatter = (1 - progress) ** 3;
          context.globalAlpha = .18 + .82 * progress;
          context.fillRect(x + dx * scatter, y + dy * scatter, size, size);
        }
      });
      context.globalAlpha = 1;
      frame = requestAnimationFrame(draw);
    }
    frame = requestAnimationFrame(draw);
  }

  const ready = new Promise((resolve) => {
    if (motion.matches || (location.hash && location.hash !== "#top")) {
      resolve();
      return;
    }
    Promise.race([document.fonts.ready, new Promise((done) => setTimeout(done, 550))])
      .then(() => gather(resolve));
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && playing) finish();
  });
  return ready;
}

function scramble(heading) {
  if (motion.matches) return;
  const original = heading.textContent;
  const source = document.createElement("span");
  source.className = "scramble-source";
  source.textContent = original;
  heading.setAttribute("aria-label", original);
  heading.replaceChildren(source);
  const start = performance.now();
  let lastStep = -1;
  function decode(now) {
    const elapsed = now - start;
    if (motion.matches || elapsed >= 490) {
      delete heading.dataset.scrambleValue;
      heading.textContent = original;
      heading.removeAttribute("aria-label");
      return;
    }
    const step = Math.floor(elapsed / 38);
    if (step !== lastStep) {
      lastStep = step;
      heading.dataset.scrambleValue = Array.from(original, (letter, index) => {
        if (/\s|[.]/.test(letter) || index < original.length * elapsed / 475) return letter;
        return "·:+"[Math.floor(Math.random() * 3)];
      }).join("");
    }
    requestAnimationFrame(decode);
  }
  requestAnimationFrame(decode);
}

const reveal = () => {
  document.documentElement.setAttribute("data-reveal-mounted", "");
  document.querySelectorAll("[data-intro-step]").forEach((element, index) => {
    element.style.setProperty("--reveal-delay", index * 125 + "ms");
    element.classList.add("is-revealed");
  });

  const observer = new IntersectionObserver((entries) => {
    entries.filter((entry) => entry.isIntersecting).forEach(({ target }, index) => {
      observer.unobserve(target);
      const delay = target.matches(".tour-screen") ? 360 : target.matches(".tour-controls") ? 490 : index * 105;
      target.style.setProperty("--reveal-delay", delay + "ms");
      target.classList.add("is-revealed");
      for (const heading of target.matches("[data-scramble]") ? [target] : target.querySelectorAll("[data-scramble]")) {
        setTimeout(() => scramble(heading), delay + 130);
      }
    });
  }, { threshold: .14 });
  document.querySelectorAll("[data-reveal]").forEach((item) => observer.observe(item));
};

document.documentElement.classList.add("reveal-ready");
export const openingReady = installParticleTitle(document.querySelector(".intro-heading")).then(reveal);
installChrome(document.querySelector(".intro-chrome"));
