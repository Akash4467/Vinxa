import type { NextConfig } from "next";

// Built to static files that the API serves at `/`: same origin as the API and its WebSockets, so
// no third process and no cross-origin requests.
const config: NextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
};

export default config;
