import { afterEach, describe, expect, it, vi } from "vitest";
import { applyStoredTheme, chooseTheme, currentTheme, storedTheme, subscribeTheme, THEME_KEY } from "./theme";

afterEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  vi.restoreAllMocks();
});

describe("the theme", () => {
  it("follows the system until a choice is saved", () => {
    expect(storedTheme()).toBeNull();
    expect(currentTheme()).toBe("light"); // the test setup's matchMedia says light
    applyStoredTheme();
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });

  it("saves a choice, sets it on <html>, and tells subscribers", () => {
    const onChange = vi.fn();
    const stop = subscribeTheme(onChange);
    chooseTheme("dark");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(currentTheme()).toBe("dark");
    expect(onChange).toHaveBeenCalledTimes(1);
    stop();
    chooseTheme("light");
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("applies a saved choice on load, and ignores a value it does not know", () => {
    window.localStorage.setItem(THEME_KEY, "dark");
    applyStoredTheme();
    expect(document.documentElement.dataset.theme).toBe("dark");
    window.localStorage.setItem(THEME_KEY, "sepia");
    applyStoredTheme();
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });

  it("still switches the page when storage is blocked", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    chooseTheme("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(storedTheme()).toBeNull();
  });

  it("picks up a choice made in another tab", () => {
    const onChange = vi.fn();
    const stop = subscribeTheme(onChange);
    window.localStorage.setItem(THEME_KEY, "dark");
    window.dispatchEvent(new StorageEvent("storage", { key: THEME_KEY, newValue: "dark" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(onChange).toHaveBeenCalledTimes(1);
    stop();
  });
});
