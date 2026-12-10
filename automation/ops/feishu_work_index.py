"""Retrieve a small slice of the prebuilt Feishu/CSS/Salesforce Work index."""
import argparse
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "automation/feishu/WORK_INDEX.md"
HEADING = re.compile(r"^## (P[012]\.\d+) (.+)$", re.MULTILINE)
FILE = re.compile(r"`((?:\.github/workflows|automation|apps|docs)/[\w./-]+)`")


def handoff(section):
    lines = [line.removeprefix("인계 ").strip() for line in section.splitlines() if line.startswith("인계 ")]
    if len(lines) != 1 or not lines[0]:
        raise ValueError(f"Expected one handoff line in {section.splitlines()[0]}")
    return lines[0]


def load_topics(source=None):
    if source is None:
        source = INDEX.read_text(encoding="utf-8")
    headings = list(HEADING.finditer(source))
    topics = {}
    for i, match in enumerate(headings):
        key, title = match.groups()
        if key in topics:
            raise ValueError(f"Duplicate topic {key}")
        end = headings[i + 1].start() if i + 1 < len(headings) else len(source)
        section = source[match.start():end].strip()
        aliases = next(line for line in section.splitlines() if line.startswith("검색어 "))
        topics[key] = (title, aliases, section, FILE.findall(section))
    return topics


def changed_topics(base, topics):
    index_path = INDEX.relative_to(ROOT).as_posix()
    changed = set(subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", base, "HEAD"],
        cwd=ROOT).decode("utf-8", errors="surrogateescape").split("\0"))
    previous = {}
    if index_path in changed:
        exists = subprocess.check_output(["git", "ls-tree", base, "--", index_path], cwd=ROOT)
        if exists:
            previous = load_topics(subprocess.check_output(
                ["git", "show", f"{base}:{index_path}"], cwd=ROOT, encoding="utf-8"))
    return {
        key for key, (_, _, section, paths) in topics.items()
        if changed.intersection(paths)
        or (index_path in changed and (key not in previous or previous[key][2] != section))
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("topic", nargs="?", help="Topic ID or a title/alias substring")
    parser.add_argument("--since", metavar="REV", help="Compare registered paths from REV to checkout HEAD")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check all registered paths and handoff notes")
    mode.add_argument("--brief", action="store_true", help="Print one verified checkpoint and next check per topic")
    mode.add_argument("--changed-only", action="store_true",
                      help="With --since, print one handoff line per changed topic")
    args = parser.parse_args()
    if args.changed_only and not args.since:
        parser.error("--changed-only requires --since REV")
    if args.changed_only:
        index_path = INDEX.relative_to(ROOT).as_posix()
        topics = load_topics(subprocess.check_output(
            ["git", "show", f"HEAD:{index_path}"], cwd=ROOT, encoding="utf-8"))
    else:
        topics = load_topics()
    if args.check:
        for _, _, section, _ in topics.values():
            handoff(section)
        paths = {p for _, _, _, files in topics.values() for p in files}
        missing = sorted(p for p in paths if not (ROOT / p).is_file())
        expected = {f"P{priority}.{number}" for priority, numbers in
                    enumerate((range(1, 5), range(5, 8), range(8, 11))) for number in numbers}
        if topics.keys() != expected or missing:
            parser.exit(1, f"Index validation failed. Missing paths {missing}, topic IDs {sorted(topics)}\n")
        print(f"{len(topics)} topics, {len(paths)} unique paths verified")
        return
    query = (args.topic or "").strip().casefold()
    selected = {key: entry for key, entry in topics.items()
                if not query or query in (key + " " + entry[0] + " " + entry[1]).casefold()}
    exact = next((key for key in topics if key.casefold() == query), None)
    if exact:
        selected = {exact: topics[exact]}
    elif len(query) == 1:
        exact_aliases = {key: entry for key, entry in selected.items()
                         if query in {alias.strip().casefold() for alias in entry[1].removeprefix("검색어 ").split(",")}}
        if exact_aliases:
            selected = exact_aliases
    if not selected:
        parser.exit(2, "Unknown topic. Run without arguments to list topics.\n")
    base = None
    if args.since:
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", args.since + "^{commit}"],
            cwd=ROOT, capture_output=True, text=True)
        if result.returncode:
            parser.exit(2, "Base commit unavailable in this checkout. Fetch the requested history.\n")
        base = result.stdout.strip()
    if args.changed_only:
        changed = changed_topics(base, topics)
        for key, (title, _, section, _) in selected.items():
            if key in changed:
                print(f"{key}  {title} | {handoff(section)}")
        if not changed.intersection(selected):
            print("No selected topic changed.")
        return
    for key, (title, _, section, paths) in selected.items():
        if args.brief:
            print(f"{key}  {title} | {handoff(section)}")
        else:
            print(section if query else f"{key}  {title}")
        if base:
            changes = subprocess.check_output(
                ["git", "diff", "--no-renames", "--name-status", base, "HEAD", "--", *paths],
                cwd=ROOT, text=True)
            print(changes.rstrip() or "  No registered path changed.")


if __name__ == "__main__":
    sys.exit(main())
