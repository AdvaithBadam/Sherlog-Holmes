"use client";

import { useEffect, useState } from "react";
import { clock, ms, svcName } from "@/lib/format";
import type { Investigation, TelemetryRecord } from "@/lib/types";

type Tab = "logs" | "metrics" | "traces" | "unverified";

const VERIFY: Record<string, { text: string; color: string; title: string }> = {
  verified: { text: "Verified", color: "var(--ok)", title: "Record exists in stored telemetry and was part of the evidence bundle" },
  verified_outside_bundle: { text: 'Stored', color: 'var(--ash)', title: 'Historical report: follow-up retrieval provenance unavailable' },
  verified_retrieved: {
    text: "Verified, fetched later",
    color: "var(--ok)",
    title: "Record exists in stored telemetry; the engine retrieved it with a follow-up request",
  },
  missing: { text: "Unverified", color: "var(--bad)", title: "No telemetry record with this id exists. Treat the claim as unsupported." },
};

function summary(r: TelemetryRecord) {
  if (r.type === "log") {
    return (
      <>
        <span style={{ color: r.level === "ERROR" ? "var(--bad)" : r.level === "WARN" ? "var(--warn)" : "var(--ash)" }}>{r.level}</span>{" "}
        {r.message}
      </>
    );
  }
  if (r.type === "metric") {
    return (
      <>
        {r.name} = <span className="tabular font-semibold">{r.value}</span> {r.unit}
      </>
    );
  }
  const err = (r.attributes?.error_type as string) || (r.attributes?.http_status_code ? `HTTP ${r.attributes.http_status_code}` : "");
  return (
    <>
      {r.operation}
      {r.target_service ? ` to ${svcName(r.target_service)}` : ""},{" "}
      <span style={{ color: r.status === "ERROR" ? "var(--bad)" : "var(--ok)" }}>{r.status}</span> in {ms(r.duration_ms)}
      {err ? `, ${err}` : ""}
    </>
  );
}

function Item({ r, highlight }: { r: TelemetryRecord; highlight: boolean }) {
  const [open, setOpen] = useState(false);
  const v = VERIFY[r.verification ?? "verified"];
  useEffect(() => {
    if (highlight) setOpen(true);
  }, [highlight]);
  return (
    <li
      id={`ev-${r.id}`}
      className="border-b border-line last:border-0"
      style={{ background: highlight ? "rgba(214,178,94,0.08)" : undefined }}
    >
      <button className="flex w-full items-start gap-3 px-3 py-2 text-left hover:bg-slate-2" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="tabular w-[86px] shrink-0 text-[12px] text-ash">{clock(r.timestamp, true)}</span>
        <span className="w-[118px] shrink-0 truncate text-[12.5px] text-parchment">{svcName(r.service)}</span>
        <span className="min-w-0 flex-1 text-[12.5px] leading-snug text-parchment">{summary(r)}</span>
        <span className="shrink-0 text-[11.5px]" style={{ color: v.color }} title={v.title}>
          {v.text}
        </span>
      </button>
      {open && (
        <div className="px-3 pb-3">
          <div className="mb-1 font-mono text-[11px] text-ash-dim">id {r.id}</div>
          <pre className="max-h-64 overflow-auto rounded-md border border-line bg-coal p-3 font-mono text-[11.5px] leading-relaxed text-ash">
            {JSON.stringify(r, null, 2)}
          </pre>
        </div>
      )}
    </li>
  );
}

export default function EvidenceBoard({ investigation, focusId }: { investigation: Investigation; focusId: string | null }) {
  const ev = investigation.evidence ?? { logs: [], metrics: [], traces: [], unverified: [] };
  const [tab, setTab] = useState<Tab>(ev.logs.length ? "logs" : ev.metrics.length ? "metrics" : "traces");

  useEffect(() => {
    if (!focusId) return;
    const where: Tab | null = ev.logs.some((r) => r.id === focusId)
      ? "logs"
      : ev.metrics.some((r) => r.id === focusId)
        ? "metrics"
        : ev.traces.some((r) => r.id === focusId)
          ? "traces"
          : ev.unverified.some((r) => r.id === focusId)
            ? "unverified"
            : null;
    if (where) {
      setTab(where);
      setTimeout(() => document.getElementById(`ev-${focusId}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" }), 50);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusId]);

  const tabs: { id: Tab; label: string; n: number }[] = [
    { id: "logs", label: "Logs", n: ev.logs.length },
    { id: "metrics", label: "Metrics", n: ev.metrics.length },
    { id: "traces", label: "Distributed traces", n: ev.traces.length },
    { id: "unverified", label: "Unverified references", n: ev.unverified.length },
  ];
  const list = tab === "unverified" ? [] : ev[tab];

  return (
    <div>
      <div role="tablist" className="flex flex-wrap gap-1 border-b border-line">
        {tabs
          .filter((t) => t.id !== "unverified" || t.n > 0)
          .map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={tab === t.id}
              onClick={() => setTab(t.id)}
              className="-mb-px border-b-2 px-3 py-2 text-[13px]"
              style={{
                borderColor: tab === t.id ? (t.id === "unverified" ? "var(--bad)" : "var(--brass)") : "transparent",
                color: tab === t.id ? "var(--parchment)" : t.id === "unverified" ? "var(--bad)" : "var(--ash)",
              }}
            >
              {t.label} <span className="tabular text-ash-dim">{t.n}</span>
            </button>
          ))}
      </div>
      {tab === "unverified" ? (
        <ul className="py-2">
          {ev.unverified.map((u) => (
            <li key={u.id} id={`ev-${u.id}`} className="flex items-center justify-between px-3 py-1.5 text-[12.5px]">
              <span className="font-mono text-parchment">{u.id}</span>
              <span className="text-bad">{u.verification === "unsupplied" ? "Stored record was not supplied to the investigator" : "Cited telemetry record was not found"}</span>
            </li>
          ))}
        </ul>
      ) : list.length ? (
        <ul className="max-h-[380px] overflow-y-auto">
          {list.map((r) => (
            <Item key={r.id} r={r} highlight={r.id === focusId} />
          ))}
        </ul>
      ) : (
        <p className="px-3 py-4 text-[13px] text-ash">The investigation cited no {tab} records.</p>
      )}
    </div>
  );
}
