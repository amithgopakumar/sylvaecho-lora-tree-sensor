/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  // STATIC_EXPORT=1 writes plain files to out/ (small servers: no Node process).
  ...(process.env.STATIC_EXPORT ? { output: "export" } : {}),
};
export default nextConfig;
