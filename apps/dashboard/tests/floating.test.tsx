import { render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { FloatingMode } from "@/components/FloatingMode";
import type { DesktopBridge } from "@/lib/desktop";

afterEach(() => {
  delete window.vinxaDesktop;
  delete document.documentElement.dataset.floating;
});

describe("floating mode", () => {
  it("marks the page while the desktop app floats it, and unmarks it after", () => {
    let send: (floating: boolean) => void = () => {};
    let unsubscribed = false;
    window.vinxaDesktop = {
      onCommand: () => () => {},
      report: () => {},
      onFloating(callback) {
        send = callback;
        return () => (unsubscribed = true);
      },
    } satisfies DesktopBridge;

    const { unmount } = render(<FloatingMode />);
    send(true);
    expect(document.documentElement.dataset.floating).toBe("true");
    send(false);
    expect(document.documentElement.dataset.floating).toBeUndefined();
    unmount();
    expect(unsubscribed).toBe(true);
  });

  it("does nothing in a normal browser", () => {
    render(<FloatingMode />);
    expect(document.documentElement.dataset.floating).toBeUndefined();
  });
});
