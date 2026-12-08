"use client";

import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { SERIES_COLORS, clock, svcName } from "@/lib/format";
import type { Timeseries } from "@/lib/types";

const SERIES = ["gateway", "auth-service", "user-service", "order-service"];

type Row = Record<string, number | null>;

function rows(ts: Timeseries | undefined, key: "latency" | "error_rate"): Row[] {
  return (ts?.points ?? []).map((p) => {
    const r: Row = { ts: p.ts * 1000 };
    for (const s of SERIES) r[s] = p[key][s] ?? null;
    return r;
  });
}

function ChartTooltip({ active, payload, label, unit }: { active?: boolean; payload?: { name: string; value: number; color: string }[]; label?: number; unit: string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-line-strong bg-coal px-3 py-2 text-[12px] shadow-xl">
      <div className="tabular mb-1 text-ash">{clock(new Date(label ?? 0).toISOString())}</div>
      {payload
        .filter((p) => p.value !== null && p.value !== undefined)
        .map((p) => (
          <div key={p.name} className="tabular flex items-center justify-between gap-4">
            <span className="flex items-center gap-1.5 text-parchment">
              <span className="h-[3px] w-3 rounded" style={{ background: p.color }} />
              {p.name === "pool" ? "PostgreSQL Pool" : svcName(p.name)}
            </span>
            <span className="text-parchment">
              {Math.round(p.value * 10) / 10}
              {unit}
            </span>
          </div>
        ))}
    </div>
  );
}

function Legend({ items }: { items: { key: string; label: string; color: string }[] }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 text-[11.5px] text-ash">
      {items.map((i) => (
        <li key={i.key} className="flex items-center gap-1.5">
          <span className="h-[3px] w-3.5 rounded" style={{ background: i.color }} aria-hidden="true" />
          {i.label}
        </li>
      ))}
    </ul>
  );
}

function Frame({ title, note, legend, children }: { title: string; note: string; legend?: React.ReactNode; children: React.ReactNode }) {
  return (
    <figure className="panel flex min-w-0 flex-col px-4 pb-2 pt-3">
      <figcaption className="mb-2">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-[13.5px] font-semibold text-parchment">{title}</h3>
          <span className="text-[11.5px] text-ash-dim">{note}</span>
        </div>
        {legend && <div className="mt-1">{legend}</div>}
      </figcaption>
      <div className="h-[170px]">{children}</div>
    </figure>
  );
}

export default function MetricsCharts({ data, error }: { data?: Timeseries; error?: Error }) {
  const lat = rows(data, "latency");
  const err = rows(data, "error_rate");
  const pool = (data?.points ?? []).map((p) => ({ ts: p.ts * 1000, pool: p.pool_utilization }));
  const detected = (data?.incident_markers ?? []).filter((m) => m.kind === "detected");
  const th = data?.thresholds;
  const domain: [number, number] | undefined = lat.length ? [lat[0].ts as number, lat[lat.length - 1].ts as number] : undefined;

  const legend = <Legend items={SERIES.map((s) => ({ key: s, label: svcName(s), color: SERIES_COLORS[s] }))} />;

  const axes = (unit: string, max?: number) => (
    <>
      <CartesianGrid stroke="#262a30" vertical={false} />
      <XAxis
        dataKey="ts"
        type="number"
        scale="time"
        domain={domain ?? ["dataMin", "dataMax"]}
        tickFormatter={(v) => clock(new Date(v).toISOString())}
        stroke="#3b414a"
        tickLine={false}
        minTickGap={48}
      />
      <YAxis stroke="#3b414a" tickLine={false} axisLine={false} width={44} unit={unit} domain={max ? [0, max] : [0, "auto"]} />
      {detected.map((m) => (
        <ReferenceLine
          key={m.incident_id}
          x={m.ts * 1000}
          stroke="var(--bad)"
          strokeDasharray="3 3"
          label={{ value: `${m.incident_id} detected`, position: "insideTopLeft", fill: "#e25b50", fontSize: 11 }}
        />
      ))}
    </>
  );

  if (error) {
    return <div className="panel px-4 py-6 text-[13px] text-ash">Charts unavailable: {error.message}</div>;
  }

  return (
    <section aria-label="Metrics" className="grid grid-cols-1 gap-4 lg:grid-cols-3">
      <Frame title="Request latency" note="avg per 5s, ms" legend={legend}>
        <ResponsiveContainer>
          <LineChart data={lat} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
            {axes("")}
            {th && <ReferenceLine y={th.latency_ms} stroke="#6d7078" strokeDasharray="4 4" />}
            <Tooltip content={<ChartTooltip unit=" ms" />} cursor={{ stroke: "#6d7078" }} />
            {SERIES.map((s) => (
              <Line key={s} dataKey={s} name={s} stroke={SERIES_COLORS[s]} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </Frame>
      <Frame title="HTTP error rate" note="% of requests per 5s" legend={legend}>
        <ResponsiveContainer>
          <LineChart data={err} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
            {axes("%", 100)}
            {th && <ReferenceLine y={th.error_rate_percent} stroke="#6d7078" strokeDasharray="4 4" />}
            <Tooltip content={<ChartTooltip unit="%" />} cursor={{ stroke: "#6d7078" }} />
            {SERIES.map((s) => (
              <Line key={s} dataKey={s} name={s} stroke={SERIES_COLORS[s]} strokeWidth={2} dot={false} isAnimationActive={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </Frame>
      <Frame
        title="Connection pool utilization"
        note="PostgreSQL pool, %"
        legend={<Legend items={[{ key: "th", label: `Dashed line: ${th?.pool_utilization_percent ?? 90}% threshold`, color: "#6d7078" }]} />}
      >
        <ResponsiveContainer>
          <LineChart data={pool} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
            {axes("%", 100)}
            {th && <ReferenceLine y={th.pool_utilization_percent} stroke="#6d7078" strokeDasharray="4 4" />}
            <Tooltip content={<ChartTooltip unit="%" />} cursor={{ stroke: "#6d7078" }} />
            <Line dataKey="pool" name="pool" stroke="var(--parchment)" strokeWidth={2} dot={false} isAnimationActive={false} connectNulls />
          </LineChart>
        </ResponsiveContainer>
      </Frame>
    </section>
  );
}
