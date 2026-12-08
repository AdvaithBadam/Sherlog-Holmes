"use client";

import { clock } from "@/lib/format";
import type { TimelineEvent } from "@/lib/types";

const DOT: Record<string, string> = {
  error: "var(--bad)",
  warn: "var(--warn)",
  info: "var(--brass)",
  ok: "var(--ok)",
};

export default function Timeline({ events, onEvidence }: { events: TimelineEvent[]; onEvidence?: (id: string) => void }) {
  if (!events.length) {
    return <p className="text-[13px] text-ash">No significant events in this incident window yet.</p>;
  }
  return (
    <ol className="relative ml-1.5 border-l border-line">
      {events.map((e, i) => (
        <li key={`${e.time}-${i}`} className="relative pb-3 pl-4 last:pb-0">
          <span
            className="absolute -left-[5px] top-[6px] h-[9px] w-[9px] rounded-full ring-2 ring-[var(--slate)]"
            style={{ background: DOT[e.severity] ?? "var(--ash)" }}
            aria-hidden="true"
          />
          <div className="flex gap-3 text-[12.5px] leading-snug">
            <span className="tabular shrink-0 text-ash">{clock(e.time, true)}</span>
            <div className="min-w-0">
              <span className={e.kind === "incident" || e.kind === "investigation" ? "font-semibold text-parchment" : "text-parchment"}>
                {e.title}
              </span>
              {e.detail && <span className="text-ash"> ({e.detail})</span>}
              {e.evidence_id && onEvidence && (
                <button
                  className="ml-2 font-mono text-[11px] text-ash-dim underline-offset-2 hover:text-brass hover:underline"
                  onClick={() => onEvidence(e.evidence_id!)}
                  title="Show this telemetry record"
                >
                  {e.evidence_id.slice(0, 8)}
                </button>
              )}
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
}
