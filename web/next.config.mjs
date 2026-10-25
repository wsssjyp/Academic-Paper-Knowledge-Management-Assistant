/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  reactStrictMode: true,
  experimental: {
    // Allow 100 MiB project imports plus multipart overhead through rewrites.
    middlewareClientMaxBodySize: "128mb",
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
