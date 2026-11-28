"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

interface VersionOut {
  id: string;
  work_id: string;
  valid_from: string;
  valid_to: string | null;
  status: string;
}

interface ProvisionRef {
  provision_id: string;
  citation: string;
  path: string;
  heading: string | null;
  version_id: string;
  valid_from: string;
  valid_to: string | null;
}

interface Pairing {
  method: string;
  score: number;
  margin: number;
  needs_review: boolean;
}

interface Segment {
  kind: "unchanged" | "added" | "removed" | "modified";
  old: string;
  new: string;
}

interface ProvisionComparison {
  status: string;
  old: (ProvisionRef & { text: string }) | null;
  new: (ProvisionRef & { text: string }) | null;
  pairing: Pairing | null;
  similarity: number | null;
  segments: Segment[];
  classification: { signals: { category: string; basis: string }[]; needs_review: boolean; note: string };
}

interface Counterpart {
  source: ProvisionRef;
  direction: string;
  target_version: VersionOut | null;
  match: ProvisionRef | null;
  pairing: Pairing | null;
  alternatives: { provision: ProvisionRef; score: number }[];
}

interface VersionResolution {
  work_id: string;
  title: string;
  as_of: string;
  status: string;
  version: VersionOut | null;
  explanation: string;
  evidence: { kind: string; text: string; location: string | null; date: string | null }[];
  uncertainties: string[];
  related: {
    relation: string;
    work_id: string;
    title: string | null;
    relationship: string;
    effective_date: string | null;
    version_in_force: VersionOut | null;
  }[];
}

function DiffView({ segments }: { segments: Segment[] }) {
  return (
    <div
      className="pre-wrap"
      style={{ background: "var(--surface-muted)", padding: "1rem", borderRadius: "6px", marginTop: "0.75rem" }}
    >
      {segments.map((seg, i) => {
        if (seg.kind === "unchanged") return <span key={i}>{seg.old} </span>;
        if (seg.kind === "removed")
          return (
            <span key={i} className="diff-removed">
              {seg.old}{" "}
            </span>
          );
        if (seg.kind === "added")
          return (
            <span key={i} className="diff-added">
              {seg.new}{" "}
            </span>
          );
        return (
          <span key={i}>
            <span className="diff-removed">{seg.old}</span> <span className="diff-added">{seg.new}</span>{" "}
          </span>
        );
      })}
    </div>
  );
}

function CompareInner() {
  const params = useSearchParams();
  const [oldId, setOldId] = useState("ver:10-2012-qh13:2013-05-01#dieu-111");
  const [newId, setNewId] = useState("ver:45-2019-qh14:2021-01-01#dieu-113");
  const [diff, setDiff] = useState<ProvisionComparison | null>(null);
  const [counterpart, setCounterpart] = useState<Counterpart | null>(null);
  const [work, setWork] = useState("45/2019/QH14");
  const [asOf, setAsOf] = useState("2020-06-01");
  const [resolution, setResolution] = useState<VersionResolution | null>(null);
  const [error, setError] = useState<string | null>(null);

  const compare = useCallback(async (older: string, newer: string) => {
    setError(null);
    try {
      setDiff(
        await apiGet<ProvisionComparison>(
          `/compare/provisions?old=${encodeURIComponent(older)}&new=${encodeURIComponent(newer)}`
        )
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  // Opened from a provision page: find its counterpart in the previous version and compare the two.
  useEffect(() => {
    const provision = params.get("provision");
    if (!provision) return;
    apiGet<Counterpart>(`/compare/counterpart?provision_id=${encodeURIComponent(provision)}&direction=previous`)
      .then((c) => {
        setCounterpart(c);
        setNewId(provision);
        if (c.match) {
          setOldId(c.match.provision_id);
          void compare(c.match.provision_id, provision);
        }
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [params, compare]);

  async function onResolve(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      setResolution(
        await apiGet<VersionResolution>(
          `/versions/resolve?work=${encodeURIComponent(work)}&as_of=${encodeURIComponent(asOf)}`
        )
      );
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
          <input value={work} onChange={(e) => setWork(e.target.value)} placeholder="45/2019/QH14" />
          <input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
          <button type="submit">Resolve Version</button>
        </div>
        {resolution && (
          <div style={{ marginTop: "0.75rem" }}>
            <div className="row">
              <strong>{resolution.title}</strong>
              <span className="badge">{resolution.status}</span>
              {resolution.version && <code>{resolution.version.id}</code>}
            </div>
            <p>{resolution.explanation}</p>
            {resolution.evidence.length > 0 && (
              <ul className="muted">
                {resolution.evidence.map((ev, i) => (
                  <li key={i}>
                    {ev.kind}
                    {ev.date && ` (${ev.date})`}: “{ev.text}”
                  </li>
                ))}
              </ul>
            )}
            {resolution.related.length > 0 && (
              <ul>
                {resolution.related.map((r, i) => (
                  <li key={i}>
                    {r.relation} ({r.relationship}
                    {r.effective_date && `, ${r.effective_date}`}): {r.title ?? r.work_id} — in force:{" "}
                    <code>{r.version_in_force?.id ?? "none"}</code>
                  </li>
                ))}
              </ul>
            )}
            {resolution.uncertainties.map((u, i) => (
              <p key={i} style={{ color: "var(--warn)" }}>
                {u}
              </p>
            ))}
          </div>
        )}
      </form>

      {counterpart && (
        <div className="card">
          <h2>Counterpart in the previous version</h2>
          <p>
            <code>{counterpart.source.provision_id}</code> → {" "}
            {counterpart.match ? (
              <Link href={`/provisions/${encodeURIComponent(counterpart.match.provision_id)}`}>
                <code>{counterpart.match.provision_id}</code>
              </Link>
            ) : (
              <span className="muted">no counterpart found</span>
            )}
            {counterpart.pairing && (
              <span className="muted">
                {" "}
                ({counterpart.pairing.method}, score {counterpart.pairing.score.toFixed(2)}
                {counterpart.pairing.needs_review && ", needs review"})
              </span>
            )}
          </p>
        </div>
      )}

      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault();
          void compare(oldId, newId);
        }}
      >
        <h2>Compare Two Provisions</h2>
        <div className="grid-2">
          <div>
            <label className="muted">Old Provision ID</label>
            <input style={{ width: "100%" }} value={oldId} onChange={(e) => setOldId(e.target.value)} />
          </div>
          <div>
            <label className="muted">New Provision ID</label>
            <input style={{ width: "100%" }} value={newId} onChange={(e) => setNewId(e.target.value)} />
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
            {diff.similarity !== null && <span className="muted">similarity {diff.similarity.toFixed(2)}</span>}
            {diff.classification.signals.map((s, i) => (
              <span key={i} className="badge badge-warn" title={s.basis}>
                {s.category}
              </span>
            ))}
          </div>
          {diff.old && diff.new && (
            <p className="muted">
              {diff.old.citation} ({diff.old.valid_from} → {diff.old.valid_to ?? "open"}) vs {diff.new.citation} (
              {diff.new.valid_from} → {diff.new.valid_to ?? "open"})
            </p>
          )}
          <p className="muted">{diff.classification.note}</p>
          <DiffView segments={diff.segments} />
        </div>
      )}
    </div>
  );
}

export default function ComparePage() {
  // useSearchParams needs a Suspense boundary for static rendering.
  return (
    <Suspense fallback={<div className="card muted">Loading...</div>}>
      <CompareInner />
    </Suspense>
  );
}
