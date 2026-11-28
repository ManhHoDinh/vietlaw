"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface ProvisionNode {
  id: string;
  provision_type: string;
  provision_number: string | null;
  path: string;
  heading: string | null;
}

interface VersionSummary {
  id: string;
  valid_from: string;
  valid_to: string | null;
  status: string;
}

interface DocumentDetail {
  id: string;
  legal_work_id: string | null;
  document_number: string | null;
  title: string;
  document_type: string;
  status: string;
  promulgation_date: string | null;
  effective_date: string | null;
  source_id: string;
  source_url: string | null;
  needs_review: boolean;
  content_hash: string;
  versions: VersionSummary[];
  issues: string[];
  effective_evidence: { snippet?: string; location?: string } | null;
}

export default function DocumentDetailPage() {
  const params = useParams<{ id: string }>();
  const docId = decodeURIComponent(params.id);
  const [doc, setDoc] = useState<DocumentDetail | null>(null);
  const [versionId, setVersionId] = useState<string | null>(null);
  const [outline, setOutline] = useState<ProvisionNode[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<DocumentDetail>(`/documents/${encodeURIComponent(docId)}`)
      .then((d) => {
        setDoc(d);
        const active = d.versions.find((v) => v.status === "active") ?? d.versions.at(-1);
        setVersionId(active?.id ?? null);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [docId]);

  useEffect(() => {
    if (!versionId) return;
    setOutline(null);
    apiGet<ProvisionNode[]>(`/versions/${encodeURIComponent(versionId)}/provisions`)
      .then(setOutline)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [versionId]);

  if (error) return <div className="card">{error}</div>;
  if (!doc) return <div className="card muted">Loading document...</div>;

  return (
    <div>
      <Link href="/documents" className="muted">
        ← All documents
      </Link>
      <div className="card" style={{ marginTop: "0.75rem" }}>
        <h1>{doc.title}</h1>
        <div className="row muted">
          <span>
            Number: <code>{doc.document_number ?? "—"}</code>
          </span>
          <span>
            Work: <code>{doc.legal_work_id ?? "—"}</code>
          </span>
          <span>Promulgated: {doc.promulgation_date ?? "—"}</span>
          <span>Effective: {doc.effective_date ?? "—"}</span>
          <span className="badge">{doc.status}</span>
          {doc.needs_review && <span className="badge badge-warn">needs review</span>}
          {doc.source_url && (
            <a href={doc.source_url} target="_blank" rel="noreferrer">
              Official Source
            </a>
          )}
        </div>
        {doc.effective_evidence?.snippet && (
          <p className="muted">
            Effective-date evidence ({doc.effective_evidence.location ?? "text"}): “
            {doc.effective_evidence.snippet}”
          </p>
        )}
        {doc.issues.length > 0 && (
          <ul>
            {doc.issues.map((issue, i) => (
              <li key={i} style={{ color: "var(--warn)" }}>
                {issue}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="card">
        <h2>Versions of this work ({doc.versions.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Version</th>
              <th>Valid from</th>
              <th>Valid to</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {doc.versions.map((v) => (
              <tr key={v.id}>
                <td>
                  <button
                    type="button"
                    className={v.id === versionId ? "" : "btn-secondary"}
                    onClick={() => setVersionId(v.id)}
                  >
                    {v.id}
                  </button>
                </td>
                <td>{v.valid_from}</td>
                <td>{v.valid_to ?? "open"}</td>
                <td>
                  <span className="badge">{v.status}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {versionId && (
        <div className="card">
          <h2>
            Outline of <code>{versionId}</code>
            {outline && ` (${outline.length})`}
          </h2>
          {!outline ? (
            <p className="muted">Loading outline...</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Path</th>
                  <th>Type</th>
                  <th>Heading</th>
                </tr>
              </thead>
              <tbody>
                {outline.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <Link href={`/provisions/${encodeURIComponent(p.id)}`}>
                        <code>{p.path}</code>
                      </Link>
                    </td>
                    <td>{p.provision_type}</td>
                    <td>{p.heading ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
