#!/usr/bin/env python3
"""Run the API/command tests and write tests/reports/<platform>-<date>/ (results.json, report.md, junit.xml, instance.log).

    python tests/run.py                                   # start a disposable instance from a copy of player.py and test it
    python tests/run.py -k volume                         # any pytest selection arguments are passed through
    python tests/run.py --base-url http://HOST:PORT --allow-remote --confirm-target HOST:PORT [--osc-port N]
"""
import platform, re, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    try:
        import pytest
    except ImportError:
        sys.exit("pytest is not installed: pip install -r tests/requirements.txt")
    args = sys.argv[1:]
    if not any(a.startswith("--report-dir") for a in args):
        out = HERE / "reports" / f"{sys.platform}-{platform.machine().lower()}-{time.strftime('%Y%m%d-%H%M%S')}"
        args += ["--report-dir", str(out)]
    else:
        out = None
    code = pytest.main([str(HERE / "api"), str(HERE / "engine"), "-p", "no:cacheprovider", "-q", "-rfEs"] + args)      # engine/ = in-process tests of the audio engine (fake clock)
    if out:
        print(f"\nreport: {out}/report.md   (results.json, junit.xml alongside)")
    if not any(a.startswith("--base-url") for a in args):          # needs its own instance (a fixed library); skipped for external targets
        import subprocess
        pe = subprocess.run([sys.executable, str(HERE / "test_pages_equal.py")]).returncode
        print("page equality (tests/test_pages_equal.py): " + ("PASS" if pe == 0 else "FAIL"))
        pc = subprocess.run([sys.executable, str(HERE / "test_static_crlf.py")]).returncode
        print("CRLF static/ (tests/test_static_crlf.py): " + ("PASS" if pc == 0 else "FAIL"))
        pg = subprocess.run([sys.executable, str(HERE / "test_gates.py")]).returncode
        print("static gates + verify_move self-test (tests/test_gates.py): " + ("PASS" if pg == 0 else "FAIL"))
        ps = subprocess.run([sys.executable, "-I", str(HERE / "test_state_identity.py")], env={**__import__("os").environ, "SDL_AUDIODRIVER": "dummy"}, capture_output=True).returncode
        print("state identity (tests/test_state_identity.py): " + ("PASS" if ps == 0 else "FAIL"))
        pn = subprocess.run([sys.executable, "-I", str(HERE / "test_no_bare_state.py")]).returncode
        print("no bare shared state (tests/test_no_bare_state.py): " + ("PASS" if pn == 0 else "FAIL"))
        ph = subprocess.run([sys.executable, "-I", str(HERE / "test_state_hooks.py")], env={**__import__("os").environ, "SDL_AUDIODRIVER": "dummy"}, capture_output=True).returncode
        print("state hooks (tests/test_state_hooks.py): " + ("PASS" if ph == 0 else "FAIL"))
        pl = subprocess.run([sys.executable, "-I", str(HERE / "test_launchers.py")], capture_output=True).returncode
        print("launchers + deploy scripts (tests/test_launchers.py): " + ("PASS" if pl == 0 else "FAIL"))
        pdk = subprocess.run([sys.executable, "-I", str(HERE / "test_deploy_keeps_data.py")], capture_output=True).returncode
        print("deploy keeps config, state and the ElevenLabs key (tests/test_deploy_keeps_data.py): " + ("PASS" if pdk == 0 else "FAIL"))
        pdeb = subprocess.run([sys.executable, "-I", str(HERE / "test_deb_packaging.py")], capture_output=True).returncode
        print("Debian package: staged tree, version, modes, unit, maintainer scripts (tests/test_deb_packaging.py): " + ("PASS" if pdeb == 0 else "FAIL"))
        rdl = subprocess.run([sys.executable, "-I", str(HERE / "test_download_tree.py")], capture_output=True, text=True)
        pdl = rdl.returncode
        dlskip = " (workflow YAML checks SKIPPED: no PyYAML)" if "PyYAML is not installed" in rdl.stderr else ""
        print("download tree + publish-downloads workflow (tests/test_download_tree.py): " + ("FAIL" if pdl else "PASS") + dlskip)
        if pdl:
            print(rdl.stderr[-3000:])
        rapt = subprocess.run([sys.executable, "-I", str(HERE / "test_apt_repo.py")], capture_output=True, text=True)
        papt = rapt.returncode
        aptskip = sorted({m for m in re.findall(r"skipped '([^']*)'", rapt.stderr)})
        print("apt repository: tool, signing, publish-apt workflow (tests/test_apt_repo.py): " + ("FAIL" if papt else "PASS")
              + "".join(f" (SKIPPED: {m})" for m in aptskip))
        if papt:
            print(rapt.stderr[-3000:])
        rwd = subprocess.run([sys.executable, "-I", str(HERE / "test_workflow_dirs.py")], capture_output=True, text=True)
        pwd_ = rwd.returncode
        print("publish workflows mkdir no tracked name (tests/test_workflow_dirs.py): " + ("FAIL" if pwd_ else "PASS"))
        if pwd_:
            print(rwd.stderr[-3000:])
        pv = subprocess.run([sys.executable, "-I", str(HERE / "test_module_version.py")], capture_output=True).returncode
        print("player / module version (tests/test_module_version.py): " + ("PASS" if pv == 0 else "FAIL"))
        pk = subprocess.run([sys.executable, "-I", str(HERE / "test_cold_start.py")], capture_output=True).returncode
        print("cold start: clean folder, existing folder, upgrade from the previous release (tests/test_cold_start.py): " + ("PASS" if pk == 0 else "FAIL"))
        r311 = subprocess.run([sys.executable, "-I", str(HERE / "test_py311_syntax.py")], capture_output=True, text=True)
        p311 = r311.returncode
        skip = [l.split("skipped", 1)[1].strip(" '") for l in r311.stderr.splitlines() if "test_compiles_with_python_311" in l and "skipped" in l]
        print("Python 3.11 syntax (tests/test_py311_syntax.py): " + ("FAIL" if p311 else "PASS") + (f" (ast check only; real 3.11 compile SKIPPED: {skip[0]})" if skip else ""))
        if p311:
            print(r311.stderr[-3000:])
        pm = module_tests()
        pe = pe or pc or pg or ps or pn or ph or pl or pdk or pdeb or pdl or papt or pwd_ or pv or pk or p311 or pm
        code = int(code) or pe
    return int(code)


def module_tests():
    """The Companion module's own tests (node --test), then a check that they left no tracked file modified (2.8.0 follow-up: a run once left
    companion-module/companion/manifest.json changed). The manifest is put back from a copy taken before, whatever the tests did; any other tracked
    file that is dirty afterwards, and was not before, fails the check. Skipped without node or the module's node_modules."""
    import shutil, subprocess
    root = HERE.parent
    mod = root / "companion-module"
    if not shutil.which("node") or not (mod / "node_modules" / "@companion-module").is_dir():
        print("module tests (companion-module/test): SKIPPED (node or node_modules missing)")
        return 0

    def dirty():
        r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(root), capture_output=True, text=True)
        return {l[3:] for l in r.stdout.splitlines() if l.strip()} if r.returncode == 0 else None
    manifest = mod / "companion" / "manifest.json"
    keep = manifest.read_bytes() if manifest.exists() else None
    before = dirty()
    files = sorted(str(f.relative_to(mod)) for f in (mod / "test").glob("*.test.mjs"))
    r = subprocess.run(["node", "--test"] + files, cwd=str(mod), capture_output=True, text=True)
    if keep is not None and manifest.read_bytes() != keep:
        manifest.write_bytes(keep)                                  # restored: the tests changed it
        print("module tests: companion/manifest.json was rewritten by the tests and has been restored")
    after = dirty()
    ok = r.returncode == 0
    print("module tests (companion-module/test): " + ("PASS" if ok else "FAIL\n" + r.stdout[-1500:]))
    left = sorted((after or set()) - (before or set())) if before is not None and after is not None else []
    print("no tracked file left modified by the module tests: " + ("PASS" if not left else "FAIL " + ", ".join(left)))
    return 0 if ok and not left else 1


if __name__ == "__main__":
    sys.exit(main())
