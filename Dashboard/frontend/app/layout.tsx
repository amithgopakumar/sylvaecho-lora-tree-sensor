import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import "./globals.css";

/* Manrope from app/fonts (OFL, see NOTICE.txt): no font download at build time. */
const manrope = localFont({
  src: "./fonts/manrope-latin.woff2",
  weight: "400 700",
  variable: "--font-manrope",
  display: "swap",
});

export const metadata: Metadata = {
  title: "SylvaEcho · Canopy",
  description: "Live dashboard for SylvaEcho LoRa tree sensors",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#2d3a2a",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={manrope.variable}>
      <body>{children}</body>
    </html>
  );
}
