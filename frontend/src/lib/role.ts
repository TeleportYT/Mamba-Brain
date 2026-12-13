"use client";
import { useSyncExternalStore } from "react";
import type { Role } from "@/lib/api";

/** The signed-in level, set by AppHeader (on every page) once /api/auth/me answers. */
let role: Role | null = null;
const subs = new Set<() => void>();

export function setRole(r: Role | null) {
  if (r === role) return;
  role = r;
  subs.forEach((f) => f());
}

export function useRole(): Role | null {
  return useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => role, () => null);
}

/** Engineers and admins can change things; viewers see and ask. Unknown (still loading) counts as yes:
 *  the API refuses anyway, and buttons don't flicker away for most people. */
export function useCanEdit(): boolean {
  return useRole() !== "viewer";
}

export const VIEWER_NOTE = "Viewer access: you can see and ask, not change.";
