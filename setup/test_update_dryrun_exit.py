"""Offline CLI regressions. Only temporary script copies and stubs run."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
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
        for folder in ("setup", "bin", "tmp", self.agent):
            (self.root / folder).mkdir(parents=True)
        self.write("VERSION", "1.0")
        self.write(".git", "gitdir: nonexistent")
        self.write("home/.pi/agent/models.json", "{}")
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT")
                    if k in os.environ}
        self.env.update(STATUS_TEXT="# branch.oid " + "a" * 40, STATUS_RC="0",
                        PATH=str(self.root / "bin"), HOME=str(self.root / "home"),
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

    def check_local_queries(self, check):
        self.write(self.agent / "mcp.json", "{")  # Only a reinstall should open it.
        self.assertTrue((self.root / ".git").is_file())
        before = self.snapshot()
        oid = "a" * 40
        head = f"# branch.oid {oid}\n# branch.head main"
        tracked = head + "\n# branch.upstream unknown/main\n# branch.ab "
        cases = [
            ("unknown source", tracked + "+0 -0", "来源未确认"),
            ("no tracking", head, "无可用跟踪引用"),
            ("no source", head + "\n? draft.txt", "无可用跟踪引用"),
            ("tracked edit", tracked + "+0 -0\n1 .M N... 100644 100644 100644 "
             + oid + " " + oid + " local.txt", "工作树有本地改动"),
            ("dirty", tracked + "+0 -1\n? personal.txt", "工作树有本地改动"),
            ("diverged", tracked + "+2 -3", "历史已分叉"),
            ("behind", tracked + "+0 -3", "领先 0，落后 3"),
        ]
        for name, status, message in cases:
            for flags in ([], [check]):
                with self.subTest(name=name, flags=flags):
                    output = self.cli(*flags, STATUS_TEXT=status)
                    self.assertIn(message, output)
                    self.assertIn(oid, output)
                    self.assertIn("fork/check.py", output)
                    self.assertNotIn("[UPDATE]", output)
                    self.assertEqual(self.calls.splitlines(), ["git status"])
                    self.log.unlink()
                    self.assertEqual(before, self.snapshot())

        self.cli(check, STATUS_TEXT=head, STATUS_RC="9", expected=9)
        self.assertEqual(self.calls.splitlines(), ["git status"])
        self.cli(STATUS_TEXT="invalid", expected=1)
        self.assertEqual(self.calls.splitlines(), ["git status"])
        self.log.unlink()
        (self.root / ".git").unlink()
        before = self.snapshot()
        for flags in ([], [check]):
            output = self.cli(*flags)
            self.assertIn("非 Git", output)
            self.assertIn("1.0", output)
            self.assertEqual(self.calls, "")
            self.assertEqual(before, self.snapshot())

    def check_mode_selection(self, check, reinstall, legacy, with_tools, capabilities):
        output = self.cli(capabilities, expected=1)
        self.assertIn("未测", output)
        self.assertEqual(self.calls, "")
        for flags in ([check, reinstall], [legacy, check], [with_tools]):
            with self.subTest(flags=flags):
                self.cli(*flags, expected=2)
                self.assertEqual(self.calls, "")
        (self.root / ".git").unlink()
        for flag in (reinstall, legacy):
            with self.subTest(flag=flag):
                output = self.cli(flag)
                self.assertIn("本地重装完成", output)
                self.assertIn("未比对文件内容", output)
                for claim in ("均未被触碰", "未被脚本写入", "已是最新", "联网成功", "零丢失"):
                    self.assertNotIn(claim, output)
                self.assertEqual([line.split()[0] for line in self.calls.splitlines()],
                                 ["install", "verify"])
                self.assertFalse((self.root / ".git").exists())

    def check_report(self, output):
        self.assertIn("6/6", output)
        self.assertIn("自检", output)
        for claim in ("已校验", "完整保留", "自检全部通过"):
            self.assertNotIn(claim, output)

    def agent_pair(self):
        other = self.root / "临时 Agent B"
        self.write(self.agent / "mcp.json", '{"mcpServers":{"mock-A":{}}}')
        self.write(self.agent / "auth.json", "{}")
        self.write(self.agent / "lab-mode.flag", "fixture")
        self.write(other / "mcp.json", '{"mcpServers":{"mock-B":{}}}')
        return other

    def default_files(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.agent.rglob("*") if p.is_file()}

    def check_agent_selection(self, no_pull, preview):
        other = self.agent_pair()
        before = self.default_files()
        self.env.pop("SEEP_AGENT_DIR")
        seep = {"SEEP_AGENT_DIR": other.as_posix()}
        pi = {"PI_CODING_AGENT_DIR": other.as_posix()}
        both = dict(seep, PI_CODING_AGENT_DIR=self.agent.as_posix())
        for options in (seep, pi, both, {}, {"SEEP_AGENT_DIR": other.name}):
            with self.subTest(options=options):
                selected = other if options else self.agent
                output = self.cli(no_pull, EXPECTED_AGENT=str(selected), **options)
                self.assertIn("mock-B" if options else "mock-A", output)
                self.assertNotIn("mock-A" if options else "mock-B", output)
                self.assertIn("install", self.calls)
                self.assertIn("verify", self.calls)
                self.assertEqual(before, self.default_files())

        self.log.unlink(missing_ok=True)
        self.write(other / "mcp.json", "{")  # A preview must not parse configuration.
        snapshot = self.snapshot()
        self.assertIn("[DRY RUN]", self.cli(*preview, **both))
        self.assertEqual(self.calls, "")
        self.assertEqual(snapshot, self.snapshot())


@unittest.skipUnless(BASH, "Bash unavailable")
class BashCLI(Sandbox):
    def setUp(self):
        super().setUp()
        shutil.copyfile(SOURCE / "setup/update.sh", self.root / "setup/update.sh")
        # Use only fixture executables on PATH. Expose local text/file utilities by name.
        utilities = "dirname basename tr sed grep awk wc find mkdir rm date head".split()
        self.write("sandbox.sh", r"""
export PATH="$PWD/bin" HOME="$PWD/home"
export SEEP_PYTHON="$PWD/bin/python3" DSH_HOME="$PWD/home/.dsh"
bash() { /bin/bash "$@"; }
cp() { echo "cp $*" >> calls; }
ss() { echo proxy >> calls; return 1; }
git() {
    if [[ "$GIT_ALLOW_PROTOCOL" != none || "$GIT_NO_LAZY_FETCH" != 1 ||
          "$*" != "--no-optional-locks -c core.fsmonitor=false -C $PWD status --porcelain=v2 --branch --ahead-behind --untracked-files=normal" ]]; then
        echo "unexpected git $*" >> calls
        return 93
    fi
    echo 'git status' >> calls
    printf '%s\n' "$STATUS_TEXT"
    return "$STATUS_RC"
}
curl() { echo curl >> calls; return 94; }
""" + "".join(f'{name}() {{ /usr/bin/{name} "$@"; }}\n' for name in utilities))
        self.env.update(BASH_ENV="./sandbox.sh", TEST_PYTHON=Path(sys.executable).as_posix(),
                        FAIL_RECEIPT="",
                        INSTALL_RC="0", VERIFY_RC="0", CAP_RC="0", FAIL_PY="")
        self.write("bin/python3", """#!/bin/bash
echo "python $*" >> calls
if [ -n "$FAIL_PY" ] && [[ "$1" == *"$FAIL_PY" ]]; then exit 8; fi
case "$1" in
    --version) echo 'Python 3.11' ;;
    -) exec "$TEST_PYTHON" -IB "$@" ;;
    "$PWD/setup/mcp-merge.py")
        [[ "$2" == --root && "$3" == "$PWD" && "$4" == --python && "$5" == "$SEEP_PYTHON" ]] || exit 94
        [[ "$6" == --target && "$7" == "$SEEP_AGENT_DIR/mcp.json" && "$8" == --dry-run ]] || exit 95
        exec "$TEST_PYTHON" -IB "$@" ;;
    -IB)
        if [[ "$2" == "$PWD/setup/dependency_integrity.py" && "$3" == --node-only ]]; then
            [[ "$BAD_ARCHIVE" == 1 ]] && exit 9
            echo 'OK 1'
            exit 0
        fi
        [[ "$2" == "$PWD/setup/install_receipt.py" && "$3" == pi ]] || exit 91
        [[ "$4" == --agent && "$5" == "$SEEP_AGENT_DIR" && "$6" == --source && "$7" == "$PWD/Tool" ]] || exit 92
        phase=apply
        if [[ $# == 8 && "$8" == --check ]]; then
            phase=check
        elif [[ $# != 11 || "$8" != --template-python || "$9" != "$SEEP_PYTHON" || "${10}" != --template ]]; then
            exit 93
        fi
        echo "receipt $phase" >> calls
        if [[ "$FAIL_RECEIPT" == "$phase" ]]; then exit 3; fi
        if [[ "$FAIL_RECEIPT" == "silent-$phase" ]]; then exit 0; fi
        exec "$TEST_PYTHON" "$@" ;;
esac
exit 0
""")
        check_dir = """
if [[ -n "$EXPECTED_AGENT" ]]; then
    [[ "$SEEP_AGENT_DIR" -ef "$EXPECTED_AGENT" && "$PI_CODING_AGENT_DIR" -ef "$EXPECTED_AGENT" ]] || exit 91
fi
"""
        self.write("setup/install.sh", check_dir + 'echo "install $# $*" >> calls\nexit "$INSTALL_RC"')
        self.write("setup/verify.sh", check_dir + 'echo verify >> calls\nexit "$VERIFY_RC"')
        self.write("setup/install-capabilities.sh", 'echo "cap $*" >> calls\nexit "$CAP_RC"')

    def cli(self, *args, expected=0, script="update", **options):
        return self.execute([BASH, "--noprofile", "--norc", f"setup/{script}.sh", *args],
                            expected, **options)

    def test_preview(self):
        self.write("home/.pi/agent/mcp.json", "{}")
        before = self.snapshot()
        for flags in ([], ["--reinstall-local"], ["--check"], ["--check-capabilities"],
                      ["--check", "--check-capabilities"],
                      ["--with-tools", "--no-pull", "--skip-verify", "--skip-capabilities"]):
            with self.subTest(flags=flags):
                self.assertIn("[DRY RUN]", self.cli(*flags, "--dry-run"))
                self.assertEqual(self.calls, "")
                self.assertEqual(before, self.snapshot())

    def test_local_queries(self):
        self.check_local_queries("--check")

    def test_mode_selection(self):
        self.check_mode_selection("--check", "--reinstall-local", "--no-pull",
                                  "--with-tools", "--check-capabilities")

    def test_failed_preservation_check(self):
        self.write("home/.pi/agent/mcp.json", '{"mcpServers":{"custom.key":{}}}')
        self.cli("--no-pull", FAIL_PY="-", expected=1)
        self.assertNotIn("install", self.calls)
        self.write("setup/install.sh", 'rm "$SEEP_AGENT_DIR/mcp.json"')
        output = self.cli("--no-pull", "--skip-verify", expected=1)
        self.assertIn("mcp-preservation", output)
        self.check_report(output)

    def test_agent_selection(self):
        self.check_agent_selection("--no-pull", ["--dry-run", "--check", "--check-capabilities"])

    def test_dual_root_loss(self):
        other = self.agent_pair()
        before = self.default_files()
        self.env.pop("SEEP_AGENT_DIR")
        self.write("setup/install.sh", """
[[ "$PI_CODING_AGENT_DIR" -ef "$EXPECTED_AGENT" ]] || exit 91
echo '{}' > "$PI_CODING_AGENT_DIR/mcp.json"
""")
        self.env["EXPECTED_AGENT"] = str(other)
        output = self.cli("--no-pull", "--skip-verify", PI_CODING_AGENT_DIR=other.as_posix(), expected=1)
        self.assertIn("mcp-preservation", output)
        self.assertIn("mock-B", output)
        self.assertNotIn("mock-A", output)
        self.assertEqual(before, self.default_files())

    def test_bash_arguments(self):
        self.cli("--reinstall-local", "--with-tools", "--skip-capabilities", "--skip-verify")
        self.assertEqual(self.calls.splitlines(), ["install 2 --with-tools --skip-capabilities"])
        self.cli("--no-pull")
        self.assertEqual(self.calls.strip().splitlines(), ["install 0 ", "verify"])

    def test_exit_and_skip(self):
        self.cli("--bad", expected=2)
        self.assertEqual(self.calls, "")
        self.cli("--no-pull", INSTALL_RC="8", VERIFY_RC="9", expected=8)
        self.assertIn("verify", self.calls)
        self.check_report(self.cli("--no-pull", VERIFY_RC="9", expected=9))
        self.check_report(self.cli("--no-pull", "--skip-verify", "--skip-capabilities", VERIFY_RC="9"))
        self.assertEqual(self.calls.strip(), "install 1 --skip-capabilities")

    def installer(self, *args, template='{"mcpServers":{"seep":{"command":"<SEEP_PYTHON>"}}}', **options):
        for name in ("install.sh", "install_receipt.py", "mcp-merge.py"):
            shutil.copyfile(SOURCE / "setup" / name, self.root / "setup" / name)
        for name in ("prompts/SYSTEM.md", "prompts/AGENTS.md", "prompts/extensions/demo.ts", "skill/demo/x"):
            self.write("Tool/" + name, "fixture")
        # A missing template is distinct from a missing source directory.
        (self.root / 'Tool/mcp').mkdir(exist_ok=True)
        if template is None:
            (self.root / 'Tool/mcp/mcp.json.template').unlink(missing_ok=True)
        else:
            self.write('Tool/mcp/mcp.json.template', template)
        self.write("setup/generate-configs.py", "")
        return self.cli(*args, script="install", **options)

    def test_invalid_template_fails_before_any_install_step(self):
        template = self.root / 'Tool/mcp/mcp.json.template'
        for raw in (None, '{', '{}', '{"mcpServers":{}}', '{"mcpServers":{"seep":{"command":""}}}'):
            with self.subTest(raw=raw):
                before = self.default_files()
                self.installer(template=raw, expected=1)
                self.assertIn('mcp-merge.py', self.calls)
                self.assertNotIn(' -m pip', self.calls)
                self.assertNotIn('dependency_integrity.py', self.calls)
                self.assertNotIn('receipt apply', self.calls)
                self.assertNotIn('generate-configs.py', self.calls)
                self.assertEqual(before, self.default_files())
                self.assertEqual(template.exists(), raw is not None)
        self.installer('--skip-pi', '--skip-dsh', '--skip-capabilities', template=None)
        self.assertNotIn('mcp-merge.py', self.calls)

    def test_explicit_template_used_for_preflight_and_apply(self):
        path = 'external template.json'
        fixture = {'mcpServers': {'seep': {'command': 'demo-external'}}}
        self.write(path, json.dumps(fixture))
        self.installer(template=None, SEEP_MCP_TEMPLATE=path)
        self.assertEqual(json.loads((self.agent / 'mcp.json').read_bytes()), fixture)
        self.assertEqual(self.calls.count('--template ' + path), 2)
        before = self.default_files()
        self.installer(SEEP_MCP_TEMPLATE='missing.json', expected=1)
        self.assertEqual(before, self.default_files())
        self.assertNotIn(' -m pip', self.calls)

    def test_dependency_failure_stops_before_config_and_pip(self):
        (self.root / 'Tool/mcp/Tool/safe').mkdir(parents=True)
        self.installer(expected=1, BAD_ARCHIVE='1')
        self.assertIn('dependency_integrity.py --node-only', self.calls)
        self.assertNotIn(' -m pip', self.calls)
        self.assertNotIn('receipt apply', self.calls)
        self.assertNotIn('generate-configs.py', self.calls)
        self.installer()
        self.assertEqual(self.calls.count('dependency_integrity.py'), 1)
        self.assertIn('receipt apply', self.calls)

    def test_required_install_steps(self):
        for name in ("-m", "mcp-merge.py", "generate-configs.py"):
            with self.subTest(step=name):
                self.installer(FAIL_PY=name, expected=1)
                self.assertIn(name, self.calls)
                if name == "mcp-merge.py":
                    self.assertIn("receipt check", self.calls)
                    self.assertNotIn("receipt apply", self.calls)
                    self.assertNotIn("generate-configs.py", self.calls)
        self.installer("--dsh-skills", expected=2)
        self.assertEqual(self.calls, "")

    def test_receipt_failure_stops_install(self):
        self.write("home/.pi/agent/SYSTEM.md", "old")
        self.write(self.agent / "skills/demo/personal", "local")
        self.write(self.agent / "mcp.json", "{}")
        before = self.default_files()
        for failure in ("check", "apply", "silent-check", "silent-apply"):
            with self.subTest(failure=failure):
                output = self.installer(FAIL_RECEIPT=failure, expected=1)
                self.assertIn("普通文件保护失败", output)
                self.assertNotIn("普通文件同步完成", output)
                self.assertNotIn("mcp.json 已安全合并", output)
                self.assertIn("receipt check", self.calls)
                if failure.endswith("check"):
                    self.assertNotIn("mcp-merge.py", self.calls)
                    self.assertNotIn("receipt apply", self.calls)
                else:
                    self.assertIn("--dry-run", self.calls)
                    self.assertLess(self.calls.index("receipt check"), self.calls.index("mcp-merge.py"))
                    self.assertLess(self.calls.index("mcp-merge.py"), self.calls.index("receipt apply"))
                self.assertNotIn("generate-configs.py", self.calls)
                self.assertNotIn("cap --only", self.calls)
                self.assertEqual(self.default_files(), before)

    @unittest.skipUnless(os.name == "nt", "Requires Windows file sharing semantics")
    def test_locked_mcp_rolls_back_ordinary_files(self):
        config = self.agent / "mcp.json"
        self.write(config, '{"mcpServers":{}}')
        original = config.read_bytes()
        with config.open("rb"):
            output = self.installer(expected=1)
        self.assertIn("receipt apply", self.calls)
        self.assertNotIn("generate-configs.py", self.calls)
        self.assertNotIn("普通文件同步完成", output)
        backup, = self.agent.glob("backup-*")
        self.assertEqual((backup / "mcp.json").read_bytes(), original)
        self.assertEqual(config.read_bytes(), original)
        for name in ("skills", "extensions", "seep-system.md", "AGENTS.md", ".seep-install-receipt.json"):
            self.assertFalse((self.agent / name).exists(), name)

    def test_receipt_preserves_user_files(self):
        self.write(self.agent / "SYSTEM.md", "old")
        self.write(self.agent / "skills/demo/personal", "local")
        self.write(self.agent / "mcp.json", '{"mcpServers":{"local":{"command":"custom"}}}')
        output = self.installer()
        self.assertIn("Pi 配置与普通文件同步完成", output)
        servers = json.loads((self.agent / "mcp.json").read_bytes())["mcpServers"]
        self.assertEqual(servers["local"], {"command": "custom"})
        self.assertEqual(Path(servers["seep"]["command"]), self.root / "bin/python3")
        self.assertFalse((self.agent / "settings.json").exists())
        self.assertEqual((self.agent / "SYSTEM.md").read_bytes(), b"old")
        self.assertEqual((self.agent / "skills/demo/personal").read_bytes(), b"local")
        for name in ("seep-system.md", "AGENTS.md", "extensions/demo.ts", "skills/demo/x"):
            self.assertEqual((self.agent / name).read_bytes(), b"fixture")

    def test_optional_pipeline_and_explicit_skips(self):
        output = self.installer("--with-tools", CAP_RC="9")
        self.assertIn("cap --only all", self.calls)
        self.assertRegex(output, "Optional failures: .*capabilities")
        self.write("home/.dsh/marker", "")
        self.write("setup/verify-dsh.py", "")
        output = self.installer("--skip-pi", "--skip-python", "--skip-dsh", "--skip-capabilities")
        self.assertIn("Skipped: python pi capabilities dsh", output)
        self.assertIn("generate-configs.py", self.calls)
        for skipped in ("install_receipt.py", "mcp-merge", "-m pip", "verify-dsh", "cap --only"):
            self.assertNotIn(skipped, self.calls)


@unittest.skipUnless(WINDOWS_PS or PWSH, "PowerShell unavailable")
class PowerShellCLI(Sandbox):
    def setUp(self):
        super().setUp()
        shutil.copyfile(SOURCE / "update.ps1", self.root / "update.ps1")
        shutil.copyfile(SOURCE / "setup/update.ps1", self.root / "setup/update.ps1")
        self.write("bin/git.ps1", """
$expected = "--no-optional-locks -c core.fsmonitor=false -C $PWD status --porcelain=v2 --branch --ahead-behind --untracked-files=normal"
if ($env:GIT_ALLOW_PROTOCOL -ne 'none' -or $env:GIT_NO_LAZY_FETCH -ne '1' -or "$args" -ne $expected) {
    Add-Content calls "unexpected git $args"
    exit 93
}
Add-Content calls 'git status'
$env:STATUS_TEXT -split [char]10
exit ([int]$env:STATUS_RC)
""")
        check_dir = """
if ($env:EXPECTED_AGENT -and ($env:SEEP_AGENT_DIR -cne $env:EXPECTED_AGENT -or
                             $env:PI_CODING_AGENT_DIR -cne $env:EXPECTED_AGENT)) { exit 91 }
"""
        self.write("setup/install.ps1", """
param([switch]$NonInteractive, [switch]$SkipTools, [switch]$WithWeb, [switch]$WithAndroid,
      [switch]$SkipCapabilities, [string]$IdaRoot)
""" + check_dir + """
Add-Content calls "install $NonInteractive $SkipTools $WithWeb $WithAndroid $SkipCapabilities $IdaRoot"
if ($env:LOSE_KEY) { Set-Content "$env:SEEP_AGENT_DIR/mcp.json" '{}' }
if ($env:LOSE_MODELS) { Remove-Item -LiteralPath "$env:SEEP_AGENT_DIR/models.json" }
if ($env:THROW_CHILD) { throw 'install failed' }
'installer output'
exit ([int]$env:INSTALL_RC)
""")
        self.write("setup/verify.ps1", """
param([switch]$Detailed)
""" + check_dir + """
Add-Content calls "verify $Detailed"
if ($env:VERIFY_RC) { exit ([int]$env:VERIFY_RC) }
""")
        self.write("setup/install-capabilities.ps1", """
param([string]$Only)
Add-Content calls "cap $Only"
exit ([int]$env:CAP_RC)
""")
        self.env.update(INSTALL_RC="0", CAP_RC="0")
        if WINDOWS_PS:
            self.env["PATH"] += os.pathsep + str(Path(WINDOWS_PS).parent)

    def cli(self, *args, expected=0, root=False, **options):
        shell = (WINDOWS_PS or PWSH) if root else (PWSH or WINDOWS_PS)
        script = "update.ps1" if root else "setup/update.ps1"
        return self.execute([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", script, *args], expected, **options)

    def test_preview(self):
        self.write("home/.pi/agent/mcp.json", "{}")
        before = self.snapshot()
        for args in ([], ["-ReinstallLocal"], ["-Check"], ["-CheckCapabilities"],
                     ["-CheckCapabilities", "-Check"],
                     ["-NoPull", "-WithTools", "-SkipCapabilities", "-SkipVerify"]):
            with self.subTest(args=args):
                self.assertIn("[DRY RUN]", self.cli(*args, "-DryRun"))
                self.assertEqual(self.calls, "")
                self.assertEqual(before, self.snapshot())

    def test_root_arguments(self):
        self.assertIn("无可用跟踪引用", self.cli(root=True))
        self.assertEqual(self.calls.strip(), "git status")
        self.assertIn("未测", self.cli("-CheckCapabilities", root=True, expected=1))
        self.assertEqual(self.calls, "")
        self.cli("-NoPull", "-WithTools", "-IdaRoot", "mock path", "-SkipCapabilities",
                 "-SkipVerify", root=True)
        self.assertEqual(self.calls.splitlines(), ["install True False True True True mock path"])
        self.cli("-ReinstallLocal", "-DryRun", root=True)
        self.assertEqual(self.calls, "")

    def test_root_forwards_exit(self):
        self.cli("-CheckCapabilities", "-DryRun", root=True)
        self.assertEqual(self.calls, "")
        self.cli("-BadFlag", root=True, expected=None)
        self.assertEqual(self.calls, "")
        self.cli("-Check", root=True, STATUS_RC="9", expected=9)
        self.assertEqual(self.calls.strip(), "git status")
        self.cli("-ReinstallLocal", root=True, INSTALL_RC="8", expected=8)
        self.cli("-NoPull", root=True, VERIFY_RC="9", expected=9)
        self.cli("-NoPull", root=True, INSTALL_RC="8", expected=8)
        self.assertIn("verify True", self.calls)

    def test_local_queries(self):
        self.check_local_queries("-Check")

    def test_mode_selection(self):
        self.check_mode_selection("-Check", "-ReinstallLocal", "-NoPull",
                                  "-WithTools", "-CheckCapabilities")

    def test_success_skip_and_failures(self):
        self.cli("-NoPull", "-WithTools", "-IdaRoot", "mock path")
        self.assertIn("install True False True True False mock path", self.calls)
        self.assertIn("verify True", self.calls)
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

    def test_agent_selection(self):
        self.check_agent_selection("-NoPull", ["-DryRun", "-Check", "-CheckCapabilities"])

    def test_agent_stamps(self):
        other = self.agent_pair()
        self.write(other / "models.json", "{}")
        before = self.default_files()
        self.env.pop("SEEP_AGENT_DIR")
        output = self.cli("-NoPull", PI_CODING_AGENT_DIR=str(other), EXPECTED_AGENT=str(other),
                          LOSE_MODELS="1", expected=1)
        self.assertIn("user-data-preservation", output)
        self.assertEqual(before, self.default_files())

    def test_caller_environment(self):
        other = self.agent_pair()
        self.env.pop("SEEP_AGENT_DIR")
        self.write("caller.ps1", """
$seep = $env:SEEP_AGENT_DIR
$pi = $env:PI_CODING_AGENT_DIR
& ./setup/update.ps1 -NoPull
$rc = $LASTEXITCODE
if ($seep -cne $env:SEEP_AGENT_DIR -or $pi -cne $env:PI_CODING_AGENT_DIR) { exit 92 }
exit $rc
""")
        command = [PWSH or WINDOWS_PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                   "Bypass", "-File", "caller.ps1"]
        self.execute(command, 0, PI_CODING_AGENT_DIR=str(other), EXPECTED_AGENT=str(other))
        self.execute(command, 1, SEEP_AGENT_DIR=str(other), PI_CODING_AGENT_DIR=str(self.agent),
                     EXPECTED_AGENT=str(other), THROW_CHILD="1")
        self.assertIn("verify True", self.calls)

    def test_root_agent_loss(self):
        other = self.agent_pair()
        before = self.default_files()
        output = self.cli("-NoPull", "-SkipVerify", root=True, SEEP_AGENT_DIR=str(other),
                          PI_CODING_AGENT_DIR=str(self.agent), LOSE_KEY="1", expected=1)
        self.assertIn("mcp-preservation", output)
        self.assertIn("mock-B", output)
        self.assertEqual(before, self.default_files())

    def test_dual_root_loss(self):
        other = self.agent_pair()
        before = self.default_files()
        output = self.cli("-NoPull", "-SkipVerify", SEEP_AGENT_DIR=str(other), LOSE_KEY="1", expected=1)
        self.assertIn("mcp-preservation", output)
        self.assertIn("mock-B", output)
        self.assertNotIn("mock-A", output)
        self.assertEqual(before, self.default_files())


if __name__ == "__main__":
    unittest.main()
