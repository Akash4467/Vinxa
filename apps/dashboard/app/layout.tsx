import type { Metadata } from "next";
import type { ReactNode } from "react";

import { FloatingMode } from "@/components/FloatingMode";
import { Sidebar } from "@/components/Sidebar";
import "./globals.css";

export const metadata: Metadata = {
  title: "Vinxa",
  description: "Local meeting recorder: live transcripts, speakers and meeting notes.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <FloatingMode />
        <Sidebar />
        <div className="shell">
          <header className="topbar">
            <span className="wordmark">Vinxa</span>
            <span className="local-pill">
              <span className="dot ok" aria-hidden="true" />
              Runs on this computer
            </span>
          </header>
          <main>{children}</main>
          <footer className="privacy">
            Recordings, transcripts and notes stay on this computer; no cloud service is used. Tell everyone
            present before you record, and delete a meeting to erase its audio.
          </footer>
        </div>
      </body>
    </html>
  );
}
