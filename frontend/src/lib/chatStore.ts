"use client";
import { useSyncExternalStore } from "react";
import { streamChat, type Citation, type TraceEvent } from "@/lib/api";

/**
 * The conversation with The Watcher lives here, outside any page, so it survives moving between
 * Mission Control and the Brain page: an answer that is still streaming keeps streaming and is
 * there when you come back. It is also kept in sessionStorage, so a reload keeps the transcript.
 */

export interface Msg {
  role: "user" | "assistant"; content: string; citations?: Citation[]; trace?: TraceEvent[];
  pending?: boolean; error?: string; turnId?: number;
}
interface ChatState { msgs: Msg[]; conv: string | null; busy: boolean }

const KEY = "mamba.chat.v1";
const EMPTY: ChatState = { msgs: [], conv: null, busy: false };
let state: ChatState = EMPTY;
let loaded = false;
let ctrl: AbortController | null = null;
let saveTimer: ReturnType<typeof setTimeout> | null = null;
const subs = new Set<() => void>();

function load() {
  if (loaded || typeof window === "undefined") return;
  loaded = true;
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return;
    const s = JSON.parse(raw) as ChatState;
    // an answer that was streaming when the page reloaded can't resume: say so instead of spinning
    const msgs = (s.msgs ?? []).map((m) => (m.pending
      ? { ...m, pending: false, error: m.error ?? "The page reloaded before this answer finished. Ask again to get it." }
      : m));
    state = { msgs, conv: s.conv ?? null, busy: false };
  } catch { /* corrupt storage: start fresh */ }
}

function save() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    try { sessionStorage.setItem(KEY, JSON.stringify({ msgs: state.msgs.slice(-40), conv: state.conv })); } catch { /* full or blocked */ }
  }, 400);
}

function set(fn: (s: ChatState) => Partial<ChatState>) {
  state = { ...state, ...fn(state) };
  save();
  subs.forEach((f) => f());
}

const patchLast = (fn: (m: Msg) => Msg) =>
  set((s) => ({ msgs: s.msgs.map((m, i) => (i === s.msgs.length - 1 ? fn(m) : m)) }));

export function useChat(): ChatState {
  return useSyncExternalStore(
    (f) => { load(); subs.add(f); return () => { subs.delete(f); }; },
    () => { load(); return state; },
    () => EMPTY,
  );
}

export async function askWatcher(q: string, onEvent?: () => void) {
  if (!q.trim() || state.busy) return;
  set((s) => ({ busy: true, msgs: [...s.msgs, { role: "user", content: q }, { role: "assistant", content: "", trace: [], pending: true }] }));
  ctrl = new AbortController();
  try {
    await streamChat(q, state.conv, (ev) => {
      if (ev.type === "meta") set(() => ({ conv: ev.conversation_id }));
      else if (ev.type === "trace") patchLast((m) => ({ ...m, trace: [...(m.trace ?? []), ev] }));
      else if (ev.type === "citations") patchLast((m) => ({ ...m, citations: ev.citations }));
      else if (ev.type === "token") patchLast((m) => ({ ...m, content: m.content + ev.text }));
      else if (ev.type === "error") patchLast((m) => ({ ...m, error: ev.message }));
      else if (ev.type === "done") patchLast((m) => ({ ...m, pending: false }));
      else if (ev.type === "saved") patchLast((m) => ({ ...m, turnId: ev.turn_id }));
      onEvent?.();
    }, ctrl.signal);
  } catch (e) {
    const msg = (e as Error).message;
    const friendly = /abort/i.test(msg) ? "Stopped."
      : /load failed|failed to fetch|networkerror/i.test(msg)
        ? "Lost the connection to The Watcher mid-answer. Check `docker compose logs backend`."
        : msg;
    patchLast((m) => ({ ...m, pending: false, error: friendly }));
  } finally {
    patchLast((m) => (m.pending ? { ...m, pending: false } : m));
    ctrl = null;
    set(() => ({ busy: false }));
  }
}

export function addNote(user: string, assistant: string) {
  set((s) => ({ msgs: [...s.msgs, { role: "user", content: user }, { role: "assistant", content: assistant }] }));
}

export function stopWatcher() { ctrl?.abort(); }

export function newConversation() {
  if (state.busy) return;
  set(() => ({ msgs: [], conv: null }));
}
