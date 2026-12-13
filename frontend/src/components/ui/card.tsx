import * as React from "react";
import { cn } from "@/lib/utils";

export function Card({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("rounded-2xl border border-edge bg-panel/85 shadow-[0_1px_0_0_rgba(255,255,255,.035)_inset,0_20px_50px_-30px_rgba(0,0,0,.8)]", className)} {...p} />;
}
export function CardHeader({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("flex min-h-14 shrink-0 items-center justify-between gap-2 border-b border-edge px-4 py-2.5", className)} {...p} />;
}
export function CardTitle({ className, ...p }: React.HTMLAttributes<HTMLHeadingElement>) {
  return <h2 className={cn("title flex items-center gap-2 truncate", className)} {...p} />;
}
export function CardContent({ className, ...p }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("p-3.5", className)} {...p} />;
}
