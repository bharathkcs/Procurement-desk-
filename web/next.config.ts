import type { NextConfig } from "next";

// Static export: FastAPI serves web/out at "/", so the API and the UI share one origin (identity cookie, SSE).
// `npm run dev` proxies /api to the backend on :8000.
const isDev = process.env.NODE_ENV === "development";
const config: NextConfig = {
  output: isDev ? undefined : "export",
  trailingSlash: true,
  images: { unoptimized: true },
  ...(isDev ? { async rewrites() { return [{ source: "/api/:path*", destination: "http://127.0.0.1:8000/api/:path*" }]; } } : {}),
};
export default config;
