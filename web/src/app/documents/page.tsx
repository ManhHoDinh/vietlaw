"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface DocSummary {
  id: string;
  legal_work_id: string;
  document_number: string;
  title: string;
  document_type: string;
  promulgation_date: string | null;
  effective_date: string | null;
  status: string;
}

export default function DocumentsPage() {
  const [docs, setDocs] = useState<DocSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<DocSummary[]>("/documents")
      .then(setDocs)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  return (
    <div>
      <h1>Legal Documents</h1>
      {error && <div className="card">{error}</div>}
      <div className="card">
        <table>
          <thead>
            <tr>
              <th>Number</th>
              <th>Title</th>
              <th>Type</th>
              <th>Effective</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id}>
                <td>
                  <Link href={`/documents/${encodeURIComponent(d.id)}`}>
                    <code>{d.document_number}</code>
                  </Link>
                </td>
                <td>{d.title}</td>
                <td>{d.document_type}</td>
                <td>{d.effective_date ?? "—"}</td>
                <td>
                  <span className="badge">{d.status}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
