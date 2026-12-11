import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "The Watcher · Mamba NOC", description: "The Watcher: Mamba's read-only NOC AI teammate" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="antialiased">{children}</body>
    </html>
  );
}
