"use client";

import { useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  getBezierPath,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import { HEALTH_COLOR, ms, pct } from "@/lib/format";
import type { GraphEdge, GraphNode, GraphPayload } from "@/lib/types";

type ServiceNodeData = GraphNode & { hasDiagnosis: boolean; selected: boolean } & Record<string, unknown>;
type ServiceFlowNode = Node<ServiceNodeData, "service">;
type DepFlowEdge = Edge<GraphEdge & Record<string, unknown>, "dep">;

const NODE_W = 196;
const NODE_H = 86;
const COL = 250;
const ROW = 150;

function ServiceNode({ data }: NodeProps<ServiceFlowNode>) {
  const color = HEALTH_COLOR[data.health];
  const root = data.probable_root_cause;
  const dimmed = data.hasDiagnosis && !data.on_propagation_path && !root;
  return (
    <div
      className="relative cursor-pointer select-none"
      style={{ width: NODE_W, opacity: dimmed ? 0.55 : 1 }}
      aria-label={`${data.label}: ${data.status_label}`}
    >
      {root && (
        <>
          <div className="pulse pointer-events-none absolute -inset-[7px] rounded-[14px] border-2" style={{ borderColor: "var(--brass)" }} />
          <div
            className="absolute -bottom-[30px] left-0 right-0 text-center text-[12px] font-semibold"
            style={{ color: "var(--brass)" }}
          >
            Probable origin
          </div>
        </>
      )}
      <Handle type="target" position={Position.Top} id="t" className="!opacity-0" />
      <Handle type="source" position={Position.Top} id="ts" className="!opacity-0" />
      <div
        className="flex overflow-hidden rounded-[10px] border bg-slate-2"
        style={{
          borderColor: data.selected ? "var(--parchment)" : data.on_propagation_path && !root ? "var(--thread)" : "var(--line-strong)",
          height: NODE_H,
        }}
      >
        <div className="w-[6px] shrink-0" style={{ background: color }} />
        <div className="flex min-w-0 flex-1 flex-col justify-between px-3 py-2">
          <div className="flex items-baseline justify-between gap-2">
            <span className="truncate text-[14px] font-semibold text-parchment">{data.label}</span>
          </div>
          <span className="text-[12px]" style={{ color }}>
            {data.status_label}
          </span>
          <div className="tabular flex gap-3 text-[12px] text-ash">
            {data.utilization !== null && data.utilization !== undefined ? (
              <span>
                pool <span className="text-parchment">{Math.round(data.utilization)}%</span>
              </span>
            ) : null}
            <span>
              err <span className="text-parchment">{data.request_count ? pct(data.error_rate, 0) : "—"}</span>
            </span>
            <span>
              <span className="text-parchment">{data.request_count ? ms(data.avg_latency_ms) : "—"}</span>
            </span>
          </div>
        </div>
      </div>
      <Handle type="source" position={Position.Bottom} id="b" className="!opacity-0" />
      <Handle type="target" position={Position.Bottom} id="bt" className="!opacity-0" />
    </div>
  );
}

function DependencyEdge(props: EdgeProps<DepFlowEdge>) {
  const { sourceX, sourceY, targetX, targetY, data, id } = props;
  const onPath = !!data?.on_propagation_path;
  // Normal edges: caller (top) -> dependency (bottom).
  // Propagation edges are drawn the other way round: failure travels from the dependency up to its caller.
  const [path] = onPath
    ? getBezierPath({ sourceX: targetX, sourceY: targetY, sourcePosition: Position.Top, targetX: sourceX, targetY: sourceY, targetPosition: Position.Bottom })
    : getBezierPath({ sourceX, sourceY, sourcePosition: Position.Bottom, targetX, targetY, targetPosition: Position.Top });
  if (onPath) {
    return (
      <>
        <BaseEdge id={`${id}-glow`} path={path} style={{ stroke: "var(--thread)", strokeOpacity: 0.18, strokeWidth: 8 }} />
        <BaseEdge
          id={id}
          path={path}
          className="thread-path"
          markerEnd={`url(#thread-arrow)`}
          style={{ stroke: "var(--thread)", strokeWidth: 2.25, strokeDasharray: "8 4" }}
        />
      </>
    );
  }
  const bad = data?.target_health === "failing" || data?.target_health === "degraded";
  return (
    <BaseEdge
      id={id}
      path={path}
      markerEnd={`url(#dep-arrow)`}
      style={{ stroke: bad ? "var(--ash)" : "var(--line-strong)", strokeWidth: 1.5 }}
    />
  );
}

const nodeTypes = { service: ServiceNode };
const edgeTypes = { dep: DependencyEdge };

function layout(nodes: GraphNode[], edges: GraphEdge[]): Record<string, { x: number; y: number }> {
  const byDepth = new Map<number, GraphNode[]>();
  for (const n of nodes) {
    const d = n.depth >= 99 ? 3 : n.depth;
    if (!byDepth.has(d)) byDepth.set(d, []);
    byDepth.get(d)!.push(n);
  }
  const pos: Record<string, { x: number; y: number }> = {};
  const depths = [...byDepth.keys()].sort((a, b) => a - b);
  for (const d of depths) {
    const row = byDepth.get(d)!;
    if (d <= 1) {
      // Put the node with the most dependencies in the middle so its subtree sits under it.
      const outDeg = (id: string) => edges.filter((e) => e.source === id).length;
      row.sort((a, b) => a.id.localeCompare(b.id));
      const hub = [...row].sort((a, b) => outDeg(b.id) - outDeg(a.id))[0];
      const rest = row.filter((n) => n !== hub);
      const ordered = [...rest.slice(0, Math.ceil(rest.length / 2)), hub, ...rest.slice(Math.ceil(rest.length / 2))].filter(Boolean);
      ordered.forEach((n, i) => (pos[n.id] = { x: (i - (ordered.length - 1) / 2) * COL, y: d * ROW }));
    } else {
      const used: number[] = [];
      row.forEach((n) => {
        const parents = edges.filter((e) => e.target === n.id && pos[e.source]).map((e) => pos[e.source].x);
        let x = parents.length ? parents.reduce((a, b) => a + b, 0) / parents.length : 0;
        while (used.some((u) => Math.abs(u - x) < COL * 0.8)) x += COL;
        used.push(x);
        pos[n.id] = { x, y: d * ROW };
      });
    }
  }
  return pos;
}

export default function ServiceGraph({
  graph,
  selected,
  onSelect,
}: {
  graph?: GraphPayload;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const structureKey = graph ? graph.nodes.map((n) => `${n.id}:${n.depth}`).join(",") + "|" + graph.edges.map((e) => e.id).join(",") : "";
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const positions = useMemo(() => (graph ? layout(graph.nodes, graph.edges) : {}), [structureKey]);

  const hasDiagnosis = !!graph?.root_cause;
  const nodes: ServiceFlowNode[] = (graph?.nodes ?? []).map((n) => ({
    id: n.id,
    type: "service",
    position: { x: (positions[n.id]?.x ?? 0) - NODE_W / 2, y: positions[n.id]?.y ?? 0 },
    data: { ...n, hasDiagnosis, selected: selected === n.id },
    draggable: false,
  }));
  const edges: DepFlowEdge[] = (graph?.edges ?? []).map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: "b",
    targetHandle: "t",
    type: "dep",
    data: { ...e },
  }));

  return (
    <div className="relative h-full w-full" style={{ minHeight: 430 }}>
      <svg width="0" height="0" className="absolute">
        <defs>
          <marker id="dep-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--line-strong)" />
          </marker>
          <marker id="thread-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--thread)" />
          </marker>
        </defs>
      </svg>
      {graph ? (
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          fitView
          fitViewOptions={{ padding: 0.3 }}
          nodesConnectable={false}
          nodesDraggable={false}
          elementsSelectable={false}
          zoomOnScroll={false}
          panOnScroll={false}
          preventScrolling={false}
          minZoom={0.4}
          maxZoom={1.6}
          onNodeClick={(_, n) => onSelect(n.id)}
          forceColorMode="dark"
          defaultEdgeOptions={{ markerEnd: { type: MarkerType.ArrowClosed } }}
          style={{ background: "transparent" }}
        >
          <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#2a2e35" />
          <Controls showInteractive={false} position="bottom-right" />
        </ReactFlow>
      ) : (
        <div className="flex h-full items-center justify-center text-ash">Loading the service map…</div>
      )}
    </div>
  );
}
