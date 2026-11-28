"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface RunStep {
  seq: number;
  tool: string;
  args: Record<string, unknown>;
  summary: Record<string, unknown>;
  duration_ms: number;
  error: string | null;
}

interface RunDetail {
  id: string;
  created_at: string;
  question: string;
  as_of: string | null;
  status: string;
  model: string;
  prompt_version: string;
  index_version_id: string | null;
  duration_ms: number | null;
  usage: Record<string, unknown>;
  verification: { code: string; message: string }[];
  error: string | null;
  steps: RunStep[];
  answer: (Record<string, unknown> & { evidence?: { status: string; reason: string } }) | null;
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
        <h1>Agent Trace {run.id.slice(0, 8)}</h1>
        <p>{run.question}</p>
        <div className="row muted">
          <span className="badge">{run.status}</span>
          {run.answer?.evidence && (
            <span className="badge" title={run.answer.evidence.reason}>
              {run.answer.evidence.status.toUpperCase()}
            </span>
          )}
          <span>Model: {run.model}</span>
          <span>Prompt: {run.prompt_version}</span>
          <span>
            Duration: {run.duration_ms ? `${Math.round(run.duration_ms)} ms` : "—"}
          </span>
          {run.as_of && <span>As of: {run.as_of}</span>}
          {run.index_version_id && <span>Index: {run.index_version_id}</span>}
        </div>
        <pre className="muted">{JSON.stringify(run.usage)}</pre>
        {run.error && <p style={{ color: "var(--err)" }}>{run.error}</p>}
        {run.verification.length > 0 && (
          <ul>
            {run.verification.map((v, i) => (
              <li key={i} style={{ color: "var(--warn)" }}>
                [{v.code}] {v.message}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="card">
        <h2>Tool Calls ({run.steps.length})</h2>
        {run.steps.map((tc, i) => (
          <div
            key={i}
            style={{
              borderTop: "1px solid var(--border)",
              padding: "0.65rem 0",
            }}
          >
            <strong>
              {tc.seq}. {tc.tool}
            </strong>{" "}
            <span className="muted">{Math.round(tc.duration_ms)} ms</span>
            {tc.error && <span style={{ color: "var(--err)" }}> {tc.error}</span>}
            <pre style={{ overflow: "auto", maxHeight: "200px" }}>
              {JSON.stringify(tc, null, 2)}
            </pre>
          </div>
        ))}
      </div>
    </div>
  );
}
