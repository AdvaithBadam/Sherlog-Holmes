import type { Health } from "./types";

export const SERVICE_NAMES: Record<string, string> = {
  gateway: "API Gateway",
  "auth-service": "Auth Service",
  "user-service": "User Service",
  "order-service": "Order Service",
  "postgresql-pool": "PostgreSQL Pool",
};

export const SERIES_COLORS: Record<string, string> = {
  gateway: "var(--s-gateway)",
  "auth-service": "var(--s-auth)",
  "user-service": "var(--s-user)",
  "order-service": "var(--s-order)",
};

export const svcName = (id?: string | null) => (id ? SERVICE_NAMES[id] ?? id : "—");

export const HEALTH_COLOR: Record<Health, string> = {
  healthy: "var(--ok)",
  degraded: "var(--warn)",
  failing: "var(--bad)",
  unknown: "var(--unknown)",
};

export const pct = (x: number | null | undefined, digits = 1) =>
  x === null || x === undefined ? "—" : `${(x * 100).toFixed(digits)}%`;

export const ms = (x: number | null | undefined) =>
  x === null || x === undefined ? "—" : x >= 1000 ? `${(x / 1000).toFixed(2)} s` : `${Math.round(x)} ms`;

export function clock(iso?: string | null, withMs = false) {
  if (!iso) return "—";
  const d = new Date(iso);
  const base = d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return withMs ? `${base}.${String(d.getMilliseconds()).padStart(3, "0")}` : base;
}

export function ago(iso?: string | null) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  return `${Math.round(s / 3600)}h ago`;
}

export const shortId = (id: string) => (id.length > 14 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id);
