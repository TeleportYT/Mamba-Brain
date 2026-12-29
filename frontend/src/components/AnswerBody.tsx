"use client";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { nodeText, textDir } from "@/lib/bidi";
import type { Citation } from "@/lib/api";
import { cn } from "@/lib/utils";

const VERDICT = /^\s*\*\*Verdict:\*\*\s*(Confirmed|Partly|Contradicted|Unverifiable)\b[\s.:,—-]*/i;
const VERDICT_STYLE: Record<string, string> = {
  confirmed: "border-ok/50 bg-ok/10 text-ok",
  partly: "border-major/50 bg-major/10 text-major",
  contradicted: "border-crit/50 bg-crit/10 text-crit",
  unverifiable: "border-edge bg-panel text-muted",
};
const KIND_STYLE: Record<Citation["kind"], string> = {
  doc: "border-info/40 text-info hover:bg-info/10",
  live: "border-accent/40 text-accent hover:bg-accent/10",
  challenge: "border-major/40 text-major hover:bg-major/10",
  file: "border-ok/40 text-ok hover:bg-ok/10",
};

/** [S1] / [L2] / [C3] / [A4] -> markdown links the renderer turns into buttons (skips refs that are already links).
 *  A file is also cited with its line or lines: [A4:1204], [A4:1204-1210]. */
export function linkCitations(md: string): string {
  return md.replace(/\[([SLCA]\d+(?::\d+(?:-\d+)?)?)\](?!\()/g, "[$1](#cite-$1)");
}

export function CiteChip({ c, onOpen, long = false }: { c: Citation; onOpen: (c: Citation) => void; long?: boolean }) {
  return (
    <button type="button" onClick={() => onOpen(c)} title={c.title}
            className={cn("rounded border px-1 py-px align-baseline font-mono text-[10px] leading-none transition-colors",
              KIND_STYLE[c.kind])}>
      {long ? <>[{c.ref}] <bdi>{c.title}</bdi></> : c.ref + (c.source?.cited ? `:${c.source.cited}` : "")}
    </button>
  );
}

/** An answer: the verdict as a badge first, then the text with every citation clickable. */
export function AnswerBody({ content, citations, onOpen }: {
  content: string; citations: Citation[]; onOpen: (c: Citation) => void;
}) {
  const m = content.match(VERDICT);
  const verdict = m?.[1];
  const rest = (m ? content.slice(m[0].length) : content).trimStart();
  const byRef = new Map(citations.map((c) => [c.ref, c]));
  const badge = verdict && (
    <span className={cn("me-1.5 inline-block rounded border px-1.5 py-px text-[10.5px] font-semibold uppercase tracking-wider",
      VERDICT_STYLE[verdict.toLowerCase()])}>
      {verdict}
    </span>
  );
  return (
    <div className="prose-mamba">
      {verdict && !rest.trim() && <p>{badge}</p>}
      <BidiMarkdown
        components={{
          // the verdict badge starts the first paragraph, on its reading side (right in Hebrew)
          p: ({ children, node }) => (
            <p dir={textDir(nodeText(node))}>
              {verdict && node?.position?.start.offset === 0 && badge}{children}
            </p>
          ),
          a: ({ href, children }) => {
            const ref = href?.startsWith("#cite-") ? href.slice(6) : null;
            const [base, at] = (ref ?? "").split(":");
            const c = byRef.get(base);
            if (c) return <CiteChip c={at && c.kind === "file" ? { ...c, source: { ...c.source, line: Number(at.split("-")[0]), cited: at } } : c} onOpen={onOpen} />;
            if (ref) return <span className="font-mono text-[10px] text-muted">[{ref}]</span>;
            return <a href={href} target="_blank" rel="noreferrer" className="underline">{children}</a>;
          },
        }}
      >
        {linkCitations(rest)}
      </BidiMarkdown>
    </div>
  );
}
