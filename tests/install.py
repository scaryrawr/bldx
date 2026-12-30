"""Real Git + Blood global install/update tests, confined to disposable directories.

Run after blood build -o ./bldx: python3 tests/install.py
"""

import concurrent.futures
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import tempfile
import unittest

from integration import BINARY, VERSION, git, run


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bldx-install-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "source repo"
        self.repo.mkdir()
        self.root = self.base / "managed tools"
        self.cache = self.base / "cache"
        self.env = dict(os.environ, BLDX_INSTALL_ROOT=str(self.root), BLDX_CACHE_DIR=str(self.cache))
        self.env.pop("BLOOD_TOOLCHAIN", None)
        self.env.pop("BLOOD_OFFLINE", None)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "bldx install tests")
        git(self.repo, "config", "user.email", "test@example.invalid")
        (self.repo / "package.blood").write_text(
            f'Package {{ name: "probe", entry: "probe.main", toolchain: "{VERSION}" }}\n'
        )
        self.change_program("v1")

    def change_program(self, message):
        (self.repo / "main.blood").write_text(
            'namespace probe\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
            f'    std.sys.Stdio.write_out("{message}\\n")?\n}}\n'
        )
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", message)

    def launch(self, *args, cwd=None):
        return run(str(BINARY), *args, cwd=cwd or self.base, env=self.env)

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def install(self, *flags, name="tool", repo=None):
        naming = [] if name is None else ["--name", name]
        result = self.launch("install", *naming, *flags, str(repo or self.repo))
        self.assert_ok(result)
        return result

    def receipt(self, name="tool"):
        return json.loads(((self.root / "bin" / name).resolve().parent / "receipt.json").read_text())

    def assert_tool(self, value="v1", name="tool"):
        result = run(str(self.root / "bin" / name), cwd=self.base, env=self.env)
        self.assert_ok(result)
        self.assertEqual(result.stdout, value + "\n")

    def commit_lock(self):
        result = run("blood", "pkg", "lock", cwd=self.repo, env=self.env)
        self.assert_ok(result)
        git(self.repo, "add", "package.lock")
        git(self.repo, "commit", "-qm", "lock dependencies")

    def test_install_survives_cache_clear_and_runs_without_blood(self):
        result = self.install()
        self.assertIn("Add ", result.stdout)
        self.assert_tool()
        self.assertEqual(self.receipt()["commit"], git(self.repo, "rev-parse", "HEAD"))
        self.assert_ok(self.launch("cache", "clear"))
        self.assertFalse(any(self.cache.glob("v1/*/bldx-owned")))
        result = run(str(self.root / "bin/tool"), env=dict(self.env, PATH="/nonexistent"))
        self.assert_ok(result)
        self.assertEqual(result.stdout, "v1\n")

    def test_install_defaults_to_package_name_not_repository_name(self):
        result = self.install(name=None)
        self.assertIn("Installed probe", result.stdout)
        self.assert_tool(name="probe")
        self.assertEqual(self.receipt("probe")["name"], "probe")
        self.assertFalse((self.root / "bin/source repo").exists())
        self.change_program("v2")
        # A later manifest rename must not silently rename an installed command.
        manifest = self.repo / "package.blood"
        manifest.write_text(manifest.read_text().replace('name: "probe"', 'name: "renamed"'))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "rename package")
        self.assert_ok(self.launch("update", "probe"))
        self.assert_tool("v2", name="probe")
        self.assertFalse((self.root / "bin/renamed").exists())

    def test_locked_install_can_infer_name_and_override_still_works(self):
        self.commit_lock()
        self.install("--locked", name=None)
        self.assert_tool(name="probe")
        self.assertTrue(self.receipt("probe")["locked"])
        self.install("--locked", name="renamed-tool")
        self.assert_tool(name="renamed-tool")
        result = self.launch("install", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertIn("bldx update probe", result.stderr)

    def test_inferred_name_does_not_overwrite_foreign_executable(self):
        binary_dir = self.root / "bin"
        binary_dir.mkdir(parents=True)
        foreign = binary_dir / "probe"
        foreign.write_text("user data")
        result = self.launch("install", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(foreign.read_text(), "user data")

    def test_update_refreshes_source_and_restores_relative_repo_from_other_cwd(self):
        self.assert_ok(self.launch("install", "--name", "tool", "./source repo"))
        original = (self.root / "bin/tool").readlink()
        self.change_program("v2")
        self.assert_ok(self.launch("update", "tool", cwd=self.repo))
        self.assert_tool("v2")
        self.assertNotEqual((self.root / "bin/tool").readlink(), original)
        self.assertEqual(self.receipt()["commit"], git(self.repo, "rev-parse", "HEAD"))
        self.assertFalse(original.parent.exists(), "successful updates remove the previous generation")

    def test_updating_running_tool_keeps_old_process_alive(self):
        (self.repo / "main.blood").write_text(
            'namespace probe\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
            '    std.sys.Stdio.write_out("ready\\n")?\n'
            '    let _ = std.sys.Stdio.read_all_bytes(std.u64.MAX)?\n'
            '    std.sys.Stdio.write_out("old-finished\\n")?\n}\n'
        )
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "blocking tool")
        self.install()
        proc = subprocess.Popen(
            [str(self.root / "bin/tool")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=self.env,
        )
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=10), "installed tool did not start")
            self.assertEqual(proc.stdout.readline(), "ready\n")
            self.change_program("v2")
            self.assert_ok(self.launch("update", "tool"))
            self.assertIsNone(proc.poll())
            self.assert_tool("v2")
            stdout, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertEqual(stdout, "old-finished\n")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)

    def test_locked_requires_committed_lock_even_after_unlocked_build(self):
        self.install()
        result = self.launch("install", "--name", "locked", "--locked", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("package.lock", result.stderr)
        self.assertFalse((self.root / "bin/locked").exists())
        self.assert_tool()

    def test_locked_install_and_update_retain_policy(self):
        self.commit_lock()
        self.install("--locked")
        self.assertTrue(self.receipt()["locked"])
        self.change_program("v2")
        self.assert_ok(self.launch("update", "tool"))
        self.assert_tool("v2")
        self.assertTrue(self.receipt()["locked"])
        git(self.repo, "rm", "package.lock")
        git(self.repo, "commit", "-qm", "remove lock")
        previous = (self.root / "bin/tool").readlink()
        result = self.launch("update", "tool")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/tool").readlink(), previous)
        self.assert_tool("v2")

    def test_failed_build_preserves_installed_binary_and_receipt(self):
        self.install()
        original = self.receipt()
        (self.repo / "main.blood").write_text("not a Blood program\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "broken build")
        result = self.launch("update", "tool")
        self.assertNotEqual(result.returncode, 0)
        self.assert_tool()
        self.assertEqual(self.receipt(), original)

    def test_tag_selection_is_not_changed_by_update(self):
        git(self.repo, "tag", "v1")
        self.install(repo=f"{self.repo}#v1")
        self.change_program("v2")
        self.assert_ok(self.launch("update", "tool"))
        self.assert_tool()
        self.assertEqual(self.receipt()["revision"], "v1")

    def test_update_all_and_offline(self):
        self.install()
        self.install(name="second")
        self.change_program("v2")
        self.assert_ok(self.launch("update", "--offline"))
        self.assert_tool()
        self.assert_tool(name="second")
        self.assert_ok(self.launch("update"))
        self.assert_tool("v2")
        self.assert_tool("v2", name="second")

    def test_collision_and_foreign_update_are_refused(self):
        self.install()
        result = self.launch("install", "--name", "tool", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        foreign = self.root / "bin/foreign"
        foreign.write_text("user data")
        for action in ["install", "update"]:
            args = ["--name", "foreign", str(self.repo)] if action == "install" else ["foreign"]
            self.assertNotEqual(self.launch(action, *args).returncode, 0)
            self.assertEqual(foreign.read_text(), "user data")
        foreign.unlink()
        foreign.symlink_to(self.base / "missing")
        self.assertNotEqual(self.launch("update", "foreign").returncode, 0)
        self.assertTrue(foreign.is_symlink())

    def test_concurrent_installs_do_not_overwrite(self):
        def install(_):
            return self.launch("install", str(self.repo))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(install, range(2)))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        self.assert_tool(name="probe")

    def test_invalid_names_arguments_and_missing_tools(self):
        for args in [
            ["install"],
            ["install", "--name", "../escape", str(self.repo)],
            ["install", "--name", "tool", str(self.repo), "extra"],
            ["update", "unknown"],
            ["update", "--ref", "other", "tool"],
        ]:
            self.assertNotEqual(self.launch(*args).returncode, 0, args)
        self.assert_ok(self.launch("update"))

    def test_install_root_symlink_is_refused(self):
        target = self.base / "foreign-root"
        target.mkdir()
        self.root.symlink_to(target, target_is_directory=True)
        result = self.launch("install", "--name", "tool", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(target.iterdir()), [])

    def test_libraries_are_not_installed(self):
        (self.repo / "package.blood").write_text(f'Package {{ name: "probe", toolchain: "{VERSION}" }}\n')
        (self.repo / "main.blood").write_text("namespace probe\npub fn answer() -> u64 { 42 }\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "library only")
        result = self.launch("install", "--name", "tool", str(self.repo))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "bin/tool").exists())

    def test_locked_git_dependency_fetches_online_and_rejects_stale_lock(self):
        helper = self.base / "helper"
        helper.mkdir()
        git(helper, "init", "-b", "main")
        (helper / "package.blood").write_text('Package { name: "helper" }\n')
        (helper / "lib.blood").write_text('namespace helper\npub fn answer() -> str { "dependency-ok\\n" }\n')
        git(helper, "add", ".")
        git(helper, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "helper")
        rev = git(helper, "rev-parse", "HEAD")
        manifest = (
            f'Package {{ name: "probe", entry: "probe.main", toolchain: "{VERSION}", '
            f'deps: [Dep {{ name: "helper", source: .Git {{ url: "{helper.as_uri()}", rev: "{rev}" }} }}] }}\n'
        )
        (self.repo / "package.blood").write_text(manifest)
        (self.repo / "main.blood").write_text(
            'namespace probe\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
            '    std.sys.Stdio.write_out(helper.answer())?\n}\n'
        )
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "dependency")
        self.env["BLOOD_PKG_CACHE"] = str(self.base / "lock-packages")
        self.commit_lock()
        # Fetch must work from an empty dependency cache, not require --offline/--frozen fetch.
        shutil.rmtree(self.env["BLOOD_PKG_CACHE"], ignore_errors=True)
        self.install("--locked")
        self.assert_tool("dependency-ok")
        original = self.receipt()
        (helper / "change.txt").write_text("new dependency revision")
        git(helper, "add", ".")
        git(helper, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "new dependency")
        new_rev = git(helper, "rev-parse", "HEAD")
        (self.repo / "package.blood").write_text(manifest.replace(rev, new_rev))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "stale lock")
        result = self.launch("update", "tool")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lock", result.stderr.lower())
        self.assertEqual(self.receipt(), original)
        self.assert_tool("dependency-ok")

    def test_locked_workspace_path_and_entry_are_retained(self):
        nested = self.repo / "apps/tool"
        nested.mkdir(parents=True)
        (self.repo / "package.blood").rename(nested / "package.blood")
        (nested / "package.blood").write_text('Package { name: "probe", entry: "probe.main" }\n')
        (self.repo / "main.blood").rename(nested / "main.blood")
        (self.repo / "workspace.blood").write_text(
            f'Workspace {{ members: ["apps/*"], toolchain: "{VERSION}" }}\n'
        )
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "workspace")
        self.commit_lock()
        ambiguous = self.launch("install", str(self.repo))
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertIn("--path", ambiguous.stderr)
        self.install("--locked", "--path", "apps/tool", "--entry", "probe.main", name=None)
        self.assert_tool(name="probe")
        self.assertEqual(self.receipt("probe")["path"], "apps/tool")
        self.assertEqual(self.receipt("probe")["entry"], "probe.main")
        self.assert_ok(self.launch("update", "probe"))
        self.assert_tool(name="probe")


if __name__ == "__main__":
    unittest.main(verbosity=2)
