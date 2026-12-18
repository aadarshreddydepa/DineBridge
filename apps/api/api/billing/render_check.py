"""Render the canned sample bill in both templates and check the result, without a database.

    python -m api.billing.render_check [directory to keep the two PDFs in]

Run in the built image (CI does): it fails if a system library, a font file or a template is
missing there. Exit status 0 means both PDFs were made and every bundled script was used.
"""
import re
import sys
from pathlib import Path

from api.billing import document

# One family per script in the sample: Latin, Devanagari, Tamil and Telugu.
EXPECTED_FAMILIES = {"NotoSans", "NotoSansDevanagari", "NotoSansTamil", "NotoSansTelugu"}
FONT_NAME = re.compile(rb"/BaseFont ?/(?:[A-Z]{6}\+)?([A-Za-z0-9-]+)")


def main(arguments):
    keep = Path(arguments[0]) if arguments else None
    for template in document.TEMPLATES:
        pdf = document.render_data(document.sample_data(), template, uncompressed=True)
        if not pdf.startswith(b"%PDF") or len(pdf) < 10_000:
            print(f"{template}: not a PDF ({len(pdf)} bytes)", file=sys.stderr)
            return 1
        families = {name.decode().split("-")[0] for name in FONT_NAME.findall(pdf)}
        if not EXPECTED_FAMILIES <= families or not all(name.startswith("NotoSans") for name in families):
            # A family that is not ours means a glyph came from a font of the machine: a bundled
            # font file is missing or was not picked up.
            print(f"{template}: fonts used: {sorted(families)}; expected {sorted(EXPECTED_FAMILIES)}", file=sys.stderr)
            return 1
        if keep:
            keep.mkdir(parents=True, exist_ok=True)
            (keep / f"sample-{template}.pdf").write_bytes(pdf)
        print(f"{template}: {len(pdf)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
