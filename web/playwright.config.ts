import { defineConfig, devices } from "@playwright/test";

/** The browser smoke test (spec 0013, AC-18): the built /design page in headless Chromium. Run `pnpm build` first. */
const PORT = 4173;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: `pnpm exec vite preview --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}/design`,
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
  },
});
