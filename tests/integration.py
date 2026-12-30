"""Black-box tests using real Git repositories, Blood builds and exec (no mocks).

Run after `blood build -o ./bldx`: python3 tests/integration.py
Only disposable files under the test's TemporaryDirectory are changed.
"""

import concurrent.futures
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / "bldx"
VERSION = "0.0.26"
PROGRAM = '''namespace probe

pub fn main() -> u8 {
    provide { std.sys.Host } {
        try {
            let args = std.os.args()
            if args.len() > 0 && args[0] == "exit" { return 37 }
            if args.len() > 0 && args[0] == "wait" {
                std.sys.Stdio.write_out("ready\\n")?
            }
            let input = std.sys.Stdio.read_all_bytes(std.u64.MAX)?.to_str()?
            std.sys.Stdio.eprintln("probe-stderr")
            std.sys.Stdio.write_out(std.json.encode(args))?
            std.sys.Stdio.write_out("\\n")?
            std.sys.Stdio.write_out(input)?
            std.sys.Stdio.write_out(std.sys.Fs.read_text("caller.txt")?)?
            std.sys.Stdio.write_out(std.sys.Env.var("PROBE_VALUE") ?? "missing")?
            0
        } catch {
            std.sys.IoError { .. } => 91,
            std.Malformed { .. } => 92,
        }
    }
}
'''


def run(*args, cwd=None, env=None, input="", timeout=180):
    return subprocess.run(
        args, cwd=cwd, env=env, input=input, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )


def git(repo, *args):
    result = run("git", "-C", str(repo), *args)
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


class ExecuteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bldx-integration-")
        cls.base = Path(cls.temp.name)
        cls.repo = cls.base / "remote repo"
        cls.repo.mkdir()
        cls.caller = cls.base / "caller"
        cls.caller.mkdir()
        (cls.caller / "caller.txt").write_text("caller-cwd\n")
        cls.cache = cls.base / "cache"
        cls.env = dict(
            os.environ, BLDX_CACHE_DIR=str(cls.cache), PROBE_VALUE="inherited",
            BLOOD_PKG_CACHE=str(cls.base / "blood-packages"),
        )
        # A caller override must not defeat the repository's toolchain pin.
        cls.env["BLOOD_TOOLCHAIN"] = "0.0.19"
        git(cls.repo, "init", "-b", "main")
        git(cls.repo, "config", "user.name", "bldx integration")
        git(cls.repo, "config", "user.email", "test@example.invalid")
        (cls.repo / "package.blood").write_text(
            f'Package {{ name: "probe", entry: "probe.main", toolchain: "{VERSION}" }}\n'
        )
        (cls.repo / "main.blood").write_text(PROGRAM)
        git(cls.repo, "add", ".")
        git(cls.repo, "commit", "-qm", "initial")
        cls.first = git(cls.repo, "rev-parse", "HEAD")
        git(cls.repo, "tag", "v1")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def launch(self, *args, input="hello\n", env=None):
        return run(str(BINARY), *args, cwd=self.caller, env=env or self.env, input=input)

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_01_cold_build_preserves_stdio_argv_cwd_env(self):
        args = ["--help", "a b", "'quoted'", "$(touch NOT_EXECUTED)", "", "--", "--refresh"]
        result = self.launch(str(self.repo), *args)
        self.assert_ok(result)
        lines = result.stdout.splitlines()
        self.assertEqual(json.loads(lines[0]), args)
        self.assertEqual(lines[1:], ["hello", "caller-cwd", "inherited"])
        self.assertIn("bldx: building", result.stderr)
        self.assertIn(f"blood {VERSION}", result.stderr)
        self.assertIn("probe-stderr", result.stderr)
        self.assertFalse((self.caller / "NOT_EXECUTED").exists())
        self.assertFalse((self.caller / "package.blood").exists())

    def test_02_warm_offline_does_not_build_or_fetch(self):
        result = self.launch("--offline", str(self.repo))
        self.assert_ok(result)
        self.assertEqual(result.stdout, "[]\nhello\ncaller-cwd\ninherited")
        self.assertNotIn("bldx:", result.stderr)

    def test_03_exit_code_is_program_exit_code(self):
        result = self.launch(str(self.repo), "exit")
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_04_offline_cache_miss_is_clear(self):
        result = self.launch("--offline", f"{self.repo}#not-cached")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not cached", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_05_tag_and_sha(self):
        for ref in ["v1", self.first]:
            result = self.launch(f"file://{self.repo}#{ref}")
            self.assert_ok(result)

    def test_06_refresh_and_stable_default(self):
        (self.repo / "change.txt").write_text("new revision")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "new revision")
        second = git(self.repo, "rev-parse", "HEAD")
        warm = self.launch(str(self.repo))
        self.assert_ok(warm)
        self.assertNotIn("bldx: building", warm.stderr)
        refreshed = self.launch("--refresh", str(self.repo))
        self.assert_ok(refreshed)
        self.assertIn(f"bldx: building {second}", refreshed.stderr)
        old = self.launch(f"{self.repo}#{self.first}")
        self.assert_ok(old)
        self.assertNotIn("bldx: building", old.stderr)

    def test_07_workspace_subpath_and_explicit_entry(self):
        repo = self.base / "workspace"
        nested = repo / "apps" / "server"
        nested.mkdir(parents=True)
        (repo / "workspace.blood").write_text(
            f'Workspace {{ members: ["apps/*"], toolchain: "{VERSION}" }}\n'
        )
        (nested / "package.blood").write_text('Package { name: "probe", entry: "probe.main" }\n')
        (nested / "main.blood").write_text(PROGRAM)
        git(repo, "init", "-b", "main")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "workspace")
        for flags in [["--path", "apps/server"], ["--entry", "probe.main"]]:
            result = self.launch(*flags, str(repo), "workspace")
            self.assert_ok(result)
            self.assertEqual(json.loads(result.stdout.splitlines()[0]), ["workspace"])
            self.assertIn(f"blood {VERSION}", result.stderr)

    def test_08_simultaneous_cold_launches_publish_once(self):
        cache = self.base / "concurrent-cache"
        env = dict(self.env, BLDX_CACHE_DIR=str(cache))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(str(self.repo), env=env), range(2)))
        for result in results:
            self.assert_ok(result)
        self.assertEqual(sum("bldx: building" in r.stderr for r in results), 1)
        self.assertEqual(results[0].stdout, results[1].stdout)

    def test_09_failed_build_never_becomes_a_hit(self):
        result = self.launch("--entry", "missing.main", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("failed", result.stderr)
        repeated = self.launch("--entry", "missing.main", str(self.repo))
        self.assertNotEqual(repeated.returncode, 0)
        self.assertIn("bldx: building", repeated.stderr)

    def test_10_signal_reaches_replaced_process(self):
        proc = subprocess.Popen(
            [str(BINARY), str(self.repo), "wait"], cwd=self.caller, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=30), "program did not become ready")
            self.assertEqual(proc.stdout.readline(), "ready\n")
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, -signal.SIGTERM)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()

    def test_11_escape_path_rejected(self):
        result = self.launch("--path", "../outside", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the repository", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_12_offline_conflict(self):
        result = self.launch("--offline", "--refresh", str(self.repo))
        self.assertEqual(result.returncode, 2)

    def test_13_old_toolchain_pin_is_honored_by_default(self):
        # Installed separately so the default test suite never downloads an older compiler.
        versions = run("blood", "toolchain", "list").stdout
        if "0.0.24" not in versions:
            self.skipTest("install Blood 0.0.24 to exercise older toolchain pins")
        repo = self.base / "old-toolchain"
        repo.mkdir()
        (repo / "package.blood").write_text(
            'Package { name: "old", entry: "old.main", toolchain: "0.0.24" }\n'
        )
        (repo / "main.blood").write_text(
            'namespace old\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
            '    std.sys.Stdio.write_out("old-compiler\\n")?\n}\n'
        )
        git(repo, "init", "-b", "main")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "old")
        result = self.launch(str(repo))
        self.assert_ok(result)
        self.assertIn("launcher: blood 0.0.24", result.stderr)
        self.assertEqual(result.stdout, "old-compiler\n")
        cached = self.launch("--offline", str(repo))
        self.assert_ok(cached)
        self.assertEqual(cached.stdout, "old-compiler\n")
        self.assertNotIn("bldx: building", cached.stderr)
        rebuilt = self.launch("--offline", "--rebuild", str(repo))
        self.assert_ok(rebuilt)
        self.assertIn("launcher: blood 0.0.24", rebuilt.stderr)
        self.assertEqual(rebuilt.stdout, "old-compiler\n")

    def test_14_offline_rebuild(self):
        result = self.launch("--offline", "--rebuild", str(self.repo))
        self.assert_ok(result)
        self.assertIn("bldx: building", result.stderr)

    def test_15_no_install_fails_without_downloading(self):
        repo = self.base / "missing-toolchain"
        repo.mkdir()
        (repo / "package.blood").write_text(
            'Package { name: "missing", entry: "missing.main", toolchain: "999.0.0" }\n'
        )
        (repo / "main.blood").write_text('namespace missing\npub fn main() {}\n')
        git(repo, "init", "-b", "main")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "missing")
        result = self.launch("--no-install", str(repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("999.0.0", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_16_symlink_package_path_escape(self):
        (self.repo / "escape").symlink_to(self.caller, target_is_directory=True)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "symlink escape fixture")
        result = self.launch("--refresh", "--path", "escape", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the repository", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_17_cache_root_symlink_is_refused(self):
        target = self.base / "symlink-target"
        target.mkdir()
        link = self.base / "cache-link"
        link.symlink_to(target, target_is_directory=True)
        result = self.launch("--cache-dir", str(link), str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cache directory", result.stderr)

    def test_18_git_dependencies_are_locked_and_fetched(self):
        helper = self.base / "helper"
        helper.mkdir()
        (helper / "package.blood").write_text('Package { name: "helper" }\n')
        (helper / "lib.blood").write_text('namespace helper\npub fn answer() -> str { "dependency-ok\\n" }\n')
        git(helper, "init", "-b", "main")
        git(helper, "add", ".")
        git(helper, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "helper")
        rev = git(helper, "rev-parse", "HEAD")
        repo = self.base / "with-dependency"
        repo.mkdir()
        (repo / "package.blood").write_text(
            f'''Package {{
    name: "consumer"
    entry: "consumer.main"
    toolchain: "{VERSION}"
    deps: [Dep {{ name: "helper", source: .Git {{ url: "{helper.as_uri()}", rev: "{rev}" }} }}]
}}
'''
        )
        (repo / "main.blood").write_text(
            'namespace consumer\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
            '    std.sys.Stdio.write_out(helper.answer())?\n}\n'
        )
        git(repo, "init", "-b", "main")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "consumer")
        result = self.launch(str(repo))
        self.assert_ok(result)
        self.assertEqual(result.stdout, "dependency-ok\n")
        offline = self.launch("--offline", "--rebuild", str(repo))
        self.assert_ok(offline)
        self.assertEqual(offline.stdout, "dependency-ok\n")

    def test_19_running_server_does_not_hold_setup_lock(self):
        # Use the clean original commit, not test_16's intentionally escaping symlink fixture.
        source = f"{self.repo}#{self.first}"
        proc = subprocess.Popen(
            [str(BINARY), source, "wait"], cwd=self.caller, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=30), "program did not become ready")
            self.assertEqual(proc.stdout.readline(), "ready\n")
            result = run(
                str(BINARY), source, "exit", cwd=self.caller,
                env=self.env, timeout=10,
            )
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertIsNone(proc.poll(), "the original server should still be running")
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=10)

    def test_20_other_writable_cache_is_refused(self):
        cache = self.base / "unsafe-cache"
        cache.mkdir(mode=0o777)
        cache.chmod(0o777)
        result = self.launch("--cache-dir", str(cache), str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not writable by other users", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
