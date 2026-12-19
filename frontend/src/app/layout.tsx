import type { Metadata } from "next";
import "./globals.css";
import { Toaster } from "@/components/ui/toaster";

export const metadata: Metadata = { title: "The Watcher · Mamba", description: "The Watcher: a read-only, senior L3 AI teammate for the Mamba team" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="antialiased">{children}<Toaster /></body>
    </html>
  );
}
