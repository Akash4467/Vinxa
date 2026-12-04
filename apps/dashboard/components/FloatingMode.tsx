"use client";

import { useEffect } from "react";

import { desktopBridge } from "@/lib/desktop";

/** In the desktop app's floating window, marks the page so CSS shows only the live transcript. */
export function FloatingMode() {
  useEffect(
    () =>
      desktopBridge()?.onFloating((floating) => {
        if (floating) document.documentElement.dataset.floating = "true";
        else delete document.documentElement.dataset.floating;
      }),
    [],
  );
  return null;
}
