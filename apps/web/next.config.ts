import type { NextConfig } from "next";

const upstream = process.env.TRADEBOT_API_URL || "http://127.0.0.1:8000";
const config: NextConfig = {
  poweredByHeader: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${upstream}/api/:path*` }];
  },
};

export default config;
