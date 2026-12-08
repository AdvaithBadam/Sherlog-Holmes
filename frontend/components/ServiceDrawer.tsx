"use client";

import { useEffect } from "react";
import useSWR from "swr";
import { fetcher } from "@/lib/api";
import { HEALTH_COLOR, clock, ms, pct, svcName } from "@/lib/format";
import type { ServiceDetail, TelemetryRecord } from "@/lib/types";

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-[11.5px] text-ash">{label}</div>
      <div className="tabular text-[16px] text-parchment">{value}</div>
    </div>
  );
}

function levelColor(level?: string) {
  return level === "ERROR" || level === "FATAL" ? "var(--bad)" : level === "WARN" ? "var(--warn)" : "var(--ash)";
}

function SpanRow({ s }: { s: TelemetryRecord }) {
  return (
    <li className="flex items-start justify-between gap-3 border-b border-line py-1.5 text-[12.5px] last:border-0">
      <div className="min-w-0">
        <div className="truncate text-parchment">
          {svcName(s.service)}: {s.operation}
          {s.target_service ? <span className="text-ash"> to {svcName(s.target_service)}</span> : null}
        </div>
        <div className="truncate text-[11px] text-ash-dim">
          <span className="tabular">{clock(s.timestamp)}</span> <span className="font-mono">trace {s.trace_id}</span>
        </div>
      </div>
      <div className="tabular shrink-0 text-right">
        <div style={{ color: s.status === "ERROR" ? "var(--bad)" : "var(--ok)" }}>{s.status}</div>
        <div className="text-ash">{ms(s.duration_ms)}</div>
      </div>
    </li>
  );
}

export default function ServiceDrawer({ service, onClose }: { service: string; onClose: () => void }) {
  const { data, error } = useSWR<ServiceDetail>(`/services/${service}`, fetcher, { refreshInterval: 3000 });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const st = data?.stats;
  const spans = data ? (data.failed_spans.length ? data.failed_spans : data.recent_spans) : [];

  return (
    <aside
      role="dialog"
      aria-label={`${svcName(service)} details`}
      className="fixed inset-y-0 right-0 z-40 flex w-full max-w-[440px] flex-col border-l border-line bg-slate shadow-2xl shadow-black/60"
    >
      <div className="flex items-start justify-between border-b border-line px-5 py-4">
        <div>
          <h2 className="case-title text-[19px]">{svcName(service)}</h2>
          {st && (
            <p className="mt-0.5 text-[13px]" style={{ color: HEALTH_COLOR[st.health] }}>
              {st.status_label}
            </p>
          )}
        </div>
        <button onClick={onClose} className="rounded-md px-2 py-1 text-ash hover:bg-slate-2 hover:text-parchment" aria-label="Close">
          ✕
        </button>
      </div>
      <div className="flex-1 space-y-5 overflow-y-auto px-5 py-4">
        {error && <p className="text-bad">{(error as Error).message}</p>}
        {st && (
          <div className="grid grid-cols-3 gap-3">
            <Stat label="Error rate" value={st.request_count ? pct(st.error_rate) : "—"} />
            <Stat label="Avg latency" value={st.request_count ? ms(st.avg_latency_ms) : "—"} />
            <Stat label="p95 latency" value={st.request_count ? ms(st.p95_latency_ms) : "—"} />
            <Stat label="Requests (30s)" value={String(st.request_count)} />
            <Stat label="Error logs (30s)" value={String(st.error_logs)} />
            {st.utilization !== null ? <Stat label="Pool utilization" value={`${Math.round(st.utilization)}%`} /> : <span />}
          </div>
        )}
        {data && (
          <p className="text-[12.5px] text-ash">
            Called by {data.upstream.length ? data.upstream.map(svcName).join(", ") : "nothing"}. Depends on{" "}
            {data.downstream.length ? data.downstream.map(svcName).join(", ") : "nothing"}.
          </p>
        )}

        <section>
          <h3 className="mb-1.5 text-[13px] font-semibold">Recent logs</h3>
          {data && !data.recent_logs.length && <p className="text-[12.5px] text-ash">No logs from this service yet.</p>}
          <ul className="space-y-1">
            {data?.recent_logs.slice(0, 12).map((l) => (
              <li key={l.id} className="text-[12.5px] leading-snug">
                <span className="tabular text-ash-dim">{clock(l.timestamp)} </span>
                <span style={{ color: levelColor(l.level) }}>{l.level} </span>
                <span className="text-parchment">{l.message}</span>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h3 className="mb-1.5 text-[13px] font-semibold">{data?.failed_spans.length ? "Recent failed requests" : "Recent requests"}</h3>
          {data && !spans.length && <p className="text-[12.5px] text-ash">No traces involving this service yet.</p>}
          <ul>{spans.slice(0, 8).map((s) => <SpanRow key={s.id} s={s} />)}</ul>
        </section>

        <section>
          <h3 className="mb-1.5 text-[13px] font-semibold">Incidents</h3>
          {data && !data.incidents.length && <p className="text-[12.5px] text-ash">Not involved in any incident.</p>}
          <ul className="space-y-1">
            {data?.incidents.map((i) => (
              <li key={i.id} className="text-[12.5px]">
                <span className="text-parchment">{i.id}</span> <span className="text-ash">{i.status.replace(/_/g, " ")}</span>
                {i.probable_root_cause?.service === service && <span style={{ color: "var(--brass)" }}> probable origin</span>}
              </li>
            ))}
          </ul>
        </section>
      </div>
    </aside>
  );
}
