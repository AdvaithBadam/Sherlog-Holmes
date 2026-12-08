"use client";

import type { Dashboard } from "@/lib/types";
import DemoControls from "./DemoControls";

function Mark() {
  // A magnifier whose lens is a tiny dependency graph: the product in one glyph.
  return (
    <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
      <circle cx="13" cy="13" r="9.5" fill="none" stroke="var(--brass)" strokeWidth="2" />
      <line x1="20" y1="20" x2="28" y2="28" stroke="var(--brass)" strokeWidth="3" strokeLinecap="round" />
      <circle cx="13" cy="8.5" r="1.8" fill="var(--parchment)" />
      <circle cx="9" cy="15.5" r="1.8" fill="var(--parchment)" />
      <circle cx="17" cy="15.5" r="1.8" fill="var(--bad)" />
      <path d="M13 8.5 L9 15.5 M13 8.5 L17 15.5" stroke="var(--ash)" strokeWidth="1" />
    </svg>
  );
}

function Chip({ tone, children, title }: { tone: "ok" | "warn" | "bad" | "muted" | "brass"; children: React.ReactNode; title?: string }) {
  const color = {
    ok: "var(--ok)",
    warn: "var(--warn)",
    bad: "var(--bad)",
    muted: "var(--ash-dim)",
    brass: "var(--brass)",
  }[tone];
  return (
    <span
      title={title}
      className="inline-flex items-center gap-2 rounded-full border border-line bg-slate px-3 py-1 text-[12.5px] text-parchment"
    >
      <span className="h-2 w-2 rounded-full" style={{ background: color }} aria-hidden="true" />
      {children}
    </span>
  );
}

export default function Header({ data }: { data?: Dashboard }) {
  const source = data?.modes.data_source;
  const mon = data?.monitoring;
  const aiMode = data?.modes.investigation_mode;

  const sourceChip = !source ? null : source.mode === "replay" ? (
    <Chip tone="brass" title="Recorded telemetry is being replayed through the ingestion pipeline">
      Replay{source.replay?.dataset ? `: ${source.replay.dataset.replace(/\.jsonl$/, "")}` : ""}
    </Chip>
  ) : source.mode === "simulator" ? (
    <Chip tone="brass" title="Synthetic telemetry from tools/simulate.py">Simulated telemetry</Chip>
  ) : source.mode === "idle" ? (
    <Chip tone="muted">No telemetry arriving</Chip>
  ) : (
    <Chip tone="ok" title="Telemetry posted by the demo environment">Live telemetry</Chip>
  );

  const aiChip =
    aiMode === "mock" ? (
      <Chip tone="warn" title="INVESTIGATION_MODE=mock: a transparent heuristic, not AI reasoning">
        Mock investigator, no AI
      </Chip>
    ) : aiMode === "live" ? (
      <Chip tone="ok" title="INVESTIGATION_MODE=live: backend/investigator.py">Gemini investigator</Chip>
    ) : aiMode ? (
      <Chip tone="ok" title="INVESTIGATION_MODE=http">External investigator</Chip>
    ) : null;

  const monChip = !mon ? null : mon.status === "receiving" ? (
    <Chip tone="ok">Monitoring, last record {mon.last_ingest_age_s?.toFixed(0)}s ago</Chip>
  ) : mon.status === "stale" ? (
    <Chip tone="warn">Telemetry stale for {Math.round(mon.last_ingest_age_s ?? 0)}s</Chip>
  ) : (
    <Chip tone="muted">Waiting for telemetry</Chip>
  );

  return (
    <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line px-6 py-4">
      <div className="flex items-center gap-3">
        <Mark />
        <div>
          <h1 className="case-title text-[22px] leading-none text-parchment">Sherlog Holmes</h1>
          <p className="mt-1 text-[13px] text-ash">From symptoms to source</p>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {sourceChip}
        {aiChip}
        {monChip}
        <DemoControls demoConfigured={!!data?.modes.demo_control_configured} replay={source?.replay} />
      </div>
    </header>
  );
}
