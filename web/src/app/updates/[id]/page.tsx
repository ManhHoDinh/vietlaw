"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";

interface UpdateDetail {
  id: string;
  source_id: string;
  status: string;
  change_kind: string | null;
  discovered_document_id: string | null;
  proposed_version_id: string | null;
  diff: Record<string, unknown> | null;
  impact_report: Record<string, unknown> | null;
  validation_report: {
    passed?: boolean;
    gates?: { name: string; status: string; detail: string }[];
  } | null;
  audit: { at: string; actor: string; action: string; details: unknown }[];
}

export default function UpdateDetailPage() {
  const params = useParams<{ id: string }>();
  const [job, setJob] = useState<UpdateDetail | null>(null);
  const [token, setToken] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  function load() {
    apiGet<UpdateDetail>(`/updates/${params.id}`)
      .then(setJob)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }

  useEffect(() => {
    load();
  }, [params.id]);

  async function decide(action: "approve" | "reject" | "rollback") {
    setError(null);
    try {
      const updated = await apiPost<UpdateDetail>(
        `/admin/updates/${params.id}/${action}`,
        { note: note || null },
        token
      );
      setJob(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  if (!job && !error) return <div className="card muted">Loading proposal...</div>;

  return (
    <div>
      <Link href="/updates" className="muted">
        ← All update jobs
      </Link>
      {error && (
        <div className="card" style={{ borderColor: "var(--err)", marginTop: "0.75rem" }}>
          {error}
        </div>
      )}
      {job && (
        <>
          <div className="card" style={{ marginTop: "0.75rem" }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <div>
                <h1 style={{ margin: 0 }}>Proposal {job.id.slice(0, 8)}</h1>
                <span className="badge">{job.status}</span>{" "}
                <span className="muted">{job.change_kind}</span>
              </div>
              <div className="row">
                <input
                  type="password"
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="Admin Token"
                />
                <input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="Reviewer note"
                />
                <button type="button" onClick={() => decide("approve")}>
                  Approve
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => decide("reject")}
                >
                  Reject
                </button>
                <button
                  type="button"
                  className="btn-danger"
                  onClick={() => decide("rollback")}
                >
                  Rollback
                </button>
              </div>
            </div>
          </div>

          {job.validation_report?.gates && (
            <div className="card">
              <h2>Release Gates</h2>
              <table>
                <thead>
                  <tr>
                    <th>Gate</th>
                    <th>Status</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {job.validation_report.gates.map((g, i) => (
                    <tr key={i}>
                      <td>{g.name}</td>
                      <td>
                        <span
                          className={`badge ${
                            g.status === "passed"
                              ? "badge-ok"
                              : g.status === "failed"
                                ? "badge-err"
                                : "badge-warn"
                          }`}
                        >
                          {g.status}
                        </span>
                      </td>
                      <td>{g.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="grid-2">
            <div className="card">
              <h2>Impact Report</h2>
              <pre style={{ overflow: "auto", maxHeight: "320px" }}>
                {JSON.stringify(job.impact_report, null, 2)}
              </pre>
            </div>
            <div className="card">
              <h2>Audit Trail</h2>
              <ul>
                {job.audit.map((a, i) => (
                  <li key={i}>
                    <strong>{a.action}</strong> by {a.actor} ({a.at})
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
