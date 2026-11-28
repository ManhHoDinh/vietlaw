"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface ProvisionDetail {
  id: string;
  legal_version_id: string;
  provision_type: string;
  provision_number: string;
  path: string;
  heading: string | null;
  exact_text: string;
  valid_from: string | null;
  valid_to: string | null;
  parent_provision_id: string | null;
}

export default function ProvisionDetailPage() {
  const params = useParams<{ id: string }>();
  const provId = decodeURIComponent(params.id);
  const [prov, setProv] = useState<ProvisionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<ProvisionDetail>(`/provisions/${encodeURIComponent(provId)}`)
      .then(setProv)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [provId]);

  if (error) return <div className="card">{error}</div>;
  if (!prov) return <div className="card muted">Loading provision...</div>;

  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <code>{prov.id}</code>
          <Link
            href={`/compare?provision=${encodeURIComponent(prov.id)}`}
            className="btn btn-secondary"
          >
            Find Counterpart / Compare →
          </Link>
        </div>
        <h1 style={{ marginTop: "0.5rem" }}>
          {prov.heading || prov.path}
        </h1>
        <div className="row muted" style={{ marginBottom: "1rem" }}>
          <span>Version: {prov.legal_version_id}</span>
          <span>Effective from: {prov.valid_from ?? "—"}</span>
          <span>Effective to: {prov.valid_to ?? "present"}</span>
        </div>
        <div
          className="pre-wrap"
          style={{
            background: "var(--surface-muted)",
            padding: "1rem",
            borderRadius: "6px",
          }}
        >
          {prov.exact_text}
        </div>
      </div>
    </div>
  );
}
