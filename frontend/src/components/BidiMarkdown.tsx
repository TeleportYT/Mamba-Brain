"use client";
import { createElement } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import { nodeText, textDir } from "@/lib/bidi";

/* Every block (paragraph, list item, heading, quote, cell) gets its own direction from its own text, so a
   Hebrew answer with English terms reads right-to-left line by line, and an English line in it stays
   left-to-right. Code is always LTR and isolated from the Hebrew around it. */
type Block = "p" | "li" | "ul" | "ol" | "h1" | "h2" | "h3" | "h4" | "blockquote" | "td" | "th";
const BLOCKS: Block[] = ["p", "li", "ul", "ol", "h1", "h2", "h3", "h4", "blockquote", "td", "th"];

function blockComponents(): Components {
  const out: Components = {};
  for (const Tag of BLOCKS) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (out as Record<string, any>)[Tag] = ({ node, children, ...rest }: any) =>
      createElement(Tag, { ...rest, dir: textDir(nodeText(node)) }, children);
  }
  return out;
}

export const BIDI_COMPONENTS: Components = {
  ...blockComponents(),
  code: ({ children, className }) => <code dir="ltr" className={className}>{children}</code>,
  pre: ({ children }) => <pre dir="ltr">{children}</pre>,
};

export function BidiMarkdown({ children, components }: { children: string; components?: Components }) {
  return <ReactMarkdown components={{ ...BIDI_COMPONENTS, ...components }}>{children}</ReactMarkdown>;
}
