#!/usr/bin/env python3
"""The publish check for gregyuzik/gregyuzik, run by scripts/git-hooks/pre-push
as `python3 -I scripts/check-profile.py` from the top of the checkout.

The repo is public and GitHub shows its README.md on the profile page, so
every file it tracks is published. Reading HEAD's tree, which is what a push
sends (not the working tree), it fails, naming each finding, when:

- a tracked path isn't in ALLOWED, or is a symlink or a submodule;
- README.md is missing or blank, which empties the profile page;
- a Markdown file isn't UTF-8 or holds a merge-conflict marker;
- a link or image (inline, reference, autolink, or an HTML href, src or
  srcset) is relative and names no tracked file, is an anchor no heading or
  id makes, is a reference with no definition, or isn't https;
- raw HTML uses an element or attribute GitHub's sanitizer strips;
- a Markdown file names a local path, an email address, an internal host or
  a private IP address, and README.md a home-relative path (~/).

The standard library only, and two git calls: no network, so external links
are never fetched.
"""

import html.parser
import posixpath
import re
import subprocess
import sys
import urllib.parse

# Every file the repo may track. A new one is published to the world the
# moment main moves, so it goes here first, with a check for its type.
ALLOWED = {
    "AGENTS.md",
    "README.md",
    "scripts/check-profile.py",
    "scripts/git-hooks/pre-push",
}

# The elements GitHub's sanitizer keeps; it drops every other one.
GITHUB_ELEMENTS = set(
    """a abbr b bdo blockquote br caption cite code dd del details dfn div dl dt
    em figcaption figure h1 h2 h3 h4 h5 h6 h7 h8 hr i img ins kbd li mark ol p
    picture pre q rp rt ruby s samp small source span strike strong sub summary
    sup table tbody td tfoot th thead time tr tt ul var wbr""".split()
)
# Attributes it drops wherever they are, beside every on* handler.
STRIPPED_ATTRS = {"class", "style"}

IMAGE_EXT = r"(?:png|jpe?g|gif|svg|webp|heic|avif)\b"
PRIVATE = [
    ("a local path", re.compile(
        r"(?<![\w.-])(?:/Users/|/home/|/private/(?:var|tmp)/|/var/folders/|/tmp/|/Volumes/)"
        r"|\b[A-Za-z]:\\Users\\|\bfile://", re.I)),
    ("an email address", re.compile(
        r"[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?!" + IMAGE_EXT + r")[A-Za-z]{2,}\b")),
    ("an internal host", re.compile(
        r"\blocalhost\b|\b[\w-]+(?:\.[\w-]+)*\.(?:local|internal|lan|home\.arpa|corp|ts\.net)\b", re.I)),
    ("a private IP address", re.compile(
        r"\b(?:127|10)(?:\.\d{1,3}){3}\b|\b192\.168(?:\.\d{1,3}){2}\b"
        r"|\b172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}\b")),
]
README_PRIVATE = [("a home-relative path", re.compile(r"(?<![\w/~])~/"))]

FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
CONFLICT = re.compile(r"^(?:<{7}|>{7})(?: |$)", re.M)
ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
# The destination after every "](": a link's or an image's, nested ones too.
DEST = re.compile(
    r"\]\(\s*(<[^>\n]*>|[^\s()<>]*(?:\([^\s()]*\)[^\s()]*)*)"
    r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
REF_USE = re.compile(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\])+)\]\[([^\[\]\n]*)\]")
REF_DEF = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(<[^>\n]*>|\S+)", re.M)
AUTOLINK = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
# An email autolink is blanked before the HTML pass; the email check names it.
EMAIL_AUTOLINK = re.compile(r"<[^\s<>@]+@[^\s<>@]+>")

findings = []


def find(path, line, message):
    findings.append((path, line, message))


def git(*args, data=None):
    run = subprocess.run(["git", *args], input=data, capture_output=True)
    if run.returncode != 0:
        sys.exit(f"pre-push: git {' '.join(args)} failed: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def line_at(text, pos):
    return text.count("\n", 0, pos) + 1


def blank(match):
    """The match with every character but a newline made a space, so offsets and lines hold."""
    return re.sub(r"[^\n]", " ", match.group(0))


def strip_code(text):
    """Text with fenced code blocks and code spans blanked: links and HTML there are text."""
    lines, fence = text.split("\n"), None
    for i, line in enumerate(lines):
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line[m.end():].strip():
                fence = None
            lines[i] = ""
        elif m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
            fence, lines[i] = m.group(1), ""
    return re.sub(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", blank, "\n".join(lines), flags=re.S)


def slug(heading):
    """GitHub's anchor for a heading: its text, lower case, with punctuation and symbols gone."""
    heading = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    heading = re.sub(r"<[^>]+>", "", heading)
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


class Tags(html.parser.HTMLParser):
    """Every start and end tag, with its line, from text whose autolinks are blanked."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((self.getpos()[0], tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.tags.append((self.getpos()[0], tag, attrs))

    def handle_endtag(self, tag):
        self.tags.append((self.getpos()[0], tag, []))


def check_target(path, line, target, tracked, anchors):
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    if not target:
        find(path, line, "a link or image with no destination")
        return
    url = urllib.parse.urlsplit(target)
    if url.scheme or target.startswith("//"):
        if url.scheme.lower() != "https":
            find(path, line, f"{target}: every link and image here is https (or relative)")
        return
    rel = urllib.parse.unquote(url.path)
    if not rel:
        frag = urllib.parse.unquote(url.fragment).lower()
        if frag and frag not in anchors:
            find(path, line, f"#{frag}: no heading or id in this file makes that anchor")
        return
    rel = rel.lstrip("/") if rel.startswith("/") else posixpath.join(posixpath.dirname(path), rel)
    rel = posixpath.normpath(rel)
    if rel == ".." or rel.startswith("../"):
        find(path, line, f"{target}: points outside the repo")
    elif rel != "." and rel not in tracked and not any(t.startswith(rel + "/") for t in tracked):
        find(path, line, f"{target}: no tracked file is there")


def check_markdown(path, text, tracked):
    for m in CONFLICT.finditer(text):
        find(path, line_at(text, m.start()), "a merge-conflict marker")
    for name, pattern in PRIVATE + (README_PRIVATE if path == "README.md" else []):
        for m in pattern.finditer(text):
            find(path, line_at(text, m.start()), f"{name} ({m.group(0)}) in a public file")

    code = strip_code(text)
    plain = EMAIL_AUTOLINK.sub(blank, AUTOLINK.sub(blank, code))
    parser = Tags()
    parser.feed(plain)
    parser.close()

    # Headings are found in the code-blanked lines, so none in a fence counts, and
    # read from the text's, so a code span in one keeps its words in the anchor.
    anchors, seen = set(), {}
    lines, words = code.split("\n"), text.split("\n")
    for i, line in enumerate(lines):
        if ATX.match(line):
            m = ATX.match(words[i]) or ATX.match(line)
            heading = m.group(2) or ""
        elif i + 1 < len(lines) and line.strip() and SETEXT.match(lines[i + 1]) and not line.lstrip().startswith(("-", "*", "+", ">")):
            heading = words[i]
        else:
            continue
        base = slug(heading)
        n = seen.get(base, 0)
        seen[base] = n + 1
        anchors.add(base if n == 0 else f"{base}-{n}")
    for _, _, attrs in parser.tags:
        anchors.update((v or "").lower() for k, v in attrs if k in ("id", "name"))

    for line, tag, attrs in parser.tags:
        if tag not in GITHUB_ELEMENTS:
            find(path, line, f"<{tag}>: GitHub strips this element")
        for k, v in attrs:
            if k in STRIPPED_ATTRS or k.startswith("on"):
                find(path, line, f"<{tag} {k}>: GitHub strips this attribute")
            elif k in ("href", "src"):
                check_target(path, line, (v or "").strip(), tracked, anchors)
            elif k == "srcset":
                for candidate in (v or "").split(","):
                    if candidate.strip():
                        check_target(path, line, candidate.split()[0], tracked, anchors)

    for m in DEST.finditer(code):
        check_target(path, line_at(code, m.start()), m.group(1), tracked, anchors)
    for m in AUTOLINK.finditer(code):
        check_target(path, line_at(code, m.start()), m.group(0), tracked, anchors)
    defined = {" ".join(m.group(1).split()).casefold() for m in REF_DEF.finditer(code)}
    for m in REF_DEF.finditer(code):
        check_target(path, line_at(code, m.start()), m.group(2), tracked, anchors)
    for m in REF_USE.finditer(code):
        label = " ".join((m.group(2) or m.group(1)).split()).casefold()
        if label not in defined:
            find(path, line_at(code, m.start()), f"[{m.group(2) or m.group(1)}]: a reference link with no definition")


def main():
    entries = {}
    for rec in git("ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        if rec:
            meta, _, name = rec.partition(b"\t")
            mode, _, sha = meta.decode().split()
            entries[name.decode("utf-8", "replace")] = (mode, sha)

    for path, (mode, _) in sorted(entries.items()):
        if path not in ALLOWED:
            find(path, 0, "isn't in ALLOWED (scripts/check-profile.py): everything this repo tracks is public, so remove it or add it there with a check for its type")
        if mode == "120000":
            find(path, 0, "a symlink: commit the file itself")
        elif mode == "160000":
            find(path, 0, "a submodule: this repo holds none")

    md = sorted(p for p, (mode, _) in entries.items() if p.lower().endswith(".md") and mode.startswith("100"))
    out = git("cat-file", "--batch", data="".join(entries[p][1] + "\n" for p in md).encode()) if md else b""
    pos, blobs = 0, {}
    for p in md:
        end = out.index(b"\n", pos)
        size = int(out[pos:end].split()[2])
        blobs[p], pos = out[end + 1:end + 1 + size], end + 2 + size

    if "README.md" not in entries:
        find("README.md", 0, "missing: GitHub shows the root README.md on the profile page")
    elif "README.md" in blobs and not blobs["README.md"].strip():
        find("README.md", 0, "blank: the profile page would be empty")

    tracked = set(entries)
    for path in md:
        try:
            text = blobs[path].decode("utf-8")
        except UnicodeDecodeError as e:
            find(path, 0, f"isn't UTF-8 ({e})")
            continue
        check_markdown(path, text, tracked)

    # Each once (an element's end tag, an address twice on a line), in file and line order.
    for path, line, message in sorted(set(findings)):
        print(f"pre-push: {path}:{line}: {message}" if line else f"pre-push: {path}: {message}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
