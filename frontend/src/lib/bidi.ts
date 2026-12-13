/**
 * Text direction for mixed Hebrew + English text.
 *
 * The browser's dir="auto" looks only at the FIRST strong letter, so a Hebrew sentence that starts with
 * "BGP" or "**Verdict:**" is laid out left-to-right and its Hebrew words and punctuation end up scrambled.
 * Here a block is right-to-left when it has a fair share of Hebrew (or Arabic) words, wherever they are.
 * Inline code is left out of the count: commands, IPs and interface names are always LTR and are isolated.
 */
export type Dir = "rtl" | "ltr";

// a word starts with a letter and runs on through letters, digits and _ ("L3Out", "F0467" are one word each)
const WORD = /[\p{L}\p{M}][\p{L}\p{M}\p{N}_]*/gu;
const RTL = /^[֐-ࣿיִ-﷿ﹰ-﻿]/;
const CODE = /`[^`\n]*`/g;

/** "rtl" / "ltr", or undefined when the text has no letters (inherit from the parent). */
export function textDir(text: string | null | undefined): Dir | undefined {
  if (!text) return undefined;
  let rtl = 0, ltr = 0;
  for (const w of text.replace(CODE, " ").match(WORD) ?? []) {
    if (RTL.test(w)) rtl++; else ltr++;
  }
  if (rtl + ltr === 0) return undefined;
  return rtl > 0 && rtl * 2 >= ltr ? "rtl" : "ltr";
}

type HastNode = { type: string; tagName?: string; value?: string; children?: HastNode[]; properties?: { href?: unknown } };

/** Plain text of a rendered markdown node, without code (which never decides direction). */
export function nodeText(node: HastNode | undefined): string {
  if (!node) return "";
  if (node.type === "text") return node.value ?? "";
  if (node.tagName === "code" || node.tagName === "pre") return " ";
  // citation chips ([L1], [S2]) are not words of the sentence
  if (node.tagName === "a" && String(node.properties?.href ?? "").startsWith("#cite-")) return " ";
  return (node.children ?? []).map(nodeText).join("");
}
