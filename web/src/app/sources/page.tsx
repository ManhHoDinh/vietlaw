"use client";

import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";

interface SourceOut {
  id: string;
  name: string;
  url: string | null;
  source_type: string;
  trust_level: string;
  enabled: boolean;
  monitoring_status: string;
  last_checked_at: string | null;
  consecutive_failures: number;
  last_error: string | null;
}

export default function SourcesPage() {
  const [sources, setSources] = useState<SourceOut[]>([]);
  const [token, setToken] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function load() {
    apiGet<SourceOut[]>("/sources")
      .then(setSources)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }

  useEffect(() => {
    load();
  }, []);

  async function checkSource(id: string) {
    setError(null);
    setMsg(null);
    try {
      const res = await apiPost<{
        listed: number;
        already_known: number;
        proposed: string[];
      }>(`/admin/sources/${encodeURIComponent(id)}/check`, {}, token);
      setMsg(
        `Checked ${id}: listed=${res.listed}, known=${res.already_known}, proposed=${res.proposed.length}`
      );
      load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <div>
      <h1>Legal Source Management</h1>
      <div className="card row">
        <label className="muted">
          Admin Token:{" "}
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Admin token (Bearer)"
          />
        </label>
        {msg && <span className="badge badge-ok">{msg}</span>}
        {error && <span className="badge badge-err">{error}</span>}
      </div>

      <div className="card">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>Name</th>
              <th>Type / Trust</th>
              <th>Status</th>
              <th>Failures</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {sources.map((s) => (
              <tr key={s.id}>
                <td>
                  <code>{s.id}</code>
                </td>
                <td>
                  <div>{s.name}</div>
                  {s.url && (
                    <a href={s.url} target="_blank" rel="noreferrer" className="muted">
                      {s.url}
                    </a>
                  )}
                </td>
                <td>
                  {s.source_type} / {s.trust_level}
                </td>
                <td>
                  <span
                    className={`badge ${
                      s.monitoring_status === "active"
                        ? "badge-ok"
                        : "badge-warn"
                    }`}
                  >
                    {s.monitoring_status}
                  </span>
                </td>
                <td>{s.consecutive_failures}</td>
                <td>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => checkSource(s.id)}
                  >
                    Check Now
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
