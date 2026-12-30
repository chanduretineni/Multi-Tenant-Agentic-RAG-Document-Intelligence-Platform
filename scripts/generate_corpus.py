"""Generate the deterministic demo corpus (committed PDFs + manifest).

Usage: python scripts/generate_corpus.py [--check]
  --check  regenerate into a temp dir and exit non-zero if any per-file SHA-256 differs from
           data/demo/manifest.json (or a committed file differs from its manifest entry).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pymupdf

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.corpus import acme, globex  # noqa: E402
from scripts.corpus.render import DocSpec, build_pdf  # noqa: E402

DEMO_DIR = REPO_ROOT / "data" / "demo"
MANIFEST_PATH = DEMO_DIR / "manifest.json"
DEMO_REL = "data/demo"  # manifest paths are repo-relative POSIX paths on every platform
EXPECTED_PAGES = {
    "acme-information-security-policy": 6,
    "acme-employee-handbook": 8,
    "acme-compensation-and-disciplinary-policy": 5,
    "acme-vendor-msa-northwind": 7,
    "acme-data-retention-and-privacy-policy": 4,
    "globex-information-security-policy": 6,
    "globex-employee-handbook": 7,
    "globex-compensation-and-disciplinary-policy": 5,
    "globex-supplier-agreement-initech": 8,
    "globex-data-retention-and-privacy-policy": 4,
}


def _page_texts(data: bytes) -> list[str]:
    doc: Any = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    try:
        return [str(page.get_text()) for page in doc]
    finally:
        doc.close()


def generate(out_dir: Path) -> dict[str, Any]:
    """Write all PDFs under ``out_dir/<tenant>/`` and return the manifest dict."""
    documents: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    specs: list[DocSpec] = [*acme.DOCS, *globex.DOCS]
    for spec in specs:
        data = build_pdf(spec)
        texts = _page_texts(data)
        if len(texts) != len(spec.sections) or len(texts) != EXPECTED_PAGES[spec.slug]:
            raise SystemExit(
                f"{spec.slug}: rendered {len(texts)} pages for {len(spec.sections)} sections "
                f"(expected {EXPECTED_PAGES[spec.slug]})"
            )
        for index, section in enumerate(spec.sections):
            for fact in section.facts:
                if fact.anchor not in texts[index]:
                    raise SystemExit(f"{spec.slug} p{index + 1}: anchor not found: {fact.anchor!r}")
                facts.append(
                    {
                        "fact_id": f"{spec.tenant_id}.{fact.fact_id}",
                        "tenant_id": spec.tenant_id,
                        "slug": spec.slug,
                        "page": index + 1,
                        "anchor": fact.anchor,
                    }
                )
        target = out_dir / spec.tenant_id / spec.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        documents.append(
            {
                "tenant_id": spec.tenant_id,
                "slug": spec.slug,
                "title": spec.title,
                "filename": spec.filename,
                "path": f"{DEMO_REL}/{spec.tenant_id}/{spec.filename}",
                "allowed_roles": list(spec.allowed_roles),
                "page_count": len(texts),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    manifest = {"documents": documents, "facts": facts}
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    return manifest


def check() -> int:
    if not MANIFEST_PATH.exists():
        print(f"missing {MANIFEST_PATH}", file=sys.stderr)
        return 1
    committed = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        fresh = generate(Path(tmp))
    fresh_by_slug = {d["slug"]: d for d in fresh["documents"]}
    committed_by_slug = {d["slug"]: d for d in committed["documents"]}
    if fresh_by_slug.keys() != committed_by_slug.keys():
        problems.append("document set differs from manifest")
    for slug, entry in committed_by_slug.items():
        if slug in fresh_by_slug and fresh_by_slug[slug]["sha256"] != entry["sha256"]:
            problems.append(f"{slug}: regenerated sha256 differs from manifest")
        path = REPO_ROOT / entry["path"]
        if not path.exists():
            problems.append(f"{slug}: missing committed file {entry['path']}")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            problems.append(f"{slug}: committed file differs from manifest sha256")
    if fresh != committed:
        problems.append("regenerated manifest differs from data/demo/manifest.json")
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if not problems:
        print(f"OK {len(committed['documents'])} documents match the manifest")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        return check()
    manifest = generate(DEMO_DIR)
    print(f"wrote {len(manifest['documents'])} PDFs and {MANIFEST_PATH.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
