"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface ProvisionNode {
  id: string;
  provision_type: string;
  provision_number: string;
  path: string;
  heading: string | null;
}

interface DocumentDetail {
  id: string;
  legal_work_id: string;
  document_number: string;
  title: string;
  document_type: string;
  issuing_authority: string | null;
  promulgation_date: string | null;
  effective_date: string | null;
  source_url: string | null;
  status: string;
  provisions: ProvisionNode[];
}

export default function DocumentDetailPage() {
  const params = useParams<{ id: string }>();
  const docId = decodeURIComponent(params.id);
  const [doc, setDoc] = useState<DocumentDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<DocumentDetail>(`/documents/${encodeURIComponent(docId)}`)
      .then(setDoc)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [docId]);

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
            Number: <code>{doc.document_number}</code>
          </span>
          <span>
            Work: <code>{doc.legal_work_id}</code>
          </span>
          <span>Effective: {doc.effective_date ?? "—"}</span>
          <span>Status: {doc.status}</span>
          {doc.source_url && (
            <a href={doc.source_url} target="_blank" rel="noreferrer">
              Official Source
            </a>
          )}
        </div>
      </div>

      <div className="card">
        <h2>Provisions ({doc.provisions.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Path</th>
              <th>Type</th>
              <th>Heading</th>
            </tr>
          </thead>
          <tbody>
            {doc.provisions.slice(0, 300).map((p) => (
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
      </div>
    </div>
  );
}
