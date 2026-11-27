import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "VietLaw Agent — Vietnamese Temporal Legal Research",
  description:
    "Evidence-grounded Vietnamese legal research with temporal version resolution and auditable updates.",
};

const NAV_LINKS = [
  { href: "/", label: "Chat" },
  { href: "/search", label: "Search" },
  { href: "/documents", label: "Documents" },
  { href: "/compare", label: "Compare" },
  { href: "/sources", label: "Sources" },
  { href: "/updates", label: "Updates" },
  { href: "/runs", label: "Agent Traces" },
  { href: "/eval", label: "Evaluation" },
];

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="vi">
      <body>
        <div className="shell">
          <header className="topbar">
            <Link href="/" className="brand">
              VietLaw Agent <span>Temporal Legal RAG</span>
            </Link>
            <nav className="nav">
              {NAV_LINKS.map((item) => (
                <Link key={item.href} href={item.href}>
                  {item.label}
                </Link>
              ))}
            </nav>
          </header>
          <div className="disclaimer">
            Legal research tool — not legal advice. Every answer cites stored provisions and discloses applicable dates and uncertainty.
          </div>
          <main className="container">{children}</main>
        </div>
      </body>
    </html>
  );
}
