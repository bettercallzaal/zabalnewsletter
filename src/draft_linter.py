"""Draft linter for ZABAL newsletter editions. Standard library only.

Usage:
    python3 -m src.draft_linter <draft.md> [--no-network]
    python3 src/draft_linter.py <draft.md> [--no-network]

Exit codes: 0 clean, 1 findings, 2 could not run (missing or empty file).

Each finding prints one line: line number, rule, and the text involved.

Push step: none in this module. When a Paragraph push is added, note that the
create-post API PUBLISHES by default; only status "draft" keeps a post as a
draft. Do not send a post without setting that status and a human check.
"""

import argparse
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_CANNOT_RUN = 2

# The five edition blocks, in order (see templates/five_block.md).
BLOCK_HEADINGS = ["Headline", "Opener", "Main story", "What's next", "Links"]

# Banned words, matched case-insensitively as whole words. Source: the
# no-investment-language rule for ZABAL copy. Keep this list the only place
# these words are defined. "price target" matches with any run of spaces.
BANNED_WORDS = [
    "bet",
    "betting",
    "odds",
    "wager",
    "invest",
    "investment",
    "investor",
    "raise",
    "fundraise",
    "ROI",
    "returns",
    "price target",
    "moon",
]

# Number words for ten and up. Zaal's newsletter rule: numerals from ten up.
# "twenty-one" is caught through "twenty", since a hyphen ends a word.
NUMBER_WORDS = [
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
    "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    "hundred", "thousand",
]

DASH_CHARS = {"\u2013": "en dash", "\u2014": "em dash"}

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
LINK_TIMEOUT_S = 10.0
URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
ZABAL_ART_RE = re.compile(r"\bzabal\.art\b", re.IGNORECASE)
TODO_MARKER = "LINK NEEDED"


@dataclass(frozen=True)
class Finding:
    line: int  # 1-based; 0 for whole-file findings
    rule: str
    text: str


def _word_pattern(word: str) -> re.Pattern:
    body = r"\s+".join(re.escape(part) for part in word.split())
    return re.compile(r"\b" + body + r"\b", re.IGNORECASE)


_BANNED_PATTERNS = [(w, _word_pattern(w)) for w in BANNED_WORDS]
_NUMBER_PATTERNS = [(w, _word_pattern(w)) for w in NUMBER_WORDS]


def _mask_urls(line: str) -> str:
    """Blank out URLs so word and dash rules do not read inside them."""
    return URL_RE.sub(lambda m: " " * len(m.group(0)), line)


def check_headings(lines: list[str]) -> list[Finding]:
    found = []
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("#"):
            found.append(stripped.lstrip("#").strip().casefold())
    findings = []
    position = 0
    for heading in BLOCK_HEADINGS:
        target = heading.casefold()
        try:
            position = found.index(target, position) + 1
        except ValueError:
            if target in found:
                findings.append(Finding(0, "heading-order",
                                        f"heading '{heading}' is out of order"))
            else:
                findings.append(Finding(0, "heading-missing",
                                        f"heading '{heading}' not found"))
    return findings


def check_zabal_art(lines: list[str]) -> list[Finding]:
    return [
        Finding(i, "zabal-art-link",
                "zabal.art is retired; use https://zabal.thezao.com")
        for i, line in enumerate(lines, 1)
        if ZABAL_ART_RE.search(line)
    ]


def check_todo(lines: list[str]) -> list[Finding]:
    return [
        Finding(i, "todo", f"{TODO_MARKER} marker still open")
        for i, line in enumerate(lines, 1)
        if TODO_MARKER in line
    ]


def check_banned(lines: list[str]) -> list[Finding]:
    findings = []
    for i, line in enumerate(lines, 1):
        masked = _mask_urls(line)
        for word, pattern in _BANNED_PATTERNS:
            if pattern.search(masked):
                findings.append(Finding(i, "banned-word", f"'{word}' in: {line.strip()}"))
    return findings


def check_number_words(lines: list[str]) -> list[Finding]:
    findings = []
    for i, line in enumerate(lines, 1):
        masked = _mask_urls(line)
        for word, pattern in _NUMBER_PATTERNS:
            if pattern.search(masked):
                findings.append(Finding(i, "number-word",
                                        f"'{word}' should be a numeral: {line.strip()}"))
    return findings


def check_dashes(lines: list[str]) -> list[Finding]:
    findings = []
    for i, line in enumerate(lines, 1):
        masked = _mask_urls(line)
        for char, name in DASH_CHARS.items():
            if char in masked:
                findings.append(Finding(i, "dash", f"{name} in: {line.strip()}"))
    return findings


def check_link(url: str, timeout: float = LINK_TIMEOUT_S) -> tuple[bool, str]:
    """Return (ok, detail). HEAD first, GET if HEAD fails or is not 2xx/3xx."""

    def status(method: str) -> int:
        req = urllib.request.Request(
            url, method=method, headers={"User-Agent": BROWSER_UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        code = status("HEAD")
    except (OSError, ValueError):
        code = None
    if code is None or not (200 <= code < 400):
        try:
            code = status("GET")
        except (OSError, ValueError) as exc:
            return False, f"unreachable ({exc.__class__.__name__}: {exc})"
    return (200 <= code < 400), f"HTTP {code}"


def check_links(lines: list[str], fetch) -> list[Finding]:
    findings = []
    cache: dict[str, tuple[bool, str]] = {}
    for i, line in enumerate(lines, 1):
        for raw_url in URL_RE.findall(line):
            url = raw_url.rstrip(".,;:!?")
            if url not in cache:
                cache[url] = fetch(url)
            ok, detail = cache[url]
            if not ok:
                findings.append(Finding(i, "link-dead", f"{detail} {url}"))
    return findings


def lint_text(text: str, fetch=None, network: bool = True) -> list[Finding]:
    """Run every rule. fetch(url) -> (ok, detail) is injectable for tests."""
    lines = text.splitlines()
    findings: list[Finding] = []
    findings += check_headings(lines)
    findings += check_zabal_art(lines)
    findings += check_todo(lines)
    findings += check_banned(lines)
    findings += check_number_words(lines)
    findings += check_dashes(lines)
    if network:
        findings += check_links(lines, fetch or check_link)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lint a ZABAL newsletter draft.")
    parser.add_argument("draft", help="path to the draft .md file")
    parser.add_argument("--no-network", action="store_true",
                        help="skip fetching links (link check is NOT run)")
    args = parser.parse_args(argv)

    try:
        with open(args.draft, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"could not read draft: {exc}", file=sys.stderr)
        return EXIT_CANNOT_RUN
    if not text.strip():
        print(f"draft is empty: {args.draft}", file=sys.stderr)
        return EXIT_CANNOT_RUN

    if args.no_network:
        print("note: --no-network set; links were NOT fetched")
    findings = lint_text(text, network=not args.no_network)
    for f in findings:
        print(f"line {f.line}: [{f.rule}] {f.text}")
    if findings:
        print(f"{len(findings)} finding(s)")
        return EXIT_FINDINGS
    print("OK: no findings")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
