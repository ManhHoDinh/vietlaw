"use client";

import Link from "next/link";
import { useState } from "react";
import { apiPost } from "@/lib/api";

interface SearchHit {
  rank: number;
  label: string;
  text: string;
  provision_id: string;
  provision_paths: string[];
  work_id: string;
  work_title: string;
  document_number: string | null;
  version_id: string;
  valid_from: string;
  valid_to: string | null;
  score: number;
  // Per retriever (lexical / vector / citation): its rank and raw score for this hit.
  sources: Record<string, Record<string, number>>;
  early_from: string | null;
  not_yet_in_force: { path: string; effective_from: string }[];
}

interface SearchOut {
  query: string;
  index_version_id: string;
  as_of: string | null;
  mode: string;
  degraded: string[];
  citations: unknown[];
  hits: SearchHit[];
}

export default function SearchPage() {
  const [query, setQuery] = useState("Tuổi nghỉ hưu");
  const [asOf, setAsOf] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<SearchOut | null>(null);

  async function onSearch(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const data = await apiPost<SearchOut>("/search", {
        query,
        as_of: asOf || null,
        mode,
        top_k: 15,
      });
      setRes(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div>
      <h1>Hybrid Temporal Search</h1>
      <form className="card" onSubmit={onSearch}>
        <div className="row">
          <input
            style={{ flex: 1, minWidth: "260px" }}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Tìm kiếm điều khoản hoặc số hiệu văn bản..."
          />
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="hybrid">Hybrid (RRF)</option>
            <option value="vector">Vector</option>
            <option value="lexical">Lexical (PG FTS)</option>
          </select>
          <input
            type="date"
            value={asOf}
            onChange={(e) => setAsOf(e.target.value)}
            title="As-of date"
          />
          <button type="submit" disabled={loading || !query.trim()}>
            {loading ? "Searching..." : "Search"}
          </button>
        </div>
      </form>

      {error && (
        <div className="card" style={{ borderColor: "var(--err)" }}>
          {error}
        </div>
      )}

      {res && (
        <div className="card">
          <div className="row" style={{ marginBottom: "0.75rem" }}>
            <span className="muted">
              Index: <code>{res.index_version_id}</code>
            </span>
            <span className="muted">
              As-of: <code>{res.as_of ?? "all versions"}</code>
            </span>
            <span className="muted">Hits: {res.hits.length}</span>
            {res.degraded.length > 0 && (
              <span className="badge badge-warn">
                Degraded: {res.degraded.join(", ")}
              </span>
            )}
          </div>
          {res.hits.map((hit, idx) => (
            <div
              key={`${hit.provision_id}-${idx}`}
              style={{
                padding: "0.75rem 0",
                borderTop: "1px solid var(--border)",
              }}
            >
              <div className="row" style={{ justifyContent: "space-between" }}>
                <Link
                  href={`/provisions/${encodeURIComponent(hit.provision_id)}`}
                >
                  <strong>
                    {hit.rank}. {hit.label}
                  </strong>
                </Link>
                <div className="row">
                  <span className="muted">
                    {hit.valid_from} → {hit.valid_to ?? "open"}
                  </span>
                  {Object.keys(hit.sources).map((s) => (
                    <span key={s} className="badge">
                      {s}
                    </span>
                  ))}
                  <span className="muted">score {hit.score.toFixed(4)}</span>
                </div>
              </div>
              <p className="muted pre-wrap" style={{ margin: "0.35rem 0 0" }}>
                {hit.text.length > 600 ? `${hit.text.slice(0, 600)}…` : hit.text}
              </p>
              {hit.not_yet_in_force.length > 0 && (
                <p style={{ color: "var(--warn)", margin: "0.35rem 0 0" }}>
                  Not yet in force on this date:{" "}
                  {hit.not_yet_in_force.map((p) => `${p.path} (from ${p.effective_from})`).join(", ")}
                </p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
