import { absTime, timeAgo } from "@/lib/utils";

/** A relative time ("43m ago") that shows the exact local time and time zone on hover (U5). */
export function Ago({ iso, prefix = "" }: { iso?: string | null; prefix?: string }) {
  if (!iso) return <>{prefix}{timeAgo(iso)}</>;
  return <time dateTime={iso} title={absTime(iso)} className="cursor-help underline decoration-dotted decoration-muted/40 underline-offset-2">{prefix}{timeAgo(iso)}</time>;
}
