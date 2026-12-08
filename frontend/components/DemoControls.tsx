"use client";

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { fetcher, post } from "@/lib/api";
import type { ReplayStatus } from "@/lib/types";

const ACTIONS = [
  { id: "start-traffic", label: "Start traffic" },
  { id: "inject-fault", label: "Inject fault" },
  { id: "reset", label: "Reset environment" },
  { id: "stop-traffic", label: "Stop traffic" },
];

export default function DemoControls({ demoConfigured, replay }: { demoConfigured: boolean; replay?: ReplayStatus }) {
  const [open, setOpen] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [dataset, setDataset] = useState("");
  const [speed, setSpeed] = useState(1);
  const ref = useRef<HTMLDivElement>(null);
  const { data: ds } = useSWR<{ datasets: { name: string }[] }>(open ? "/replay/datasets" : null, fetcher);

  useEffect(() => {
    if (!dataset && ds?.datasets.length) setDataset(ds.datasets[0].name);
  }, [ds, dataset]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function run(key: string, fn: () => Promise<unknown>, done: string) {
    setBusy(key);
    setMsg(null);
    try {
      await fn();
      setMsg({ tone: "ok", text: done });
    } catch (e) {
      setMsg({ tone: "bad", text: (e as Error).message });
    } finally {
      setBusy(null);
    }
  }

  const btn =
    "rounded-md border border-line bg-slate-2 px-3 py-1.5 text-[13px] text-parchment hover:border-line-strong disabled:cursor-not-allowed disabled:opacity-40";

  return (
    <div className="relative" ref={ref}>
      <button
        className="rounded-full border border-line bg-slate px-3 py-1 text-[12.5px] text-parchment hover:border-line-strong"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        Demo controls
      </button>
      {open && (
        <div className="panel absolute right-0 z-50 mt-2 w-[340px] p-4 shadow-2xl shadow-black/50">
          <h2 className="text-[13px] font-semibold text-parchment">Demo environment</h2>
          <p className="mt-1 text-[12px] text-ash">
            {demoConfigured
              ? "Sends commands to the demo environment. Detection and investigation never see them."
              : "Set DEMO_CONTROL_URL on the backend to enable these, or run the demo scripts in a terminal."}
          </p>
          <div className="mt-3 grid grid-cols-2 gap-2">
            {ACTIONS.map((a) => (
              <button
                key={a.id}
                className={btn}
                disabled={!demoConfigured || busy !== null}
                onClick={() => run(a.id, () => post(`/demo/${a.id}`, {}), `${a.label}: sent`)}
              >
                {busy === a.id ? "Sending…" : a.label}
              </button>
            ))}
          </div>

          <h2 className="mt-5 text-[13px] font-semibold text-parchment">Replay recorded telemetry</h2>
          {replay?.running ? (
            <div className="mt-2 flex items-center justify-between gap-2 text-[12.5px] text-ash">
              <span className="tabular">
                {replay.dataset}: {replay.sent?.toLocaleString()} of {replay.total?.toLocaleString()} records
              </span>
              <button className={btn} disabled={busy !== null} onClick={() => run("stop", () => post("/replay/stop"), "Replay stopped")}>
                Stop
              </button>
            </div>
          ) : (
            <div className="mt-2 space-y-2">
              <label className="block text-[12px] text-ash">
                Dataset
                <select
                  className="mt-1 w-full rounded-md border border-line bg-slate-2 px-2 py-1.5 text-[13px] text-parchment"
                  value={dataset}
                  onChange={(e) => setDataset(e.target.value)}
                >
                  {(ds?.datasets ?? []).map((d) => (
                    <option key={d.name} value={d.name}>
                      {d.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center justify-between text-[12px] text-ash">
                Speed
                <select
                  className="rounded-md border border-line bg-slate-2 px-2 py-1 text-[13px] text-parchment"
                  value={speed}
                  onChange={(e) => setSpeed(Number(e.target.value))}
                >
                  {[1, 2, 4].map((s) => (
                    <option key={s} value={s}>
                      {s}× real time
                    </option>
                  ))}
                </select>
              </label>
              <button
                className={`${btn} w-full`}
                disabled={!dataset || busy !== null}
                onClick={() => run("replay", () => post("/replay", { dataset, speed }), `Replaying ${dataset}`)}
              >
                {busy === "replay" ? "Starting…" : "Start replay"}
              </button>
            </div>
          )}

          <div className="mt-5 border-t border-line pt-3">
            <button
              className="text-[12.5px] text-ash underline-offset-2 hover:text-bad hover:underline"
              disabled={busy !== null}
              onClick={() => {
                if (window.confirm("Delete all stored telemetry, incidents and investigations? This can't be undone.")) {
                  run("reset", () => post("/admin/reset"), "All data cleared");
                }
              }}
            >
              Clear all stored data
            </button>
          </div>
          {msg && (
            <p className={`mt-3 text-[12px] ${msg.tone === "ok" ? "text-ok" : "text-bad"}`} role="status">
              {msg.text}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
