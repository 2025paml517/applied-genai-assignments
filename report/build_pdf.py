"""Build report.pdf from report/REPORT.md.

Markdown is converted with mistune, then printed to PDF by a headless Chromium browser
(Microsoft Edge or Google Chrome). Usage: python report/build_pdf.py [--browser PATH]
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import mistune

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "REPORT.md"
TARGET = HERE.parent / "report.pdf"

CSS = """
@page { size: A4; margin: 15mm 15mm 14mm 15mm; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: "Segoe UI", Calibri, Arial, sans-serif; font-size: 10pt; line-height: 1.36;
       color: #111; margin: 0; }
h1 { font-size: 15pt; margin: 0 0 5pt; }
h2 { font-size: 12.5pt; margin: 11pt 0 4pt; border-bottom: 1px solid #999; padding-bottom: 1pt; }
h3 { font-size: 10.8pt; margin: 8pt 0 3pt; }
p { margin: 3.5pt 0; }
ul, ol { margin: 2pt 0 4pt; padding-left: 17pt; }
li { margin: 1.5pt 0; }
code { font-family: Consolas, "Cascadia Mono", monospace; font-size: 9pt; }
pre { background: #f4f4f4; border: 1px solid #ddd; padding: 4pt 6pt; margin: 4pt 0;
      white-space: pre-wrap; font-size: 8.4pt; line-height: 1.24; page-break-inside: avoid; }
pre code { font-family: Consolas, "Segoe UI Symbol", monospace; font-size: 8.4pt; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 6pt; font-size: 8.6pt;
        line-height: 1.25; page-break-inside: auto; }
tr { page-break-inside: avoid; }
th, td { border: 1px solid #aaa; padding: 2pt 3.5pt; vertical-align: top; text-align: left; }
th { background: #e8e8e8; }
blockquote { margin: 3pt 0; padding: 2pt 8pt; border-left: 3px solid #999; color: #333; }
"""

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


def browsers(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = [shutil.which(n) for n in ("msedge", "chrome", "google-chrome", "chromium")]
    found += [c for c in BROWSER_CANDIDATES if Path(c).exists()]
    unique = list(dict.fromkeys(f for f in found if f))
    if not unique:
        sys.exit("No Edge or Chrome found; pass --browser PATH")
    return unique


def to_html(markdown_text: str) -> str:
    render = mistune.create_markdown(plugins=["table", "strikethrough"])
    body = render(markdown_text)
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Part B report</title>"
        f"<style>{CSS}</style></head><body>{body}</body></html>"
    )


def count_pages(pdf: Path) -> int:
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf.read_bytes()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", help="path to msedge/chrome executable")
    parser.add_argument("--html", action="store_true", help="also keep report/REPORT.html")
    args = parser.parse_args()

    html = to_html(SOURCE.read_text(encoding="utf-8"))
    # Edge child processes can hold the profile folder briefly after exit on Windows.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        html_path = Path(tmp) / "report.html"
        html_path.write_text(html, encoding="utf-8")
        if args.html:
            (HERE / "REPORT.html").write_text(html, encoding="utf-8")
        TARGET.unlink(missing_ok=True)
        # Try each browser in turn: some managed machines disable headless mode for one of them.
        for browser in browsers(args.browser):
            cmd = [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                f"--print-to-pdf={TARGET}",
                html_path.as_uri(),
            ]
            subprocess.run(cmd, timeout=180, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if TARGET.exists():
                break

    if not TARGET.exists():
        sys.exit("PDF was not produced (is headless mode disabled by policy? try --browser PATH)")
    pages = count_pages(TARGET)
    print(f"wrote {TARGET} ({pages} pages)")
    if pages > 8:
        sys.exit("report exceeds the 8-page limit")


if __name__ == "__main__":
    main()
