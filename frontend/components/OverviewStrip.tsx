"use client";

import { HEALTH_COLOR, ms, pct } from "@/lib/format";
import type { Dashboard } from "@/lib/types";

function Figure({ label, value, tone, note }: { label: string; value: string; tone?: string; note?: string }) {
  return (
    <div className="min-w-[130px] flex-1 px-5 py-3">
      <div className="text-[12px] text-ash">{label}</div>
      <div className="tabular mt-0.5 text-[24px] font-medium leading-tight" style={{ color: tone ?? "var(--parchment)" }}>
        {value}
      </div>
      {note && <div className="text-[11.5px] text-ash-dim">{note}</div>}
    </div>
  );
}

export default function OverviewStrip({ data }: { data?: Dashboard }) {
  const o = data?.overview;
  const t = data?.thresholds;
  const unhealthy = (o?.degraded_services ?? 0) + (o?.failing_services ?? 0);
  const errTone = o && t && o.request_error_rate > (t.error_rate ?? 0.1) ? "var(--bad)" : undefined;
  const latTone = o && t && o.avg_latency_ms > (t.latency_ms ?? 1000) ? "var(--warn)" : undefined;
  const windowS = t?.window_seconds ?? 30;

  return (
    <section aria-label="System overview" className="panel flex flex-wrap divide-x divide-line">
      <div className="min-w-[230px] flex-[1.4] px-5 py-3">
        <div className="text-[12px] text-ash">Services</div>
        <div className="mt-1.5 flex items-center gap-1.5" aria-hidden="true">
          {(data?.services ?? []).map((s) => (
            <span
              key={s.service}
              title={`${s.display_name}: ${s.status_label}`}
              className="h-3 w-7 rounded-sm"
              style={{ background: HEALTH_COLOR[s.health] }}
            />
          ))}
        </div>
        <div className="tabular mt-1.5 text-[13px] text-parchment">
          {o ? (
            <>
              {o.healthy_services} healthy
              <span className="text-ash">, </span>
              <span style={{ color: o.degraded_services ? "var(--warn)" : undefined }}>{o.degraded_services} degraded</span>
              <span className="text-ash">, </span>
              <span style={{ color: o.failing_services ? "var(--bad)" : undefined }}>{o.failing_services} failing</span>
            </>
          ) : (
            "—"
          )}
        </div>
      </div>
      <Figure
        label="Active incidents"
        value={o ? String(o.active_incidents) : "—"}
        tone={o?.active_incidents ? "var(--bad)" : undefined}
        note={unhealthy ? `${unhealthy} service${unhealthy > 1 ? "s" : ""} outside thresholds` : "All within thresholds"}
      />
      <Figure label="Request error rate" value={o ? pct(o.request_error_rate) : "—"} tone={errTone} note={`At the gateway, last ${windowS}s`} />
      <Figure label="Average latency" value={o ? ms(o.avg_latency_ms) : "—"} tone={latTone} note={`At the gateway, last ${windowS}s`} />
      <Figure label="Requests" value={o ? o.requests_in_window.toLocaleString() : "—"} note={`Last ${windowS}s`} />
    </section>
  );
}
