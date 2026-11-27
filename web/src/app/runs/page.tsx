"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface RunSummary {
  run_id: string;
  question: string;
  status: string;
  model: string;
  duration_ms: number | null;
  created_at: string;
}

export default function RunsListPage() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<RunSummary[]>("/runs")
      .then(setRuns)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  return (
    <div>
      <h1>Agent Execution Traces</h1>
      {error && <div className="card">{error}</div>}
      <div className="card">
        <table>
          <thead>
            <tr>
              <th>Run ID</th>
              <th>Question</th>
              <th>Status</th>
              <th>Model</th>
              <th>Duration</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.run_id}>
                <td>
                  <Link href={`/runs/${r.run_id}`}>
                    <code>{r.run_id.slice(0, 8)}...</code>
                  </Link>
                </td>
                <td>{r.question}</td>
                <td>
                  <span className="badge">{r.status}</span>
                </td>
                <td className="muted">{r.model}</td>
                <td className="muted">
                  {r.duration_ms ? `${Math.round(r.duration_ms)} ms` : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
