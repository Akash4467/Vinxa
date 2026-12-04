"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

const icon = (path: ReactNode) => (
  <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {path}
  </svg>
);

const LINKS = [
  { href: "/", label: "Home", match: ["/"], icon: icon(<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6h-6v6H5a1 1 0 0 1-1-1z" />) },
  {
    href: "/meetings/",
    label: "Meetings",
    match: ["/meetings", "/meeting"],
    icon: icon(<path d="M4 6h16M4 12h16M4 18h10" />),
  },
  {
    href: "/glossary/",
    label: "Glossary",
    match: ["/glossary"],
    icon: icon(<path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11" />),
  },
  {
    href: "/record/",
    label: "Record",
    match: ["/record"],
    icon: icon(
      <>
        <rect x="9" y="3" width="6" height="11" rx="3" />
        <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
      </>,
    ),
  },
];

/** "/meetings/" and "/meetings" are the same page in the static export. */
export function isCurrent(pathname: string, match: string[]): boolean {
  const path = pathname.replace(/\/+$/, "") || "/";
  return match.includes(path);
}

export function Sidebar() {
  const pathname = usePathname() ?? "/";
  return (
    <nav className="sidebar" aria-label="Main">
      <Link href="/" className="brand" aria-label="Vinxa home">
        <span className="brand-mark" aria-hidden="true" />
      </Link>
      {LINKS.map((link) => (
        <Link
          key={link.href}
          href={link.href}
          className={link.href === "/record/" ? "side-link record" : "side-link"}
          aria-current={isCurrent(pathname, link.match) ? "page" : undefined}
          title={link.label}
        >
          {link.icon}
          <span className="side-label">{link.label}</span>
        </Link>
      ))}
    </nav>
  );
}
