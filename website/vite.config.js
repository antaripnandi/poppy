import { createReadStream, readFileSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig, loadEnv } from "vite";

const releases = "https://github.com/antaripnandi/poppy/releases/latest";
const version = readFileSync(new URL("../core/__init__.py", import.meta.url), "utf8")
  .match(/^APP_VERSION = "(\d+\.\d+\.\d+)"$/m)?.[1];
const filename = "Poppy-Setup-" + version + "-x64.exe";
const installer = fileURLToPath(new URL("../dist/" + filename, import.meta.url));
const localRoute = "/download/" + filename;
const installerSize = version ? statSync(installer, { throwIfNoEntry: false })?.size : undefined;

function httpsURL(value) {
  if (!value) return null;
  const url = new URL(value);
  if (url.protocol !== "https:") throw new Error("Published site and installer URLs must use HTTPS.");
  return url.href.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, fileURLToPath(new URL(".", import.meta.url)), "POPPY_");
  const site = httpsURL(env.POPPY_SITE_URL || "https://poppy.antarip.in");
  const publicInstaller = httpsURL(env.POPPY_INSTALLER_URL);

  return {
    plugins: [{
      name: "poppy-release-links",
      configureServer(server) {
        if (!installerSize) return;
        server.middlewares.use((request, response, next) => {
          if (request.url !== localRoute || !["GET", "HEAD"].includes(request.method)) return next();
          response.setHeader("Content-Type", "application/octet-stream");
          response.setHeader("Content-Disposition", "attachment; filename=" + filename);
          response.setHeader("Content-Length", installerSize);
          response.setHeader("X-Content-Type-Options", "nosniff");
          if (request.method === "HEAD") return response.end();
          const stream = createReadStream(installer);
          stream.on("error", () => response.destroy());
          response.on("close", () => stream.destroy());
          stream.pipe(response);
        });
      },
      transformIndexHtml(html, { server }) {
        const local = Boolean(server && installerSize);
        const url = publicInstaller ?? (local ? localRoute : releases);
        const label = url === releases ? "View Windows releases" : "Download for Windows";
        const localNote = local && !publicInstaller ? " · Local unsigned build" : "";
        return html
          .replaceAll("__INSTALLER_URL__", url)
          .replaceAll("__INSTALLER_LABEL__", label)
          .replaceAll("__INSTALLER_NOTE__", localNote)
          .replace("<!-- social-preview -->", site
            ? '<meta property="og:image" content="' + site.replace(/\/$/, "") + '/poppy-preview.webp">'
            : "");
      },
    }],
  };
});
