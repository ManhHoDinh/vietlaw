"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface RunDetail {
  run_id: string;
  question: string;
  status: string;
  model: string;
  prompt_version: string;
  duration_ms: number | null;
  usage: Record<string, unknown> | null;
  issues: string[];
  tool_calls: { tool: string; args: unknown; result_summary: unknown }[];
  answer: Record<string, unknown> | null;
}

export default function RunTracePage() {
  const params = useParams<{ id: string }>();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<RunDetail>(`/runs/${params.id}`)
      .then(setRun)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [params.id]);

  if (error) return <div className="card">{error}</div>;
  if (!run) return <div className="card muted">Loading trace...</div>;

  return (
    <div>
      <Link href="/runs" className="muted">
        ← All traces
      </Link>
      <div className="card" style={{ marginTop: "0.75rem" }}>
        <h1>Agent Trace {run.run_id.slice(0, 8)}</h1>
        <p>{run.question}</p>
        <div className="row muted">
          <span className="badge">{run.status}</span>
          <span>Model: {run.model}</span>
          <span>Prompt: {run.prompt_version}</span>
          <span>
            Duration: {run.duration_ms ? `${Math.round(run.duration_ms)} ms` : "—"}
          </span>
        </div>
      </div>

      <div className="card">
        <h2>Tool Calls ({run.tool_calls.length})</h2>
        {run.tool_calls.map((tc, i) => (
          <div
            key={i}
            style={{
              borderTop: "1px solid var(--border)",
              padding: "0.65rem 0",
            }}
          >
            <strong>
              {i + 1}. {tc.tool}
            </strong>
            <pre style={{ overflow: "auto", maxHeight: "200px" }}>
              {JSON.stringify(tc, null, 2)}
            </pre>
          </div>
        ))}
      </div>
    </div>
  );
}
