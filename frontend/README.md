# Sherlog Holmes dashboard

This is a Next.js 15 (App Router) app built with TypeScript, Tailwind CSS v4, React Flow (`@xyflow/react`), Recharts and SWR.

```bash
npm install
npm run dev        # http://localhost:3000
```

The backend URL comes from `NEXT_PUBLIC_API_URL` and defaults to `http://localhost:8000`.

The dashboard is a single page (`app/page.tsx`). It polls `/dashboard` every 2 s, `/metrics/timeseries` every 3 s, and the selected incident every 1–3 s.

| Component | Shows |
|---|---|
| `Header` | Brand, plus the active data source (live, simulated or replay), the investigator mode (mock or Gemini) and monitoring status |
| `DemoControls` | Demo environment buttons (proxied to Person 3's controller), dataset replay and data reset |
| `OverviewStrip` | Service health counts, active incidents, gateway error rate and latency |
| `ServiceGraph` | Dependency graph coloured by health. After an investigation it adds the probable-origin ring and the red propagation thread. |
| `ServiceDrawer` | Detail for the selected service: stats, logs, failed traces and incidents |
| `MetricsCharts` | Latency, error rate and pool utilization, with threshold and detection markers |
| `IncidentPanel` | Incident list with the Investigate button |
| `InvestigationReport` | Root cause, propagation, hypotheses, timeline, evidence board, remediation review and limitations |
| `EvidenceBoard` | The cited telemetry, grouped by type, with verified or unverified badges and the raw JSON |
| `Timeline` | Chronological events built from telemetry |

See the repository root README for the whole platform.
