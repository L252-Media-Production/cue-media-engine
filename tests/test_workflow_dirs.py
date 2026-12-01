#!/usr/bin/env python3
"""The publish workflows never `mkdir` a folder the checkout already has.

    python tests/test_workflow_dirs.py                    # exit 0 = all pass
    python tests/test_workflow_dirs.py --check FILE...    # check other copies of the workflows (e.g. from `git show <tag>:...`)

actions/checkout puts the whole repository in the working directory, so a plain `mkdir <name>` (no -p) in a run step fails
when <name> is a tracked top-level entry. Run 46553182855 (v2.9.2) failed on `mkdir assets` that way: the repository has a
tracked `assets/` folder. For .github/workflows/publish-downloads.yml and publish-apt.yml this collects every folder a run
step creates with a plain `mkdir` (first path component; a `mkdir -p` is not counted) and fails if one equals a tracked
top-level name (`git ls-files`, first components) or if one name is created twice in the same workflow.
With PyYAML only the `run:` scripts of the steps are read; without it the whole file is read as text (the same answer for
these files: `mkdir` appears only in run scripts). The tracked names need git; without a git checkout the test is skipped.
"""
import re, shlex, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = [ROOT / ".github" / "workflows" / n for n in ("publish-downloads.yml", "publish-apt.yml")]

try:
    import yaml
except ImportError:
    yaml = None


def run_scripts(text):
    """The run: scripts of every step (PyYAML), or the whole text (no PyYAML)."""
    if yaml is None:
        return [text]
    doc = yaml.safe_load(text)
    return [s["run"] for job in doc.get("jobs", {}).values() for s in job.get("steps", []) if isinstance(s.get("run"), str)]


def plain_mkdirs(text):
    """First path components of every plain `mkdir NAME` (no -p / --parents); names with a $ expansion are left out."""
    names = []
    for script in run_scripts(text):
        for line in script.splitlines():
            for m in re.finditer(r"(?:^|[;&|(]|\bthen|\bdo)\s*mkdir\s+([^;&|)#]*)", line.strip()):
                try:
                    words = shlex.split(m.group(1))
                except ValueError:
                    continue
                if any(w in ("-p", "--parents") or (w.startswith("-") and not w.startswith("--") and "p" in w) for w in words):
                    continue
                for w in words:
                    if w.startswith("-") or "$" in w:
                        continue
                    first = w.strip("/").split("/", 1)[0]
                    if first and first != ".":
                        names.append(first)
    return names


def tracked_top_level():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
    return {p.split("/", 1)[0] for p in out.split("\0") if p}


def problems(text, tracked):
    names = plain_mkdirs(text)
    found = [f"mkdir {n}: '{n}' is tracked at the top of the repository (the checkout already has it)" for n in sorted(set(names)) if n in tracked]
    found += [f"mkdir {n}: created {names.count(n)} times" for n in sorted(set(names)) if names.count(n) > 1]
    return found


def git_available():
    try:
        return subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT, capture_output=True).returncode == 0
    except OSError:
        return False


@unittest.skipUnless(git_available(), "not a git checkout: the tracked names cannot be listed")
class WorkflowMkdirs(unittest.TestCase):
    def test_tracked_names_are_read(self):
        self.assertTrue({".github", "cpl", "static"} <= tracked_top_level())

    def test_no_clash(self):
        tracked = tracked_top_level()
        for wf in WORKFLOWS:
            with self.subTest(workflow=wf.name):
                text = wf.read_text(encoding="utf-8")
                self.assertTrue(plain_mkdirs(text), f"{wf.name}: no plain mkdir found (the parser no longer sees them?)")
                self.assertEqual(problems(text, tracked), [])

    def test_detects_a_clash(self):
        text = "jobs:\n  j:\n    steps:\n      - run: |\n          mkdir assets\n          mkdir x && mkdir x\n          mkdir -p cpl/y\n"
        self.assertEqual(problems(text, {"assets", "cpl"}), ["mkdir assets: 'assets' is tracked at the top of the repository (the checkout already has it)",
                                                            "mkdir x: created 2 times"])


def check_files(paths):
    tracked = tracked_top_level()
    bad = 0
    for p in paths:
        found = problems(Path(p).read_text(encoding="utf-8"), tracked)
        print(f"{p}: plain mkdir {plain_mkdirs(Path(p).read_text(encoding='utf-8'))} -> " + ("FAIL" if found else "ok"))
        for f in found:
            print("  " + f)
        bad |= bool(found)
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        sys.exit(check_files(sys.argv[2:]))
    unittest.main(verbosity=2)
