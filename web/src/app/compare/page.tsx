"use client";

import { useState } from "react";
import { apiGet } from "@/lib/api";

interface DiffSegment {
  op: "unchanged" | "added" | "removed" | "modified";
  old?: string;
  new?: string;
  text?: string;
}

interface ProvisionDiff {
  status: string;
  old_id: string | null;
  new_id: string | null;
  old_heading: string | null;
  new_heading: string | null;
  segments: DiffSegment[];
  classifications: { category: string; triggers: string[] }[];
  caveat?: string;
}

interface VersionResolution {
  work_id: string;
  as_of: string;
  status: string;
  version: { id: string; valid_from: string; valid_to: string | null } | null;
  uncertainties: string[];
  related: { relation: string; work_id: string; applied_version_id: string | null }[];
}

export default function ComparePage() {
  const [oldId, setOldId] = useState("ver:10-2012-qh13:2013-05-01#dieu-111");
  const [newId, setNewId] = useState("ver:45-2019-qh14:2021-01-01#dieu-113");
  const [diff, setDiff] = useState<ProvisionDiff | null>(null);
  const [work, setWork] = useState("45/2019/QH14");
  const [asOf, setAsOf] = useState("2020-06-01");
  const [resolution, setResolution] = useState<VersionResolution | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function onCompare(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const data = await apiGet<ProvisionDiff>(
        `/compare/provisions?old=${encodeURIComponent(oldId)}&new=${encodeURIComponent(newId)}`
      );
      setDiff(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function onResolve(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const data = await apiGet<VersionResolution>(
        `/versions/resolve?work=${encodeURIComponent(work)}&as_of=${encodeURIComponent(asOf)}`
      );
      setResolution(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <div>
      <h1>Version Resolution & Comparison</h1>
      {error && (
        <div className="card" style={{ borderColor: "var(--err)" }}>
          {error}
        </div>
      )}

      <form className="card" onSubmit={onResolve}>
        <h2>Resolve Applicable Version (As-Of Date)</h2>
        <div className="row">
          <input
            value={work}
            onChange={(e) => setWork(e.target.value)}
            placeholder="45/2019/QH14"
          />
          <input
            type="date"
            value={asOf}
            onChange={(e) => setAsOf(e.target.value)}
          />
          <button type="submit">Resolve Version</button>
        </div>
        {resolution && (
          <div style={{ marginTop: "0.75rem" }}>
            <span className="badge">{resolution.status}</span>{" "}
            {resolution.version && (
              <code>{resolution.version.id}</code>
            )}
            {resolution.related.length > 0 && (
              <ul>
                {resolution.related.map((r, i) => (
                  <li key={i}>
                    {r.relation}: <code>{r.work_id}</code> (applied:{" "}
                    <code>{r.applied_version_id ?? "none"}</code>)
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </form>

      <form className="card" onSubmit={onCompare}>
        <h2>Compare Two Provisions</h2>
        <div className="grid-2">
          <div>
            <label className="muted">Old Provision ID</label>
            <input
              style={{ width: "100%" }}
              value={oldId}
              onChange={(e) => setOldId(e.target.value)}
            />
          </div>
          <div>
            <label className="muted">New Provision ID</label>
            <input
              style={{ width: "100%" }}
              value={newId}
              onChange={(e) => setNewId(e.target.value)}
            />
          </div>
        </div>
        <button type="submit" style={{ marginTop: "0.75rem" }}>
          Compare Provisions
        </button>
      </form>

      {diff && (
        <div className="card">
          <div className="row">
            <span className="badge">{diff.status}</span>
            {diff.classifications?.map((c, i) => (
              <span key={i} className="badge badge-warn">
                {c.category}
              </span>
            ))}
          </div>
          {diff.caveat && <p className="muted">{diff.caveat}</p>}
          <div
            className="pre-wrap"
            style={{
              background: "var(--surface-muted)",
              padding: "1rem",
              borderRadius: "6px",
              marginTop: "0.75rem",
            }}
          >
            {diff.segments?.map((seg, i) => {
              if (seg.op === "unchanged") {
                return <span key={i}>{seg.text ?? seg.old} </span>;
              }
              if (seg.op === "removed") {
                return (
                  <span key={i} className="diff-removed">
                    {seg.old}{" "}
                  </span>
                );
              }
              if (seg.op === "added") {
                return (
                  <span key={i} className="diff-added">
                    {seg.new}{" "}
                  </span>
                );
              }
              return (
                <span key={i}>
                  <span className="diff-removed">{seg.old}</span>{" "}
                  <span className="diff-added">{seg.new}</span>{" "}
                </span>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
