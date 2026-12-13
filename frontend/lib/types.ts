export type Health = "healthy" | "degraded" | "failing" | "unknown";

export interface ServiceStats {
  service: string;
  display_name: string;
  request_count: number;
  error_count: number;
  error_rate: number;
  avg_latency_ms: number;
  p95_latency_ms: number;
  consecutive_failures: number;
  error_logs: number;
  warn_logs: number;
  utilization: number | null;
  health: Health;
  status_label: string;
  metrics: Record<string, number>;
}

export interface GraphNode {
  id: string;
  label: string;
  health: Health;
  status_label: string;
  error_rate: number;
  avg_latency_ms: number;
  request_count: number;
  utilization: number | null;
  depth: number;
  affected: boolean;
  probable_root_cause: boolean;
  on_propagation_path: boolean;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  origin: string;
  target_health: Health;
  target_error_rate: number;
  on_propagation_path: boolean;
}

export interface GraphPayload {
  nodes: GraphNode[];
  edges: GraphEdge[];
  root_cause: string | null;
  failure_propagation: string[];
  incident_id: string | null;
}

export type IncidentStatus = "detected" | "investigating" | "investigation_completed" | "resolved";

export interface IncidentSummary {
  id: string;
  status: IncidentStatus;
  severity: "low" | "medium" | "high" | "critical";
  detected_at: string;
  affected_service: string;
  affected_services: string[];
  alert: string;
  investigation_status: "not_started" | "running" | "completed" | "failed";
  investigation_id?: string | null;
  investigation_mode?: string;
  investigation_error?: string | null;
  telemetry_available?: boolean;
  stage?: "planning" | "diagnosis";
  elapsed_s?: number;
  probable_root_cause?: { service: string; description: string; confidence: string } | null;
  resolved_at: string | null;
  time_window: { start: string; end: string };
  signal_count: number;
  investigating: boolean;
}

export interface Dashboard {
  generated_at: string;
  modes: {
    investigation_mode: string;
    data_source: { mode: string; replay: ReplayStatus };
    demo_control_configured: boolean;
  };
  monitoring: {
    status: "receiving" | "stale" | "no_data";
    last_ingest_age_s: number | null;
    last_record_at: string | null;
    window_seconds: number;
  };
  overview: {
    healthy_services: number;
    degraded_services: number;
    failing_services: number;
    unknown_services: number;
    request_error_rate: number;
    avg_latency_ms: number;
    requests_in_window: number;
    active_incidents: number;
  };
  services: ServiceStats[];
  graph: GraphPayload;
  incidents: IncidentSummary[];
  thresholds: Record<string, number>;
}

export interface ReplayStatus {
  running: boolean;
  dataset?: string;
  speed?: number;
  total?: number;
  sent?: number;
  error?: string | null;
}

export interface TimeseriesPoint {
  ts: number;
  time: string;
  latency: Record<string, number>;
  error_rate: Record<string, number>;
  requests: Record<string, number>;
  pool_utilization: number | null;
}

export interface Timeseries {
  points: TimeseriesPoint[];
  incident_markers: { incident_id: string; ts: number; time: string; kind: "detected" | "resolved" }[];
  thresholds: { error_rate_percent: number; latency_ms: number; pool_utilization_percent: number };
}

export interface TelemetryRecord {
  id: string;
  type: "log" | "metric" | "trace";
  timestamp: string;
  service: string;
  trace_id?: string | null;
  attributes: Record<string, unknown>;
  // log
  level?: string;
  message?: string;
  // metric
  name?: string;
  value?: number;
  unit?: string;
  // trace
  span_id?: string;
  parent_span_id?: string | null;
  operation?: string;
  target_service?: string | null;
  duration_ms?: number;
  status?: string;
  verification?: "verified" | "verified_outside_bundle" | "verified_retrieved" | "unsupplied" | "missing";
}

export interface Hypothesis {
  description: string;
  status: "supported" | "rejected" | "inconclusive";
  reason: string;
  evidence_ids: string[];
}

export interface Report {
  incident_id: string;
  summary: string;
  root_cause: { service: string | null; description: string; confidence: string; evidence_ids: string[] };
  hypotheses: Hypothesis[];
  failure_propagation: string[];
  recommendations: string[];
  verification: { valid_references?: string[]; invalid_references?: string[]; unsupported_claims?: string[] };
  limitations: string[];
  mode: string;
  extra?: { engine?: { model: string; stage_models: string[]; provider_requests: number } };
}

export interface Investigation {
  id: string;
  incident_id: string;
  mode: string;
  status: "running" | "completed" | "failed";
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  error: string | null;
  evidence_requests: { at: string; filters: Record<string, unknown>; returned: number; note?: string }[];
  report: Report | null;
  evidence_check: {
    status: Record<string, string>;
    verified: string[];
    missing: string[];
    unsupported_claims: string[];
  } | null;
  bundle_stats: {
    records_in_window: number;
    records_included: number;
    record_reduction_pct: number;
    approx_bundle_tokens: number;
    approx_raw_window_tokens: number;
    token_reduction_pct: number;
  } | null;
  evidence?: {
    logs: TelemetryRecord[];
    metrics: TelemetryRecord[];
    traces: TelemetryRecord[];
    unverified: { id: string; verification: "missing" | "unsupplied" }[];
  };
}

export interface TimelineEvent {
  time: string;
  service: string | null;
  kind: "metric" | "log" | "trace" | "incident" | "investigation";
  title: string;
  detail: string | null;
  evidence_id: string | null;
  severity: "error" | "warn" | "info" | "ok";
}

export interface Review {
  investigation_id?: string;
  id: number;
  decision: "approved" | "rejected";
  reviewer: string;
  comment: string | null;
  recommendation_index: number | null;
  recommendation: string | null;
  created_at: string;
}

export interface IncidentDetail {
  incident: IncidentSummary & {
    signals: { service: string; rule: string; description: string; first_seen: string; peak_value: number }[];
    status_history: { status: string; at: string }[];
  };
  investigating: boolean;
  investigation: Investigation | null;
  successful_investigation?: Investigation | null;
  timeline: TimelineEvent[];
  reviews: Review[];
}

export interface ServiceDetail {
  service: string;
  display_name: string;
  stats: ServiceStats;
  upstream: string[];
  downstream: string[];
  recent_logs: TelemetryRecord[];
  failed_spans: TelemetryRecord[];
  recent_spans: TelemetryRecord[];
  latest_metrics: Record<string, TelemetryRecord>;
  incidents: IncidentSummary[];
}
