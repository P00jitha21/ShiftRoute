import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

const here = dirname(fileURLToPath(import.meta.url));

function projectRoot(start) {
  let dir = start;
  while (!existsSync(join(dir, "config", "policy.yaml"))) {
    const parent = dirname(dir);
    if (parent === dir) throw new Error("config/policy.yaml not found above " + start);
    dir = parent;
  }
  return dir;
}

const API_ROUTES = [
  "auth", "jobs", "plans", "me", "exports", "disruptions",
  "ops", "assistant", "tickets", "web", "chat", "admin", "adjustments",
];

export default defineConfig(({ mode, command }) => {
  const env = loadEnv(mode, here, "");
  const target = env.API_PROXY_TARGET;
  if (command === "serve" && !target) {
    throw new Error("Set API_PROXY_TARGET in .env.development");
  }

  return {
    base: env.APP_BASE || "/app/",
    plugins: [react()],
    build: {
      outDir: env.BUILD_OUT_DIR || resolve(projectRoot(here), "web_dist"),
      emptyOutDir: true,
    },
    server: {
      proxy: target
        ? { [`^/(${API_ROUTES.join("|")})(/|\\?|$)`]: target }
        : undefined,
    },
  };
});