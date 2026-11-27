"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet, apiUpload } from "@/lib/api";

interface UpdateSummary {
  id: string;
  source_id: string;
  status: string;
  change_kind: string | null;
  discovered_at: string;
  error: string | null;
}

interface IndexVersionOut {
  id: string;
  status: string;
  created_at: string;
  released_at: string | null;
  embedding_model_version: string;
}

export default function UpdatesPage() {
  const [jobs, setJobs] = useState<UpdateSummary[]>([]);
  const [indexes, setIndexes] = useState<IndexVersionOut[]>([]);
  const [token, setToken] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);

  function load() {
    apiGet<UpdateSummary[]>("/updates").then(setJobs).catch(() => {});
    apiGet<IndexVersionOut[]>("/index/versions").then(setIndexes).catch(() => {});
  }

  useEffect(() => {
    load();
  }, []);

  async function onUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setError(null);
    const fd = new FormData();
    fd.append("file", file);
    try {
      await apiUpload("/admin/updates", fd, token);
      load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <div>
      <h1>Update Monitor & Index Versions</h1>

      <form className="card row" onSubmit={onUpload}>
        <input
          type="password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder="Admin Token"
        />
        <input
          type="file"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        />
        <button type="submit" disabled={!file}>
          Propose Update from File
        </button>
        {error && <span className="badge badge-err">{error}</span>}
      </form>

      <div className="card">
        <h2>Update Jobs ({jobs.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Job ID</th>
              <th>Source</th>
              <th>Kind</th>
              <th>Status</th>
              <th>Discovered</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id}>
                <td>
                  <Link href={`/updates/${j.id}`}>
                    <code>{j.id.slice(0, 8)}...</code>
                  </Link>
                </td>
                <td>{j.source_id}</td>
                <td>{j.change_kind ?? "—"}</td>
                <td>
                  <span className="badge">{j.status}</span>
                </td>
                <td className="muted">{j.discovered_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>Index Versions ({indexes.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Index ID</th>
              <th>Status</th>
              <th>Model</th>
              <th>Released</th>
            </tr>
          </thead>
          <tbody>
            {indexes.map((ix) => (
              <tr key={ix.id}>
                <td>
                  <code>{ix.id}</code>
                </td>
                <td>
                  <span
                    className={`badge ${
                      ix.status === "released" ? "badge-ok" : ""
                    }`}
                  >
                    {ix.status}
                  </span>
                </td>
                <td>
                  <code>{ix.embedding_model_version}</code>
                </td>
                <td className="muted">{ix.released_at ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
