/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  reactStrictMode: true,
  experimental: {
    // Match the Nginx upload limit; backend file/project limits apply separately.
    middlewareClientMaxBodySize: "200mb",
  },
  async rewrites() {
    return [
      {
        source: "/api/v2/:path*",
        destination: `${
          process.env.API_PROXY_URL ?? "http://127.0.0.1:8000"
        }/api/v2/:path*`,
      },
    ];
  },
};

export default nextConfig;
