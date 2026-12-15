import { TriangleAlert } from "lucide-react";

/** Where a panel's data stands: never loaded yet, fresh, or the last read failed. */
export type Feed = { state: "loading" | "ok" | "error"; okAt: number | null };
export const FEED_LOADING: Feed = { state: "loading", okAt: null };

const clock = (t: number) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/**
 * Says when a panel is not showing current data. An empty list is only "all clear" once a read succeeded:
 * before that the panel must not say "no alerts", and after a failed read it says how old its rows are.
 */
export function FeedNotice({ feed, what, hasRows }: { feed: Feed; what: string; hasRows: boolean }) {
  if (feed.state === "ok") return null;
  if (feed.state === "loading") return <p className="py-16 text-center text-xs text-muted">Loading {what}…</p>;
  return (
    <div role="status" className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-text">
      <TriangleAlert size={14} className="mt-0.5 shrink-0 text-warn" />
      <span>
        {hasRows && feed.okAt
          ? <>Not updated since {clock(feed.okAt)}: the server did not answer. These are the last {what} it sent.</>
          : <>Could not load {what} from the server. This is not an all clear. Trying again every 30 seconds.</>}
      </span>
    </div>
  );
}
