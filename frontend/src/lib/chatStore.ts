"use client";
import { useSyncExternalStore } from "react";
import { api, streamChat, uploadAttachment, type AttachedFile, type CaseTurn, type Citation, type TraceEvent } from "@/lib/api";
import { errorText } from "@/lib/toast";

/**
 * A conversation with The Watcher lives here, outside any page, so it survives moving between pages: an answer that
 * is still streaming keeps streaming and is there when you come back. There is one for the chat on Mission Control,
 * also kept in sessionStorage so a reload keeps the transcript, and one per saved investigation that was opened
 * (those are reloaded from the server, where the whole team writes in them).
 */

export interface Msg {
  role: "user" | "assistant"; content: string; citations?: Citation[]; trace?: TraceEvent[];
  pending?: boolean; error?: string; turnId?: number; files?: AttachedFile[]; user?: string; at?: string;
}
/** A file on its way into the next question. */
export interface Draft { key: number; name: string; state: "reading" | "ready" | "failed"; file?: AttachedFile; error?: string }
export interface ChatState { msgs: Msg[]; conv: string | null; busy: boolean; drafts: Draft[]; caseId: number | null }

const KEY = "mamba.chat.v1";
const WHO = "mamba.chat.user";
const EMPTY: ChatState = { msgs: [], conv: null, busy: false, drafts: [], caseId: null };
let nextKey = 1;

export class Chat {
  private state: ChatState = EMPTY;
  private loaded = false;
  private ctrl: AbortController | null = null;
  private saveTimer: ReturnType<typeof setTimeout> | null = null;
  private subs = new Set<() => void>();
  private uploads: Promise<unknown> = Promise.resolve();

  constructor(private storageKey: string | null, start: Partial<ChatState> = {}) {
    this.state = { ...EMPTY, ...start };
  }

  subscribe = (f: () => void) => { this.load(); this.subs.add(f); return () => { this.subs.delete(f); }; };
  get = () => { this.load(); return this.state; };

  private load() {
    if (this.loaded || typeof window === "undefined") return;
    this.loaded = true;
    if (!this.storageKey) return;
    try {
      const raw = sessionStorage.getItem(this.storageKey);
      if (!raw) return;
      const s = JSON.parse(raw) as ChatState;
      // an answer that was streaming when the page reloaded can't resume: say so instead of spinning
      const msgs = (s.msgs ?? []).map((m) => (m.pending
        ? { ...m, pending: false, error: m.error ?? "The page reloaded before this answer finished. Ask again to get it." }
        : m));
      this.state = { ...EMPTY, msgs, conv: s.conv ?? null, caseId: s.caseId ?? null, drafts: (s.drafts ?? []).filter((d) => d.state === "ready") };
    } catch { /* corrupt storage: start fresh */ }
  }

  private save() {
    if (this.saveTimer || !this.storageKey) return;
    this.saveTimer = setTimeout(() => {
      this.saveTimer = null;
      const { msgs, conv, drafts, caseId } = this.state;
      try { sessionStorage.setItem(this.storageKey!, JSON.stringify({ msgs: msgs.slice(-40), conv, drafts, caseId })); } catch { /* full or blocked */ }
    }, 400);
  }

  private set(fn: (s: ChatState) => Partial<ChatState>) {
    this.state = { ...this.state, ...fn(this.state) };
    this.save();
    this.subs.forEach((f) => f());
  }

  private patchLast(fn: (m: Msg) => Msg) {
    this.set((s) => ({ msgs: s.msgs.map((m, i) => (i === s.msgs.length - 1 ? fn(m) : m)) }));
  }

  async ask(q: string) {
    const drafts = this.get().drafts;
    if (!q.trim() || this.state.busy || drafts.some((d) => d.state === "reading")) return;
    const files = drafts.flatMap((d) => (d.file ? [d.file] : []));
    this.set((s) => ({ busy: true, drafts: [], msgs: [...s.msgs, { role: "user", content: q, files },
                                                     { role: "assistant", content: "", trace: [], pending: true }] }));
    this.ctrl = new AbortController();
    try {
      await streamChat(q, this.state.conv, files.map((f) => f.id), (ev) => {
        if (ev.type === "meta") this.set(() => ({ conv: ev.conversation_id }));
        else if (ev.type === "trace") this.patchLast((m) => ({ ...m, trace: [...(m.trace ?? []), ev] }));
        else if (ev.type === "citations") this.patchLast((m) => ({ ...m, citations: ev.citations }));
        else if (ev.type === "token") this.patchLast((m) => ({ ...m, content: m.content + ev.text }));
        else if (ev.type === "error") this.patchLast((m) => ({ ...m, error: ev.message }));
        else if (ev.type === "done") this.patchLast((m) => ({ ...m, pending: false }));
        else if (ev.type === "saved") this.patchLast((m) => ({ ...m, turnId: ev.turn_id }));
      }, this.ctrl.signal);
    } catch (e) {
      const msg = (e as Error).message;
      const friendly = /abort/i.test(msg) ? "Stopped."
        : /load failed|failed to fetch|networkerror/i.test(msg)
          ? "Lost the connection to The Watcher mid-answer. Check `docker compose logs backend`."
          : errorText(e);
      this.patchLast((m) => ({ ...m, pending: false, error: friendly }));
    } finally {
      this.patchLast((m) => (m.pending ? { ...m, pending: false } : m));
      this.ctrl = null;
      this.set(() => ({ busy: false }));
    }
  }

  /** Upload files for the next question. One after the other: the first one may open the conversation. */
  attach(files: File[]) {
    for (const f of files) {
      const key = nextKey++;
      this.set((s) => ({ drafts: [...s.drafts, { key, name: f.name, state: "reading" }] }));
      const patch = (p: Partial<Draft>) => this.set((s) => ({ drafts: s.drafts.map((d) => (d.key === key ? { ...d, ...p } : d)) }));
      this.uploads = this.uploads.then(async () => {
        if (!this.state.drafts.some((d) => d.key === key)) return; // taken off while it waited
        try {
          const file = await uploadAttachment(f, this.state.conv);
          if (!this.state.conv) this.set(() => ({ conv: file.conversation_id }));
          if (!this.state.drafts.some((d) => d.key === key)) { api.removeAttachment(file.id).catch(() => {}); return; }
          if (this.state.drafts.some((d) => d.file?.id === file.id)) { this.set((s) => ({ drafts: s.drafts.filter((d) => d.key !== key) })); return; }
          patch({ state: "ready", file });
        } catch (e) { patch({ state: "failed", error: errorText(e) }); }
      });
    }
  }

  detach(d: Draft) {
    this.set((s) => ({ drafts: s.drafts.filter((x) => x.key !== d.key) }));
    // a file that was sent with an earlier question stays with that question
    if (d.file && !d.file.turn_id) api.removeAttachment(d.file.id).catch(() => {});
  }

  /** What the server has for a saved investigation; ignored while this browser is streaming an answer into it. */
  sync(turns: CaseTurn[], files: AttachedFile[]) {
    if (this.state.busy) return;
    const old = new Map(this.state.msgs.flatMap((m) => (m.turnId ? [[m.turnId, m] as const] : [])));
    const msgs: Msg[] = turns.map((t) => ({
      role: t.role, content: t.content, citations: t.citations, turnId: t.id, user: t.username, at: t.created_at,
      files: files.filter((f) => f.turn_id === t.id), error: old.get(t.id)?.error }));
    // an answer that was stopped or lost was never saved: keep saying so under the question
    const last = this.state.msgs.at(-1);
    if (turns.at(-1)?.role === "user" && last?.role === "assistant" && last.error && !last.turnId) msgs.push(last);
    this.set(() => ({ msgs }));
  }

  note(user: string, assistant: string) {
    this.set((s) => ({ msgs: [...s.msgs, { role: "user", content: user }, { role: "assistant", content: assistant }] }));
  }
  setCase(caseId: number | null) { this.set(() => ({ caseId })); }
  stop() { this.ctrl?.abort(); }
  clear() { this.stop(); this.set(() => EMPTY); }
  reset() { if (!this.state.busy) this.set(() => EMPTY); }
}

/** The chat on Mission Control. */
export const mainChat = new Chat(KEY);

const cases = new Map<number, Chat>();
export function caseChat(id: number, conv: string): Chat {
  let c = cases.get(id);
  if (!c) { c = new Chat(null, { conv, caseId: id }); cases.set(id, c); }
  return c;
}

export function useChat(chat: Chat = mainChat): ChatState {
  return useSyncExternalStore(chat.subscribe, chat.get, () => EMPTY);
}

/** A different person signed in on this browser tab: the previous one's chat is not theirs. */
export function chatBelongsTo(username: string) {
  try {
    const before = sessionStorage.getItem(WHO);
    sessionStorage.setItem(WHO, username);
    if (before === null || before === username) return;
    sessionStorage.removeItem(KEY);
  } catch { /* storage blocked: nothing was kept */ }
  mainChat.clear(); cases.forEach((c) => c.clear()); cases.clear();
}
