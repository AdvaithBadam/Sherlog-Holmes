"use client";

import { useCallback, useEffect, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import Header from "@/components/Header";
import IncidentPanel from "@/components/IncidentPanel";
import InvestigationReport from "@/components/InvestigationReport";
import MetricsCharts from "@/components/MetricsCharts";
import OverviewStrip from "@/components/OverviewStrip";
import ServiceDrawer from "@/components/ServiceDrawer";
import ServiceGraph from "@/components/ServiceGraph";
import { ApiError, fetcher, post } from "@/lib/api";
import { svcName } from "@/lib/format";
import type { Dashboard, Timeseries } from "@/lib/types";

export default function Home() {
  const [selectedIncident, setSelectedIncident] = useState<string | null>(null);
  const [pinned, setPinned] = useState(false); // true once the user picks an incident themselves
  const [selectedService, setSelectedService] = useState<string | null>(null);
  const [startError, setStartError] = useState<{ id: string; message: string } | null>(null);
  const { mutate } = useSWRConfig();

  const dashKey = `/dashboard${selectedIncident ? `?incident_id=${selectedIncident}` : ""}`;
  const { data, error } = useSWR<Dashboard>(dashKey, fetcher, { refreshInterval: 2000, keepPreviousData: true });
  const { data: ts, error: tsError } = useSWR<Timeseries>("/metrics/timeseries?window=300&bucket=5", fetcher, {
    refreshInterval: 3000,
    keepPreviousData: true,
  });

  // Follow the newest incident until the user pins one.
  useEffect(() => {
    const newest = data?.incidents[0]?.id ?? null;
    if (!pinned && newest && newest !== selectedIncident) setSelectedIncident(newest);
    if (selectedIncident && data && !data.incidents.some((i) => i.id === selectedIncident)) {
      setSelectedIncident(newest);
      setPinned(false);
    }
  }, [data, pinned, selectedIncident]);

  // Keep the case panel in step with the incident list: when the selected incident's
  // investigation changes (re-run from another tab or the API, or finished while this
  // page was hidden), refetch its detail right away instead of waiting for its own poll.
  const sel = data?.incidents.find((i) => i.id === selectedIncident);
  const runKey = sel ? `${sel.investigation_id ?? ""}:${sel.investigation_status ?? ""}` : "";
  useEffect(() => {
    if (selectedIncident && runKey) mutate(`/incidents/${selectedIncident}`);
  }, [mutate, selectedIncident, runKey]);

  const investigate = useCallback(
    async (id: string) => {
      setStartError(null);
      setSelectedIncident(id);
      setPinned(true);
      try {
        await post(`/incidents/${id}/investigate`);
      } catch (e) {
        const err = e as ApiError;
        setStartError({ id, message: err.status === 409 ? "An investigation is already running for this incident." : err.message });
      }
      mutate(`/incidents/${id}`);
      mutate(dashKey);
    },
    [mutate, dashKey],
  );

  return (
    <div className="min-h-screen">
      <Header data={data} />
      <main className="mx-auto max-w-[1600px] space-y-4 px-6 py-5">
        {error && (
          <div role="alert" className="panel px-4 py-3 text-[13.5px]" style={{ borderColor: "var(--bad)" }}>
            <span className="text-bad">Backend unavailable.</span> <span className="text-ash">{(error as Error).message}</span>
          </div>
        )}
        <OverviewStrip data={data} />

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
          <section aria-label="Service dependency graph" className="panel flex min-h-[470px] flex-col">
            <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-line px-4 py-3">
              <h2 className="case-title text-[16px]">Service dependencies</h2>
              <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-ash">
                {[
                  ["var(--ok)", "Healthy"],
                  ["var(--warn)", "Degraded"],
                  ["var(--bad)", "Failing"],
                  ["var(--unknown)", "No data"],
                ].map(([c, l]) => (
                  <li key={l} className="flex items-center gap-1.5">
                    <span className="h-2.5 w-1.5 rounded-sm" style={{ background: c }} />
                    {l}
                  </li>
                ))}
                <li className="flex items-center gap-1.5">
                  <span className="h-3 w-3 rounded-[3px] border-2" style={{ borderColor: "var(--brass)" }} />
                  Probable origin
                </li>
                <li className="flex items-center gap-1.5">
                  <svg width="18" height="6" aria-hidden="true">
                    <line x1="0" y1="3" x2="18" y2="3" stroke="var(--thread)" strokeWidth="2" strokeDasharray="5 3" />
                  </svg>
                  Failure propagation
                </li>
              </ul>
            </div>
            <div className="min-h-0 flex-1">
              <ServiceGraph graph={data?.graph} selected={selectedService} onSelect={setSelectedService} />
            </div>
            <p className="border-t border-line px-4 py-2 text-[12px] text-ash-dim">
              {data?.graph.root_cause ? (
                <>
                  <span className="text-ash">
                    Diagnosis for {data.graph.incident_id}: probable origin{" "}
                    <span style={{ color: "var(--brass)" }}>{svcName(data.graph.root_cause)}</span>{data.graph.failure_propagation.length > 1
                      ? ", with a probable failure propagation path supported by available evidence."
                      : ". Insufficient evidence to establish a reliable failure propagation path."}{" "}
                  </span>
                </>
              ) : null}
              Health from the last {data?.thresholds.window_seconds ?? 30}s of telemetry. Select a service for logs, traces and incidents.
            </p>
          </section>

          <div className="min-w-0 lg:h-[470px]">
            <IncidentPanel
              incidents={data?.incidents}
              selected={selectedIncident}
              onSelect={(id) => {
                setSelectedIncident(id);
                setPinned(true);
              }}
              onInvestigate={investigate}
              startError={startError}
            />
          </div>
        </div>

        <MetricsCharts data={ts} error={tsError as Error | undefined} />

        {selectedIncident && (
          <div id="case-report">
          <InvestigationReport
            key={selectedIncident}
            incidentId={selectedIncident}
            onInvestigate={investigate}
            startError={startError?.id === selectedIncident ? startError.message : null}
          />
          </div>
        )}
      </main>
      {selectedService && <ServiceDrawer service={selectedService} onClose={() => setSelectedService(null)} />}
    </div>
  );
}
