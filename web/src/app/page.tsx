"use client";

import Link from "next/link";
import { useState } from "react";
import { apiPost } from "@/lib/api";

interface LegalBasisItem {
  document_id: string;
  version_id: string;
  provision_id: string;
  citation: string;
  role: string;
  source_url: string | null;
  evidence_text: string;
}

interface LegalAnswer {
  status: string;
  conclusion: string;
  applicable_date: string | null;
  legal_basis: LegalBasisItem[];
  analysis: string;
  assumptions: string[];
  uncertainties: string[];
  conflicts: string[];
  needs_professional_review: boolean;
}

interface ClaimAssessment {
  statement: string;
  support: "confirmed" | "inferred";
  basis: number[];
}

interface EvidenceAssessment {
  status: "confirmed" | "inferred" | "conflicting" | "unknown";
  claims: ClaimAssessment[];
  conflicts: string[];
  assumptions: string[];
  reason: string;
}

interface VerificationIssue {
  code: string;
  message: string;
  basis_index: number | null;
}

interface ChatResponse {
  run_id: string;
  status: string;
  answer: LegalAnswer;
  evidence: EvidenceAssessment;
  verification_issues: VerificationIssue[];
  duration_ms: number | null;
}

const EVIDENCE_BADGE: Record<EvidenceAssessment["status"], string> = {
  confirmed: "badge-ok",
  inferred: "badge-warn",
  conflicting: "badge-err",
  unknown: "badge-warn",
};

const EXAMPLES = [
  "Người lao động làm việc đủ một năm được nghỉ phép bao nhiêu ngày?",
  "Vào năm 2019, người lao động làm việc đủ 12 tháng được nghỉ hằng năm bao nhiêu ngày?",
  "Điều 113 Bộ luật Lao động 2019 thay đổi thế nào so với Bộ luật Lao động 2012?",
];

export default function ChatPage() {
  const [question, setQuestion] = useState(EXAMPLES[0]);
  const [asOf, setAsOf] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<ChatResponse | null>(null);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const data = await apiPost<ChatResponse>("/chat", {
        question,
        as_of: asOf || null,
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
      <h1>Legal Research Agent</h1>
      <form className="card" onSubmit={onSubmit}>
        <label className="muted" htmlFor="q">
          Question (Vietnamese)
        </label>
        <textarea
          id="q"
          rows={3}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Nhập câu hỏi pháp luật..."
        />
        <div className="row" style={{ marginTop: "0.75rem" }}>
          <label className="muted">
            As-of date:{" "}
            <input
              type="date"
              value={asOf}
              onChange={(e) => setAsOf(e.target.value)}
            />
          </label>
          <button type="submit" disabled={loading || !question.trim()}>
            {loading ? "Researching..." : "Ask Agent"}
          </button>
          {EXAMPLES.map((ex, idx) => (
            <button
              key={idx}
              type="button"
              className="btn-secondary"
              onClick={() => setQuestion(ex)}
            >
              Example {idx + 1}
            </button>
          ))}
        </div>
      </form>

      {error && (
        <div className="card" style={{ borderColor: "var(--err)" }}>
          <strong>Error:</strong> {error}
        </div>
      )}

      {res && (
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div className="row">
              <span
                className={`badge ${
                  res.status === "answered"
                    ? "badge-ok"
                    : res.status === "abstained"
                      ? "badge-warn"
                      : "badge-err"
                }`}
              >
                {res.status}
              </span>
              <span
                className={`badge ${EVIDENCE_BADGE[res.evidence.status]}`}
                title={res.evidence.reason}
              >
                {res.evidence.status.toUpperCase()}
              </span>
              {res.answer.applicable_date && (
                <span className="muted">
                  Applicable date: <code>{res.answer.applicable_date}</code>
                </span>
              )}
              {res.duration_ms !== null && (
                <span className="muted">{Math.round(res.duration_ms)} ms</span>
              )}
            </div>
            <Link href={`/runs/${res.run_id}`}>Inspect Agent Trace →</Link>
          </div>

          <h2 style={{ marginTop: "0.85rem" }}>Conclusion</h2>
          <p className="pre-wrap">{res.answer.conclusion}</p>

          {res.evidence.claims.length > 0 && (
            <>
              <h3>Key Points</h3>
              <ul>
                {res.evidence.claims.map((c, i) => (
                  <li key={`k-${i}`}>
                    {c.statement}{" "}
                    <span
                      className={`badge ${c.support === "confirmed" ? "badge-ok" : "badge-warn"}`}
                    >
                      {c.support === "confirmed" ? "fact" : "interpretation"}
                    </span>{" "}
                    <span className="muted">
                      basis {c.basis.map((b) => `[${b}]`).join(" ")}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          )}

          {res.answer.analysis && (
            <>
              <h3>Analysis</h3>
              <p className="pre-wrap">{res.answer.analysis}</p>
            </>
          )}

          <h3>Legal Basis ({res.answer.legal_basis.length})</h3>
          {res.answer.legal_basis.length === 0 ? (
            <p className="muted">No citations returned.</p>
          ) : (
            res.answer.legal_basis.map((b, i) => (
              <div
                key={i}
                style={{
                  borderLeft: "3px solid var(--accent)",
                  paddingLeft: "0.75rem",
                  marginBottom: "0.75rem",
                }}
              >
                <div className="row">
                  <strong>{b.citation}</strong>
                  <span className="badge">{b.role}</span>
                  <Link href={`/provisions/${encodeURIComponent(b.provision_id)}`}>
                    <code>{b.provision_id}</code>
                  </Link>
                  {b.source_url && (
                    <a href={b.source_url} target="_blank" rel="noreferrer">
                      Source
                    </a>
                  )}
                </div>
                <p className="muted pre-wrap" style={{ margin: "0.35rem 0 0" }}>
                  {b.evidence_text}
                </p>
              </div>
            ))
          )}

          {(res.answer.uncertainties.length > 0 ||
            res.answer.conflicts.length > 0 ||
            res.answer.assumptions.length > 0 ||
            res.verification_issues.length > 0) && (
            <div style={{ marginTop: "1rem" }}>
              <h3>Assumptions, Uncertainties, Conflicts & Verifier Notes</h3>
              <ul>
                {res.answer.assumptions.map((a, i) => (
                  <li key={`a-${i}`}>Assumption: {a}</li>
                ))}
                {res.answer.uncertainties.map((u, i) => (
                  <li key={`u-${i}`}>{u}</li>
                ))}
                {res.answer.conflicts.map((c, i) => (
                  <li key={`c-${i}`} style={{ color: "var(--err)" }}>
                    Conflict: {c}
                  </li>
                ))}
                {res.verification_issues.map((iss, i) => (
                  <li key={`i-${i}`} style={{ color: "var(--warn)" }}>
                    Verifier [{iss.code}]: {iss.message}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
