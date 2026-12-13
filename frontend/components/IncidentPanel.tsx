"use client";

import { clock, svcName } from "@/lib/format";
import type { IncidentSummary } from "@/lib/types";

const SEVERITY_COLOR: Record<string, string> = {
  critical: "var(--bad)",
  high: "var(--bad)",
  medium: "var(--warn)",
  low: "var(--ash)",
};

const STATUS_TEXT: Record<string, string> = {
  detected: "Detected",
  investigating: "Investigating",
  investigation_completed: "Investigation completed",
  resolved: "Resolved",
};

export function progressLabel(i: IncidentSummary) {
  const stage = i.stage === "diagnosis" ? "2/2 · Diagnosing" : i.stage === "planning" ? "1/2 · Analyzing" : "Gathering evidence";
  return i.elapsed_s == null ? "Investigating…" : `${stage} · ${i.elapsed_s}s`;
}

export function investigateLabel(i: IncidentSummary) {
  if (i.investigating || i.investigation_status === "running") return "Investigating…";
  if (i.investigation_status === "completed") return "Re-run investigation";
  if (i.investigation_status === "failed") return "Retry investigation";
  return "Investigate";
}

export default function IncidentPanel({
  incidents,
  selected,
  onSelect,
  onInvestigate,
  startError,
}: {
  incidents?: IncidentSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
  onInvestigate: (id: string) => void;
  startError: { id: string; message: string } | null;
}) {
  return (
    <section aria-label="Incidents" className="panel flex min-h-0 max-h-[470px] min-w-0 flex-col overflow-hidden lg:h-full">
      <div className="flex items-baseline justify-between border-b border-line px-4 py-3">
        <h2 className="case-title text-[16px]">Incidents</h2>
        <span className="text-[12px] text-ash">{incidents ? `${incidents.length} recorded` : ""}</span>
      </div>
      <ol className="min-h-0 overflow-y-auto overscroll-contain [overflow-wrap:anywhere]">
        {incidents && !incidents.length && (
          <li className="px-4 py-6 text-[13px] leading-relaxed text-ash">
            No incidents. Sherlog Holmes opens one automatically when error rate, latency or pool utilization crosses its
            threshold. To see one, start traffic and inject a fault, or replay a recorded dataset from Demo controls.
          </li>
        )}
        {incidents?.map((i) => {
          const isSel = i.id === selected;
          const running = i.investigating || i.investigation_status === "running";
          const archived = !running && i.telemetry_available === false;
          return (
            <li key={i.id} className="border-b border-line last:border-0">
              <div
                role="button"
                tabIndex={0}
                aria-pressed={isSel}
                onClick={() => onSelect(i.id)}
                onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(i.id)}
                className="block w-full cursor-pointer px-4 py-3 text-left hover:bg-slate-2"
                style={{ background: isSel ? "var(--slate-2)" : undefined, boxShadow: isSel ? "inset 3px 0 0 var(--brass)" : undefined }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[14px] font-semibold text-parchment">{i.id}</span>
                  <span className="text-[12px] font-medium capitalize" style={{ color: SEVERITY_COLOR[i.severity] }}>
                    {i.severity}
                  </span>
                </div>
                <p className="mt-1 text-[12.5px] leading-snug text-parchment/90">{i.alert}</p>
                <div className="tabular mt-1.5 flex flex-wrap gap-x-3 text-[12px] text-ash">
                  <span>{clock(i.detected_at)}</span>
                  <span>{svcName(i.affected_service)}</span>
                  <span style={{ color: i.status === "resolved" ? "var(--ok)" : i.status === "detected" ? "var(--warn)" : "var(--parchment)" }}>
                    {STATUS_TEXT[i.status] ?? i.status}
                  </span>
                </div>
                {i.probable_root_cause?.service && (
                  <p className="mt-1 text-[12px]" style={{ color: "var(--brass)" }}>
                    Probable origin: {svcName(i.probable_root_cause.service)}
                  </p>
                )}
                {archived && <p className="mt-1 text-[12px] text-ash">Archived · Telemetry expired</p>}
                {!archived && i.investigation_status === "failed" && (
                  <p className="mt-1 text-[12px] text-warn">Last attempt failed · Select for details</p>
                )}
                {startError?.id === i.id && <p className="mt-1 text-[12px] text-bad">{startError.message}</p>}
                {!archived && <div className="mt-2.5">
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      if (i.investigation_status === "completed") {
                        onSelect(i.id);
                        document.getElementById("case-report")?.scrollIntoView({ behavior: "smooth" });
                      } else onInvestigate(i.id);
                    }}
                    disabled={running}
                    className="rounded-md px-3 py-1.5 text-[13px] font-semibold disabled:cursor-progress"
                    style={
                      i.investigation_status === "completed"
                        ? { border: "1px solid var(--line-strong)", color: "var(--parchment)" }
                        : { background: running ? "var(--brass-dim)" : "var(--brass)", color: "#1a1610" }
                    }
                  >
                    {running ? progressLabel(i) : i.investigation_status === "completed" ? "View report" : investigateLabel(i)}
                  </button>
                </div>}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
