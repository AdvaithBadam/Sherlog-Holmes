"use client";

import { useState } from "react";
import useSWR from "swr";
import { fetcher, post } from "@/lib/api";
import { clock, svcName } from "@/lib/format";
import type { IncidentDetail, Investigation, Report, TelemetryRecord } from "@/lib/types";
import EvidenceBoard from "./EvidenceBoard";
import { investigateLabel, progressLabel } from "./IncidentPanel";
import Timeline from "./Timeline";

const HYP: Record<string, { text: string; color: string }> = {
  supported: { text: "Supported", color: "var(--ok)" },
  rejected: { text: "Rejected", color: "var(--bad)" },
  inconclusive: { text: "Inconclusive", color: "var(--warn)" },
};

const MODE_TEXT: Record<string, string> = {
  mock: "Mock heuristic investigator (no AI)",
  live: "Gemini investigation engine",
  http: "External investigation engine",
};

function Section({ title, aside, children }: { title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="panel p-4">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h3 className="case-title text-[15.5px]">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

function RootCause({ report, inv, reviewed }: { report: Report; inv: Investigation; reviewed: string | null }) {
  const rc = report.root_cause;
  const check = inv.evidence_check;
  const rcIds = rc.evidence_ids;
  const missing = rcIds.filter((id) => check?.missing.includes(id)).length;
  return (
    <section className="panel relative overflow-hidden p-5" style={{ borderColor: "var(--brass-dim)" }}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-[13px] font-semibold" style={{ color: "var(--brass)" }}>
          Probable root cause
        </h3>
        <span className="text-[12px] text-ash">{reviewed ?? "Not confirmed: pending human review"}</span>
      </div>
      <p className="case-title mt-2 text-[30px] leading-tight text-parchment">{rc.service ? svcName(rc.service) : "Undetermined"}</p>
      <p className="mt-1 text-[14px] leading-relaxed text-parchment">{rc.description || "The engine gave no description."}</p>
      <div className="tabular mt-3 flex flex-wrap gap-x-5 gap-y-1 text-[12.5px] text-ash">
        <span>
          Reported confidence <span className="capitalize text-parchment">{rc.confidence}</span>
        </span>
        <span>
          Evidence <span className="text-parchment">{rcIds.length - missing} verified</span>
          {missing > 0 && <span className="text-bad">, {missing} unverified</span>}
        </span>
        <span>{MODE_TEXT[report.mode] ?? report.mode}{report.extra?.engine?.model ? ` / ${report.extra.engine.model}` : ""}</span>
      </div>
      {report.summary && <p className="mt-3 max-w-[72ch] border-t border-line pt-3 text-[13.5px] leading-relaxed text-ash">{report.summary}</p>}
    </section>
  );
}

function Propagation({ report, inv }: { report: Report; inv: Investigation }) {
  const chain = report.failure_propagation;
  const s = inv.bundle_stats;
  return (
    <Section title="Failure propagation">
      {chain.length ? (
        <ol className="flex flex-wrap items-center gap-2">
          {chain.map((svc, i) => (
            <li key={`${svc}-${i}`} className="flex items-center gap-2">
              <span
                className="rounded-md border px-3 py-1.5 text-[13.5px]"
                style={{
                  borderColor: i === 0 ? "var(--brass)" : "var(--thread)",
                  color: i === 0 ? "var(--brass)" : "var(--parchment)",
                }}
              >
                {svcName(svc)}
              </span>
              {i < chain.length - 1 && (
                <svg width="26" height="10" viewBox="0 0 26 10" aria-hidden="true">
                  <path d="M0 5 H22 M17 1 L23 5 L17 9" stroke="var(--thread)" strokeWidth="1.8" fill="none" />
                </svg>
              )}
            </li>
          ))}
        </ol>
      ) : (
        <p className="text-[13px] text-ash">The engine did not report a propagation path.</p>
      )}
      <p className="mt-3 text-[12.5px] text-ash">
        {chain.length > 1 ? `The originating failure is on the left. ${svcName(chain[chain.length - 1])} shows the symptom users experience.` : ""}
      </p>
      {s && (
        <p className="tabular mt-3 border-t border-line pt-3 text-[12.5px] text-ash">
          Graph-guided retrieval sent {s.records_included.toLocaleString()} of {s.records_in_window.toLocaleString()} records from the
          incident window ({s.record_reduction_pct}% fewer), about {s.approx_bundle_tokens.toLocaleString()} tokens instead of{" "}
          {s.approx_raw_window_tokens.toLocaleString()}.
        </p>
      )}
    </Section>
  );
}

function Hypotheses({ report, onEvidence }: { report: Report; onEvidence: (id: string) => void }) {
  return (
    <Section title="Hypotheses considered" aside={<span className="text-[12px] text-ash">{report.hypotheses.length} examined</span>}>
      {!report.hypotheses.length && <p className="text-[13px] text-ash">The engine did not report competing hypotheses.</p>}
      <ul className="space-y-3">
        {report.hypotheses.map((h, i) => {
          const st = HYP[h.status] ?? HYP.inconclusive;
          return (
            <li key={i} className="border-l-2 pl-3" style={{ borderColor: st.color }}>
              <div className="flex items-baseline justify-between gap-3">
                <span className="text-[13.5px] text-parchment">{h.description}</span>
                <span className="shrink-0 text-[12px] font-semibold" style={{ color: st.color }}>
                  {st.text}
                </span>
              </div>
              {h.reason && <p className="mt-0.5 text-[12.5px] leading-snug text-ash">{h.reason}</p>}
              {h.evidence_ids.length > 0 && (
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {h.evidence_ids.map((id) => (
                    <button
                      key={id}
                      onClick={() => onEvidence(id)}
                      className="rounded border border-line px-1.5 font-mono text-[11px] text-ash hover:border-brass hover:text-brass"
                    >
                      {id.slice(0, 8)}
                    </button>
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

function Remediation({ incidentId, report, detail, onReviewed }: { incidentId: string; report: Report; detail: IncidentDetail; onReviewed: () => void }) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const reviews = detail.reviews.filter((r) => r.investigation_id === (detail.successful_investigation ?? detail.investigation)?.id && r.recommendation_index === null);
  const last = reviews[reviews.length - 1];

  async function decide(decision: "approved" | "rejected") {
    setBusy(true);
    setErr(null);
    try {
      await post(`/incidents/${incidentId}/review`, { investigation_id: (detail.successful_investigation ?? detail.investigation)?.id, decision, comment: comment || null, reviewer: "on-call engineer" });
      setComment("");
      onReviewed();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Recommended remediation">
      {report.recommendations.length ? (
        <ol className="list-decimal space-y-1.5 pl-5 text-[13.5px] leading-snug text-parchment marker:text-ash">
          {report.recommendations.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ol>
      ) : (
        <p className="text-[13px] text-ash">No remediation was suggested.</p>
      )}
      <div className="mt-4 border-t border-line pt-3">
        <label className="block text-[12px] text-ash" htmlFor="review-comment">
          Review note (optional)
        </label>
        <input
          id="review-comment"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="e.g. confirmed leak in order export job"
          className="mt-1 w-full rounded-md border border-line bg-coal px-3 py-1.5 text-[13px] text-parchment placeholder:text-ash-dim"
        />
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <button
            disabled={busy}
            onClick={() => decide("approved")}
            className="rounded-md px-3 py-1.5 text-[13px] font-semibold disabled:opacity-50"
            style={{ background: "var(--ok)", color: "#0f1a13" }}
          >
            Approve remediation
          </button>
          <button
            disabled={busy}
            onClick={() => decide("rejected")}
            className="rounded-md border px-3 py-1.5 text-[13px] font-semibold disabled:opacity-50"
            style={{ borderColor: "var(--bad)", color: "var(--bad)" }}
          >
            Reject remediation
          </button>
          <span className="text-[12px] text-ash">Records your decision only. Nothing is executed.</span>
        </div>
        {err && <p className="mt-2 text-[12.5px] text-bad">{err}</p>}
        {last && (
          <p className="mt-2 text-[12.5px]" style={{ color: last.decision === "approved" ? "var(--ok)" : "var(--bad)" }}>
            {last.decision === "approved" ? "Approved" : "Rejected"} by {last.reviewer} at {clock(last.created_at)}
            {last.comment ? `: “${last.comment}”` : ""}
          </p>
        )}
      </div>
    </Section>
  );
}

function Limitations({ report, inv }: { report: Report; inv: Investigation }) {
  const unsupported = [...(inv.evidence_check?.unsupported_claims ?? []), ...(report.verification?.unsupported_claims ?? [])];
  const items = [...report.limitations, ...unsupported];
  return (
    <Section title="Limitations and uncertainty">
      {items.length ? (
        <ul className="list-disc space-y-1 pl-5 text-[13px] leading-snug text-ash marker:text-warn">
          {items.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-ash">No limitations were reported.</p>
      )}
      {inv.evidence_requests.length > 0 && (
        <div className="mt-4 border-t border-line pt-3">
          <h4 className="mb-1.5 text-[12.5px] font-semibold text-parchment">Additional evidence requested by the engine</h4>
          <ul className="space-y-1">
            {inv.evidence_requests.map((r, i) => (
              <li key={i} className="font-mono text-[11.5px] text-ash">
                {Object.entries(r.filters)
                  .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
                  .join("  ")}{" "}
                <span className="text-parchment">({r.returned} records)</span>
                {r.note && <span className="text-warn"> {r.note}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Section>
  );
}

export default function InvestigationReport({
  incidentId,
  onInvestigate,
  startError,
}: {
  incidentId: string;
  onInvestigate: (id: string) => void;
  startError: string | null;
}) {
  const { data, error, mutate } = useSWR<IncidentDetail>(`/incidents/${incidentId}`, fetcher, {
    refreshInterval: (d) => (d?.investigating ? 1000 : 3000),
  });
  const [focus, setFocus] = useState<string | null>(null);
  const [inspected, setInspected] = useState<TelemetryRecord | null>(null);

  if (error) return <div className="panel p-5 text-[13px] text-bad">Couldn&apos;t load {incidentId}: {(error as Error).message}</div>;
  if (!data) return <div className="panel p-5 text-[13px] text-ash">Loading {incidentId}…</div>;

  const inc = data.incident;
  const attempt = data.investigation;
  const inv = data.successful_investigation ?? attempt;
  const report = inv?.status === "completed" ? inv.report : null;
  const cited = new Set(Object.keys(inv?.evidence_check?.status ?? {}));
  const lastReview = data.reviews.filter((r) => r.investigation_id === inv?.id && r.recommendation_index === null).slice(-1)[0];

  async function showEvidence(id: string) {
    if (cited.has(id)) {
      setFocus(null);
      setTimeout(() => setFocus(id), 0);
      setInspected(null);
      return;
    }
    try {
      setInspected(await fetcher<TelemetryRecord>(`/evidence/${id}`));
    } catch {
      setInspected({ id, type: "log", timestamp: "", service: "?", attributes: {}, message: "Record not found" });
    }
  }

  const running = data.investigating || attempt?.status === "running";
  const archived = !running && inc.telemetry_available === false;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3 px-1">
        <div>
          <h2 className="case-title text-[22px]">Case {inc.id}</h2>
          <p className="mt-0.5 max-w-[80ch] text-[13.5px] text-ash">
            {inc.alert}. Detected {clock(inc.detected_at)}
            {inc.resolved_at ? `, resolved ${clock(inc.resolved_at)}` : ", still active"}.
          </p>
        </div>
        {!running && !archived && (
          <button
            onClick={() => onInvestigate(inc.id)}
            className="rounded-md px-3 py-1.5 text-[13px] font-semibold"
            style={
              report
                ? { border: "1px solid var(--line-strong)", color: "var(--parchment)" }
                : { background: "var(--brass)", color: "#1a1610" }
            }
          >
            {investigateLabel({ ...inc, investigating: data.investigating })}
          </button>
        )}
      </div>
      {startError && <p className="px-1 text-[13px] text-bad">{startError}</p>}

      {running && (
        <section className="panel flex items-start gap-4 p-5" aria-live="polite">
          <span className="pulse mt-1 h-3 w-3 shrink-0 rounded-full" style={{ background: "var(--brass)" }} />
          <div>
            <p className="text-[14px] text-parchment">Investigating {inc.id} with the {MODE_TEXT[attempt?.mode ?? ""] ?? attempt?.mode}…</p>
            <p className="mt-1 text-[12.5px] text-ash">
              {progressLabel(inc)}
            </p>
            {attempt?.evidence_requests.map((r, i) => (
              <p key={i} className="mt-1 font-mono text-[11.5px] text-ash">
                requested {Object.entries(r.filters).map(([k, v]) => `${k}=${String(v)}`).join(" ")}: {r.returned} records
              </p>
            ))}
          </div>
        </section>
      )}

      {archived && (
        <section className="panel p-5 text-[13px] text-ash">
          Archived case. The original telemetry has expired. Use Demo controls to replay the recording and investigate the new incident.
          {attempt?.error && <details className="mt-2 [overflow-wrap:anywhere]">
            <summary className="cursor-pointer">Last attempt details</summary>{attempt.error}
          </details>}
        </section>
      )}
      {attempt?.status === "failed" && !running && !archived && (
        <section className="panel p-5" style={{ borderColor: "var(--bad)" }}>
          <p className="text-[14px] text-parchment">The investigation didn&apos;t finish.</p>
          <p className="mt-1 font-mono text-[12.5px] text-bad [overflow-wrap:anywhere]">{attempt.error}</p>
          <p className="mt-2 text-[12.5px] text-ash">
            Incident detection and telemetry are unaffected. Check the engine configuration (INVESTIGATION_MODE, Gemini API key) and retry.
          </p>
        </section>
      )}

      {!inv && !running && !archived && (
        <section className="panel p-5 text-[13.5px] leading-relaxed text-ash">
          Not investigated yet. Investigating collects failed traces, logs and metrics along the dependency graph for this incident window
          and asks the {MODE_TEXT[inc.investigation_mode ?? ""] ?? "investigation engine"} to identify where the failure started.
        </section>
      )}

      {report && inv && inv.id !== attempt?.id && (
        <p className="panel p-3 text-[13px] text-ash">
          Showing the earlier successful report {inv.id}, completed {inv.finished_at}.
          {running ? " A new investigation is running." : archived ? "" : " The latest attempt failed."}
        </p>
      )}

      {report && inv && (
        <>
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-5">
            <div className="xl:col-span-3">
              <RootCause report={report} inv={inv} reviewed={lastReview ? `${lastReview.decision === "approved" ? "Approved" : "Rejected"} by reviewer` : null} />
            </div>
            <div className="xl:col-span-2">
              <Propagation report={report} inv={inv} />
            </div>
          </div>
        </>
      )}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-5">
        {report && (
          <div className="xl:col-span-3">
            <Hypotheses report={report} onEvidence={showEvidence} />
          </div>
        )}
        <div className={report ? "xl:col-span-2" : "xl:col-span-5"}>
          <Section title="Incident timeline" aside={<span className="text-[12px] text-ash">built from telemetry</span>}>
            <div className="max-h-[420px] overflow-y-auto pr-1">
              <Timeline events={data.timeline} onEvidence={showEvidence} />
            </div>
            {inspected && (
              <div className="mt-3 border-t border-line pt-3">
                <div className="mb-1 flex items-center justify-between text-[12px] text-ash">
                  <span>Record {inspected.id}</span>
                  <button className="hover:text-parchment" onClick={() => setInspected(null)}>
                    Close
                  </button>
                </div>
                <pre className="max-h-56 overflow-auto rounded-md border border-line bg-coal p-3 font-mono text-[11.5px] text-ash">
                  {JSON.stringify(inspected, null, 2)}
                </pre>
              </div>
            )}
          </Section>
        </div>
      </div>

      {report && inv && (
        <>
          <Section
            title="Evidence board"
            aside={
              <span className="tabular text-[12px] text-ash">
                {inv.evidence_check?.verified.length ?? 0} verified
                {inv.evidence_check?.missing.length ? (
                  <span className="text-bad">, {inv.evidence_check.missing.length} unverified</span>
                ) : null}
              </span>
            }
          >
            <EvidenceBoard investigation={inv} focusId={focus} />
          </Section>
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <Remediation key={inv.id} incidentId={inc.id} report={report} detail={data} onReviewed={() => mutate()} />
            <Limitations report={report} inv={inv} />
          </div>
        </>
      )}
    </div>
  );
}
