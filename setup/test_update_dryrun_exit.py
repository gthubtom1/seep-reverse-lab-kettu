"""Offline CLI regressions. Only temporary script copies and stubs run."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
WINDOWS_PS = shutil.which("powershell")
PWSH = shutil.which("pwsh")


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="update cli ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.agent = self.root / "home/.pi/agent"
        self.log = self.root / "calls"
        for folder in ("setup", "bin", "Tool/mcp", "Tool/skill/safe-skills", "tmp", self.agent):
            (self.root / folder).mkdir(parents=True)
        self.write("VERSION", "1.0")
        self.write(".git", "gitdir: nonexistent")
        self.write("home/.pi/agent/models.json", "{}")
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(PATH=str(self.root / "bin"), HOME=str(self.root / "home"),
                        USERPROFILE=str(self.root / "home"), SEEP_AGENT_DIR=str(self.agent),
                        DSH_HOME=str(self.root / "home/.dsh"), TEMP=str(self.root / "tmp"),
                        TMP=str(self.root / "tmp"), APPDATA=str(self.root / "tmp"),
                        LOCALAPPDATA=str(self.root / "tmp"), PSModuleAnalysisCachePath=str(self.root / "tmp/cache"),
                        POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("utf-8"))
        path.chmod(0o755)

    def execute(self, command, expected, **options):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(command, cwd=self.root, env={**self.env, **options},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=20)
        try:
            output = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError:
            output = result.stdout.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")
        self.calls = self.log.read_text(encoding="utf-8-sig") if self.log.exists() else ""
        detail = output[-1600:] + self.calls
        if expected is None:
            self.assertNotEqual(result.returncode, 0, detail)
        else:
            self.assertEqual(result.returncode, expected, detail)
        return output

    def snapshot(self):
        # The shell maintains its own AppData cache. Include the repo and the agent profile.
        return {p.relative_to(self.root): (p.stat().st_mtime_ns, p.read_bytes()) if p.is_file() else None
                for p in self.root.rglob("*")
                if p.relative_to(self.root).parts[0] != "tmp"
                and not p.is_relative_to(self.root / "home/AppData")}

    def check_report(self, output):
        self.assertIn("6/6", output)
        self.assertIn("自检", output)
        for claim in ("已校验", "完整保留", "自检全部通过"):
            self.assertNotIn(claim, output)


@unittest.skipUnless(BASH, "Bash unavailable")
class BashCLI(Sandbox):
    def setUp(self):
        super().setUp()
        shutil.copyfile(SOURCE / "setup/update.sh", self.root / "setup/update.sh")
        # Use only fixture executables on PATH. Expose local text/file utilities by name.
        utilities = "dirname basename tr sed grep awk wc find mkdir rm date head".split()
        self.write("sandbox.sh", """
export PATH="$PWD/bin" HOME="$PWD/home" SEEP_AGENT_DIR="$PWD/home/.pi/agent"
export SEEP_PYTHON="$PWD/bin/python3" DSH_HOME="$PWD/home/.dsh"
bash() { /bin/bash "$@"; }
cp() { echo "cp $*" >> calls; return "$COPY_RC"; }
ss() { echo proxy >> calls; return 1; }
git() {
    echo "git $*" >> calls
    if [ "$1" = -C ]; then shift 2; fi
    case "$1" in
        ls-remote) echo "$REMOTE refs/heads/main"; return "$REMOTE_RC" ;;
        rev-parse) echo aaaaaaa; return "$LOCAL_RC" ;;
        status) echo "$DIRTY" ;;
    esac
    if [ "$1" = "$FAIL_GIT" ]; then echo failed; return 9; fi
    return 0
}
curl() {
    echo "curl $*" >> calls
    echo "$BODY"
    if [ "$BODY" = '404: Not Found' ]; then
        case "$1" in -*f*) return 22 ;; esac
    fi
    return "$HTTP_RC"
}
""" + "".join(f'{name}() {{ /usr/bin/{name} "$@"; }}\n' for name in utilities))
        self.env.update(BASH_ENV="./sandbox.sh", REMOTE="aaaaaaa", REMOTE_RC="0", LOCAL_RC="0",
                        BODY="1.0", HTTP_RC="0", DIRTY="", FAIL_GIT="", COPY_RC="0",
                        INSTALL_RC="0", VERIFY_RC="0", CAP_RC="0", FAIL_PY="")
        self.write("bin/python3", """#!/bin/bash
echo "python $*" >> calls
case "$1" in
    --version) echo 'Python 3.11' ;;
    -) echo 'custom.key' ;;
esac
if [ -n "$FAIL_PY" ] && [[ "$1" == *"$FAIL_PY" ]]; then exit 8; fi
exit 0
""")
        self.write("setup/install.sh", 'echo "install $# $*" >> calls\nexit "$INSTALL_RC"')
        self.write("setup/verify.sh", 'echo verify >> calls\nexit "$VERIFY_RC"')
        self.write("setup/install-capabilities.sh", 'echo "cap $*" >> calls\nexit "$CAP_RC"')

    def cli(self, *args, expected=0, script="update", **options):
        return self.execute([BASH, "--noprofile", "--norc", f"setup/{script}.sh", *args],
                            expected, **options)

    def test_preview(self):
        self.write("home/.pi/agent/mcp.json", "{}")
        before = self.snapshot()
        for flags in ([], ["--check"], ["--check-capabilities"], ["--check", "--check-capabilities"],
                      ["--with-tools", "--no-pull", "--skip-verify", "--skip-capabilities"]):
            with self.subTest(flags=flags):
                self.assertIn("[DRY RUN]", self.cli(*flags, "--dry-run"))
                self.assertEqual(self.calls, "")
                self.assertEqual(before, self.snapshot())

    def test_http_version(self):
        (self.root / ".git").unlink()
        for body, rc, expected in [("1.0", "0", 0), ("1.1", "0", 2), ("", "7", 1),
                                   ("404: Not Found", "0", 1), ("1.1", "7", 1), ("", "0", 1)]:
            with self.subTest(body=body, rc=rc):
                output = self.cli("--check", BODY=body, HTTP_RC=rc, expected=expected)
                self.assertIn("curl ", self.calls)
                if expected == 1:
                    self.assertNotIn("[UPDATE]", output)

    def test_git_file_and_failed_git_output(self):
        self.cli("--check")
        self.assertIn("ls-remote", self.calls)
        self.assertNotIn("curl", self.calls)
        self.cli("--check", REMOTE="bbbbbbb", expected=2)
        for code in ("REMOTE_RC", "LOCAL_RC"):
            self.cli("--check", REMOTE="bbbbbbb", **{code: "9"})
            self.assertIn("curl", self.calls)
        self.cli()
        self.assertIn("git pull", self.calls)
        self.assertNotIn("git init", self.calls)
        self.assertIn("install 0 ", self.calls)
        self.assertIn("verify", self.calls)


    def test_failed_preservation_check(self):
        self.write("home/.pi/agent/mcp.json", "{}")
        self.cli("--no-pull", FAIL_PY="-", expected=1)
        self.assertNotIn("install", self.calls)
        self.write("setup/install.sh", 'rm "$SEEP_AGENT_DIR/mcp.json"')
        output = self.cli("--no-pull", "--skip-verify", expected=1)
        self.assertIn("mcp-preservation", output)
        self.check_report(output)

    def test_git_failures_stop_before_install(self):
        for step in ("status", "stash", "pull", "fetch", "reset"):
            with self.subTest(step=step):
                if step == "fetch":
                    (self.root / ".git").unlink()
                self.cli(FAIL_GIT=step, DIRTY="modified", expected=None)
                self.assertIn("git " + step, self.calls)
                self.assertNotIn("install", self.calls)

    def test_exit_and_skip(self):
        self.cli("--bad", expected=2)
        self.assertEqual(self.calls, "")
        self.cli("--check-capabilities", CAP_RC="7", expected=7)
        self.assertEqual(self.calls.strip(), "cap --only all")
        self.cli("--no-pull", INSTALL_RC="8", VERIFY_RC="9", expected=8)
        self.assertIn("verify", self.calls)
        self.check_report(self.cli("--no-pull", VERIFY_RC="9", expected=9))
        self.check_report(self.cli("--no-pull", "--skip-verify", "--skip-capabilities", VERIFY_RC="9"))
        self.assertEqual(self.calls.strip(), "install 1 --skip-capabilities")

    def installer(self, *args, **options):
        shutil.copyfile(SOURCE / "setup/install.sh", self.root / "setup/install.sh")
        for name in ("mcp-merge.py", "generate-configs.py"):
            self.write("setup/" + name, "")
        return self.cli(*args, script="install", **options)

    def test_required_install_steps(self):
        for name in ("-m", "mcp-merge.py", "generate-configs.py"):
            with self.subTest(step=name):
                self.installer(FAIL_PY=name, expected=1)
                self.assertIn(name, self.calls)
        self.installer("--dsh-skills", expected=2)
        self.assertEqual(self.calls, "")

    def test_copy_failure(self):
        for name in ("prompts/SYSTEM.md", "prompts/AGENTS.md", "prompts/extensions/demo.ts", "skill/demo/x"):
            self.write("Tool/" + name, "test")
        self.write("home/.pi/agent/SYSTEM.md", "old")
        output = self.installer(COPY_RC="3", expected=1)
        for name in ("prompt:seep-system.md", "prompt:AGENTS.md", "extension:demo.ts", "skill:demo"):
            self.assertIn(name, output)
            self.assertNotIn(name.replace(":", ": "), output)
        self.assertTrue((self.agent / "SYSTEM.md").exists())

    def test_optional_pipeline_and_explicit_skips(self):
        output = self.installer("--with-tools", CAP_RC="9")
        self.assertIn("cap --only all", self.calls)
        self.assertRegex(output, "Optional failures: .*capabilities")
        self.write("home/.dsh/marker", "")
        self.write("setup/verify-dsh.py", "")
        output = self.installer("--skip-pi", "--skip-python", "--skip-dsh", "--skip-capabilities")
        self.assertIn("Skipped: python pi capabilities dsh", output)
        self.assertIn("generate-configs.py", self.calls)
        for skipped in ("mcp-merge", "-m pip", "verify-dsh", "cap --only"):
            self.assertNotIn(skipped, self.calls)


@unittest.skipUnless(WINDOWS_PS or PWSH, "PowerShell unavailable")
class PowerShellCLI(Sandbox):
    def setUp(self):
        super().setUp()
        shutil.copyfile(SOURCE / "update.ps1", self.root / "update.ps1")
        # Stub the proxy query and HTTP constructor before exercising -Check.
        script = (SOURCE / "setup/update.ps1").read_text(encoding="utf-8-sig")
        marker = "$ErrorActionPreference = 'Continue'"
        self.assertIn(marker, script)
        self.write("setup/update.ps1", "\ufeff" + script.replace(marker, marker + """
function Get-NetTCPConnection { Add-Content calls proxy }
function New-Object { Add-Content calls http; throw 'offline' }
""", 1))
        self.write("bin/git.ps1", """
Add-Content calls "git $args"
switch ($args[0]) {
    'ls-remote' { "$env:REMOTE refs/heads/main"; exit ([int]$env:REMOTE_RC) }
    'rev-parse' { 'aaaaaaa' }
    'pull' { exit ([int]$env:PULL_RC) }
    'fetch' { exit ([int]$env:FETCH_RC) }
}
exit 0
""")
        self.write("setup/install.ps1", """
param([switch]$NonInteractive, [switch]$SkipTools, [switch]$WithWeb, [switch]$WithAndroid,
      [switch]$SkipCapabilities, [string]$IdaRoot)
Add-Content calls "install $NonInteractive $SkipTools $WithWeb $WithAndroid $SkipCapabilities $IdaRoot"
if ($env:LOSE_KEY) { Set-Content "$env:SEEP_AGENT_DIR/mcp.json" '{}' }
if ($env:THROW_CHILD) { throw 'install failed' }
'installer output'
exit ([int]$env:INSTALL_RC)
""")
        self.write("setup/verify.ps1", """
param([switch]$Detailed)
Add-Content calls "verify $Detailed"
if ($env:VERIFY_RC) { exit ([int]$env:VERIFY_RC) }
""")
        self.write("setup/install-capabilities.ps1", """
param([string]$Only)
Add-Content calls "cap $Only"
exit ([int]$env:CAP_RC)
""")
        self.env.update(REMOTE="aaaaaaa", REMOTE_RC="0", INSTALL_RC="0", CAP_RC="0")
        if WINDOWS_PS:
            self.env["PATH"] += os.pathsep + str(Path(WINDOWS_PS).parent)

    def cli(self, *args, expected=0, root=False, **options):
        shell = WINDOWS_PS if root else PWSH or WINDOWS_PS
        script = "update.ps1" if root else "setup/update.ps1"
        return self.execute([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", script, *args], expected, **options)

    def test_preview(self):
        self.write("home/.pi/agent/mcp.json", "{}")
        before = self.snapshot()
        for args in ([], ["-Check"], ["-CheckCapabilities"], ["-CheckCapabilities", "-Check"],
                     ["-NoPull", "-WithTools", "-SkipCapabilities", "-SkipVerify"]):
            with self.subTest(args=args):
                self.assertIn("[DRY RUN]", self.cli(*args, "-DryRun"))
                self.assertEqual(self.calls, "")
                self.assertEqual(before, self.snapshot())

    @unittest.skipUnless(WINDOWS_PS, "root launcher requires Windows PowerShell")
    def test_root_forwards_exit(self):
        self.cli("-CheckCapabilities", "-DryRun", root=True)
        self.assertEqual(self.calls, "")
        self.cli("-BadFlag", root=True, expected=None)
        self.assertEqual(self.calls, "")
        self.cli("-Check", root=True, REMOTE="bbbbbbb", expected=2)
        self.cli("-NoPull", root=True, VERIFY_RC="9", expected=9)
        self.cli("-NoPull", root=True, INSTALL_RC="8", expected=8)
        self.assertIn("verify True", self.calls)


    def test_check_and_pull(self):
        self.cli("-Check")
        self.assertIn("ls-remote", self.calls)
        self.cli("-Check", REMOTE="bbbbbbb", REMOTE_RC="9", expected=1)
        self.assertIn("http", self.calls)
        self.cli(PULL_RC="9", expected=1)
        self.assertIn("git pull", self.calls)
        self.assertNotIn("git init", self.calls)
        self.assertNotIn("install", self.calls)
        (self.root / ".git").unlink()
        self.cli(FETCH_RC="9", expected=1)
        self.assertIn("git fetch", self.calls)
        self.assertNotIn("git reset", self.calls)

    def test_success_skip_and_failures(self):
        self.cli("-NoPull", "-WithTools", "-IdaRoot", "mock path")
        self.assertIn("install True False True True False mock path", self.calls)
        self.assertIn("verify True", self.calls)
        self.cli("-CheckCapabilities", CAP_RC="7", expected=7)
        self.assertEqual(self.calls.strip(), "cap all")
        self.check_report(self.cli("-NoPull", "-SkipCapabilities", "-SkipVerify", VERIFY_RC="9"))
        self.assertIn("install True True False False True", self.calls)
        self.assertNotIn("verify", self.calls)
        self.check_report(self.cli("-NoPull", VERIFY_RC="9", expected=9))
        self.cli("-NoPull", INSTALL_RC="8", VERIFY_RC="9", expected=8)
        self.cli("-NoPull", THROW_CHILD="1", expected=1)
        (self.root / "setup/verify.ps1").unlink()
        self.cli("-NoPull", expected=1)

    def test_user_data_loss(self):
        self.write("home/.pi/agent/mcp.json", "{")
        self.cli("-NoPull", expected=1)
        self.assertNotIn("install", self.calls)
        self.write("home/.pi/agent/mcp.json", '{"mcpServers":{"custom":{}}}')
        output = self.cli("-NoPull", "-SkipVerify", LOSE_KEY="1", expected=1)
        self.assertIn("mcp-preservation", output)
        self.check_report(output)


if __name__ == "__main__":
    unittest.main()
