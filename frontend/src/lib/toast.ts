"use client";
import { useSyncExternalStore } from "react";

/** One way to say "that did not work" everywhere (M7): a failed action must never look like success. */
export type Toast = { id: number; kind: "error" | "ok"; text: string };

let items: Toast[] = [];
let next = 1;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());

export function errorText(e: unknown): string {
  const m = e instanceof Error ? e.message : String(e ?? "");
  try {
    const d = JSON.parse(m).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg);
  } catch { /* not JSON */ }
  if (/failed to fetch|load failed|networkerror/i.test(m)) return "the server did not answer";
  return m.length > 200 ? m.slice(0, 200) + "…" : m || "unknown error";
}

export function toast(text: string, kind: Toast["kind"] = "ok", ms = 4000) {
  const t = { id: next++, kind, text };
  items = [...items.slice(-3), t];
  emit();
  setTimeout(() => dismissToast(t.id), kind === "error" ? Math.max(ms, 8000) : ms);
}

/** "<what> failed: <why>" as an error toast. Use as `.catch(toastError("Could not retire"))`. */
export function toastError(what: string) {
  return (e: unknown) => { toast(`${what}: ${errorText(e)}`, "error"); };
}

export function dismissToast(id: number) {
  items = items.filter((t) => t.id !== id);
  emit();
}

export function useToasts(): Toast[] {
  return useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => items, () => items);
}
