import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Sidebar, isCurrent } from "@/components/Sidebar";

const path = vi.hoisted(() => ({ current: "/" }));
vi.mock("next/navigation", () => ({ usePathname: () => path.current }));

afterEach(cleanup);

describe("sidebar", () => {
  it("treats a trailing slash as the same page", () => {
    expect(isCurrent("/meetings/", ["/meetings"])).toBe(true);
    expect(isCurrent("/", ["/"])).toBe(true);
    expect(isCurrent("/meetings/", ["/"])).toBe(false);
  });

  it("names every link and marks the current page; a meeting counts as Meetings", () => {
    path.current = "/meeting/";
    render(<Sidebar />);
    for (const name of ["Home", "Meetings", "Glossary", "Record"]) {
      expect(screen.getByRole("link", { name })).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "Meetings" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Home" }).getAttribute("aria-current")).toBeNull();
  });
});
