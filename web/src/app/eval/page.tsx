"use client";

import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface DatasetSummary {
  name: string;
  path: string;
  count: number;
  categories: Record<string, number>;
}

interface EvalRunSummary {
  filename: string;
  kind: string;
  evaluated_at: string | null;
  meta: Record<string, unknown>;
}

export default function EvalDashboardPage() {
  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [runs, setRuns] = useState<EvalRunSummary[]>([]);
  const [selected, setSelected] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<DatasetSummary[]>("/eval/datasets")
      .then(setDatasets)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
    apiGet<EvalRunSummary[]>("/eval/runs")
      .then((list) => {
        setRuns(list);
        if (list[0]) {
          apiGet<Record<string, unknown>>(`/eval/runs/${list[0].filename}`)
            .then(setSelected)
            .catch(() => {});
        }
      })
      .catch(() => {});
  }, []);

  async function loadRun(filename: string) {
    const data = await apiGet<Record<string, unknown>>(`/eval/runs/${filename}`);
    setSelected(data);
  }

  return (
    <div>
      <h1>Evaluation Dashboard</h1>
      {error && <div className="card">{error}</div>}

      <div className="card">
        <h2>Versioned Datasets ({datasets.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Queries</th>
              <th>Categories</th>
            </tr>
          </thead>
          <tbody>
            {datasets.map((d) => (
              <tr key={d.name}>
                <td>
                  <code>{d.name}</code>
                </td>
                <td>{d.count}</td>
                <td className="muted">
                  {Object.entries(d.categories)
                    .map(([k, v]) => `${k} (${v})`)
                    .join(", ")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="grid-2">
        <div className="card">
          <h2>Saved Benchmark Runs ({runs.length})</h2>
          <table>
            <thead>
              <tr>
                <th>File</th>
                <th>Kind</th>
                <th>Evaluated</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.filename}>
                  <td>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => loadRun(r.filename)}
                    >
                      {r.filename}
                    </button>
                  </td>
                  <td>
                    <span className="badge">{r.kind}</span>
                  </td>
                  <td className="muted">{r.evaluated_at ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="card">
          <h2>Run Details</h2>
          <pre style={{ overflow: "auto", maxHeight: "420px" }}>
            {selected ? JSON.stringify(selected, null, 2) : "Select a run"}
          </pre>
        </div>
      </div>
    </div>
  );
}
