"""Command-line entry point: ``vietlaw sources init``, ``vietlaw ingest url|file``, ``vietlaw seed``."""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from vietlaw.config import get_settings
from vietlaw.db.session import session_scope
from vietlaw.ingest.extract import media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestResult, RawInput, RawPart
from vietlaw.logs import configure_logging
from vietlaw.sources import congbao
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

CLI_ACTOR = "cli"


def _service_run(raw: RawInput) -> IngestResult:
    settings = get_settings()
    with session_scope() as session:
        ensure_default_sources(session)
        return IngestionService(session, RawStore(settings.raw_store_dir)).ingest(raw, actor=CLI_ACTOR)


def fetch_congbao(url: str, client: congbao.CongBaoClient) -> RawInput:
    page = client.document_page(url)
    files = page.best_files()
    if not files:
        raise SystemExit(f"no parseable file (DOCX/PDF) on {url}")
    parts: list[RawPart] = []
    for file in files:
        if file.media_type is None:  # best_files() only returns parseable formats; be defensive anyway
            continue
        resource = client.download(file)
        parts.append(RawPart(resource.content, file.media_type, file.filename, file.url))
    return RawInput(congbao.SOURCE_ID, parts, source_url=page.url, hints=page.hints)


def _print(result: IngestResult) -> None:
    print(
        json.dumps(
            {
                "outcome": result.outcome.value,
                "document_id": result.document_id,
                "work_id": result.legal_work_id,
                "version_id": result.version_id,
                "provisions": result.provisions,
                "relationships": result.relationships,
                "citations": result.citations,
                "closed_versions": result.closed_versions,
                "issues": result.issues,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def main(argv: list[str] | None = None) -> int:
    # Vietnamese output must not depend on the console code page (Windows defaults to cp1252).
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    parser = argparse.ArgumentParser(prog="vietlaw")
    commands = parser.add_subparsers(dest="command", required=True)

    sources = commands.add_parser("sources", help="manage legal sources")
    sources.add_argument("action", choices=["init"])

    ingest = commands.add_parser("ingest", help="ingest one document")
    kind = ingest.add_subparsers(dest="kind", required=True)
    from_url = kind.add_parser("url", help="a congbao.chinhphu.vn document page")
    from_url.add_argument("url")
    from_file = kind.add_parser("file", help="a local PDF/DOCX/HTML/TXT file")
    from_file.add_argument("path", type=Path)
    from_file.add_argument("--source", default=MANUAL_SOURCE_ID)
    from_file.add_argument("--url", default=None, help="where the file came from, for provenance")

    seed = commands.add_parser("seed", help="ingest the seed corpus")
    seed.add_argument("--file", type=Path, default=Path("data/seed/congbao_seed.json"))

    args = parser.parse_args(argv)
    if args.command == "sources":
        with session_scope() as session:
            print("registered:", ensure_default_sources(session) or "nothing new")
        return 0
    if args.command == "ingest" and args.kind == "url":
        with congbao.CongBaoClient() as client:
            _print(_service_run(fetch_congbao(args.url, client)))
        return 0
    if args.command == "ingest" and args.kind == "file":
        path: Path = args.path
        part = RawPart(path.read_bytes(), media_type_for(path.name), path.name, args.url)
        _print(_service_run(RawInput(args.source, [part], source_url=args.url)))
        return 0
    if args.command == "seed":
        spec = json.loads(args.file.read_text(encoding="utf-8"))
        failures = 0
        with congbao.CongBaoClient() as client:
            for item in spec["documents"]:
                result = _service_run(fetch_congbao(item["url"], client))
                _print(result)
                failures += result.outcome.value in {"conflict"}
        return 1 if failures else 0
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
