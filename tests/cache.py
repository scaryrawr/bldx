"""Cache lifecycle tests using real files, OS locks, Git and Blood-built programs.

Run after `blood build -o ./bldx`: python3 tests/cache.py
All cache eviction is confined to each test's disposable TemporaryDirectory.
"""

import concurrent.futures
import fcntl
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import unittest

from integration import BINARY, PROGRAM, VERSION, git, run


MARKER = "bldx-repository-v1\n"


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bldx-cache-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.cache = self.base / "cache"
        self.versioned = self.cache / "v1"
        self.versioned.mkdir(parents=True)
        self.env = dict(
            os.environ, BLDX_CACHE_DIR=str(self.cache), BLDX_CACHE_MAX_GB="5",
            BLOOD_PKG_CACHE=str(self.base / "blood-packages"),
        )

    def invoke(self, *args, env=None):
        return run(str(BINARY), *args, cwd=self.base, env=env or self.env, timeout=60)

    def cache_command(self, *args):
        result = self.invoke("cache", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def managed(self, digit, age, size=1000):
        path = self.versioned / (digit * 64)
        path.mkdir()
        (path / "bldx-owned").write_text(MARKER)
        (path / "active.lock").touch()
        (path / "data").write_bytes(b"x" * size)
        (path / "last-used").touch()
        os.utime(path / "last-used", ns=(age, age))
        return path

    def real_repo(self):
        repo = self.base / "source"
        repo.mkdir()
        (repo / "package.blood").write_text(
            f'Package {{ name: "probe", entry: "probe.main", toolchain: "{VERSION}" }}\n'
        )
        (repo / "main.blood").write_text(PROGRAM)
        git(repo, "init", "-b", "main")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        return repo

    def wait_ready(self, proc):
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=30), "program did not become ready")
        line = proc.stdout.readline()
        if line != "ready\n":
            _, stderr = proc.communicate(timeout=10)
            self.fail(f"program failed before readiness: {line!r} {stderr}")

    def stop(self, proc):
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=10)

    def test_info_reports_only_managed_repositories(self):
        self.managed("a", 1, 2000)
        self.managed("b", 2, 3000)
        (self.versioned / "unrelated.txt").write_text("leave alone")
        output = self.cache_command("info")
        self.assertIn(f"Cache: {self.versioned.resolve()}", output)
        self.assertIn("Repositories: 2", output)
        self.assertIn(f"Managed size: {5000 + 2 * len(MARKER)} bytes", output)
        self.assertIn("Unmanaged entries: 1", output)

    def test_clear_dry_run_changes_no_repository_contents(self):
        first = self.managed("a", 1)
        second = self.managed("b", 2)
        before = {p.relative_to(self.versioned): p.read_bytes() for p in self.versioned.rglob("*") if p.is_file()}
        output = self.cache_command("clear", "--dry-run")
        self.assertIn("Would remove 2 repositories", output)
        self.assertTrue(first.exists() and second.exists())
        after = {p.relative_to(self.versioned): p.read_bytes() for p in self.versioned.rglob("*") if p.is_file() and p.name != ".maintenance.lock"}
        self.assertEqual(before, after)

    def test_prune_evicts_oldest_by_last_use_not_creation(self):
        newest = self.managed("a", 300)
        oldest = self.managed("b", 100)
        middle = self.managed("c", 200)
        output = self.cache_command("prune", "--max-gb", "0.0000021")
        self.assertIn("Removed 1 repositories", output)
        self.assertFalse(oldest.exists())
        self.assertTrue(middle.exists() and newest.exists())

    def test_clear_keeps_unowned_data_and_shared_blood_cache(self):
        managed = self.managed("a", 1)
        unowned = self.versioned / ("b" * 64)
        unowned.mkdir()
        (unowned / "valuable").write_text("must survive")
        shared = Path(self.env["BLOOD_PKG_CACHE"])
        shared.mkdir()
        (shared / "dependency").write_text("must survive")
        output = self.cache_command("clear")
        self.assertIn("Removed 1 repositories", output)
        self.assertFalse(managed.exists())
        self.assertEqual((unowned / "valuable").read_text(), "must survive")
        self.assertEqual((shared / "dependency").read_text(), "must survive")
        self.assertIn("Unmanaged entries: 1", output)

    def test_clear_never_follows_repository_or_nested_symlinks(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "important").write_text("keep")
        (self.versioned / ("a" * 64)).symlink_to(outside, target_is_directory=True)
        managed = self.managed("b", 2)
        (managed / "linked").symlink_to(outside, target_is_directory=True)
        self.cache_command("clear")
        self.assertEqual((outside / "important").read_text(), "keep")
        self.assertTrue((self.versioned / ("a" * 64)).is_symlink())
        self.assertFalse(managed.exists())

    def test_clear_and_prune_skip_a_shared_build_lease(self):
        building = self.managed("a", 1)
        idle = self.managed("b", 2)
        with (building / "active.lock").open("r+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_SH)
            output = self.cache_command("clear")
            self.assertIn("Skipped active: 1", output)
            self.assertTrue(building.exists())
            self.assertFalse(idle.exists())
            output = self.cache_command("prune", "--max-gb", "0")
            self.assertIn("Skipped active: 1", output)
        self.cache_command("clear")
        self.assertFalse(building.exists())

    def test_running_program_holds_lease_through_exec(self):
        repo = self.real_repo()
        proc = subprocess.Popen(
            [str(BINARY), str(repo), "wait"], cwd=self.base, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop, proc)
        self.wait_ready(proc)
        output = self.cache_command("clear")
        self.assertIn("Skipped active: 1", output)
        self.assertIn("Removed 0 repositories", output)
        self.assertIsNone(proc.poll())
        proc.terminate()
        proc.communicate(timeout=10)
        output = self.cache_command("clear")
        self.assertIn("Removed 1 repositories", output)

    def test_automatic_prune_respects_limit_and_current_launch(self):
        old = self.managed("a", 1, 100000)
        repo = self.real_repo()
        env = dict(self.env, BLDX_CACHE_MAX_GB="0")
        result = self.invoke(str(repo), "exit", env=env)
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(old.exists())
        self.assertIn("active repositories were kept", result.stderr)
        self.assertIn("Repositories: 1", self.cache_command("info"))

    def test_auto_limit_cli_overrides_environment(self):
        old = self.managed("a", 1)
        repo = self.real_repo()
        env = dict(self.env, BLDX_CACHE_MAX_GB="0")
        result = self.invoke("--cache-max-gb", "5", str(repo), "exit", env=env)
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertTrue(old.exists())

    def test_repeated_launches_reclaim_inactive_oversized_repository(self):
        repo = self.real_repo()
        env = dict(self.env, BLDX_CACHE_MAX_GB="0")
        first = self.invoke(str(repo), "exit", env=env)
        self.assertEqual(first.returncode, 37, first.stderr)
        cached = next(p for p in self.versioned.iterdir() if p.is_dir())
        (cached / "old-artifacts").write_bytes(b"x" * 100000)
        second = self.invoke(str(repo), "exit", env=env)
        self.assertEqual(second.returncode, 37, second.stderr)
        self.assertIn("bldx: building", second.stderr)
        self.assertFalse((cached / "old-artifacts").exists())

    def test_cache_directory_overrides_work_before_or_after_cache(self):
        custom = self.base / "custom"
        for args in [
            ["--cache-dir", str(custom), "cache", "info"],
            ["cache", "info", "--cache-dir", str(custom)],
        ]:
            result = self.invoke(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"Cache: {custom.resolve()}/v1", result.stdout)

    def test_invalid_budget_never_deletes_anything(self):
        entry = self.managed("a", 1)
        for invalid in ["-1", "NaN", "inf", "nonsense", "1e100"]:
            result = self.invoke("cache", "prune", f"--max-gb={invalid}")
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertTrue(entry.exists())

    def test_warm_launch_refreshes_lru_recency(self):
        repo = self.real_repo()
        cold = self.invoke(str(repo), "exit")
        self.assertEqual(cold.returncode, 37, cold.stderr)
        cached = next(p for p in self.versioned.iterdir() if p.is_dir())
        os.utime(cached / "last-used", ns=(1, 1))
        older = self.managed("a", 2)
        warm = self.invoke(str(repo), "exit")
        self.assertEqual(warm.returncode, 37, warm.stderr)
        self.assertNotIn("bldx: building", warm.stderr)
        output = self.cache_command("prune", "--max-gb", "0")
        self.assertLess(output.index(f"Remove {older.name}"), output.index(f"Remove {cached.name}"))

    def test_failed_builds_also_trigger_automatic_cleanup(self):
        repo = self.real_repo()
        env = dict(self.env, BLDX_CACHE_MAX_GB="0")
        result = self.invoke("--entry", "missing.main", str(repo), env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Repositories: 0", self.cache_command("info"))

    def test_legacy_cache_is_adopted_on_execution_not_on_clear(self):
        repo = self.real_repo()
        cold = self.invoke(str(repo), "exit")
        self.assertEqual(cold.returncode, 37, cold.stderr)
        cached = next(p for p in self.versioned.iterdir() if p.is_dir())
        (cached / "bldx-owned").unlink()
        output = self.cache_command("clear")
        self.assertIn("Removed 0 repositories", output)
        self.assertTrue(cached.exists())
        warm = self.invoke(str(repo), "exit")
        self.assertEqual(warm.returncode, 37, warm.stderr)
        self.assertNotIn("bldx: building", warm.stderr)
        self.assertIn("Removed 1 repositories", self.cache_command("clear"))

    def test_symlink_ownership_marker_does_not_authorize_deletion(self):
        cached = self.managed("a", 1)
        (cached / "bldx-owned").unlink()
        marker = self.base / "marker"
        marker.write_text(MARKER)
        (cached / "bldx-owned").symlink_to(marker)
        output = self.cache_command("clear")
        self.assertIn("Removed 0 repositories", output)
        self.assertTrue(cached.exists())

    def test_multiple_launches_and_clear_cannot_split_lease_inodes(self):
        repo = self.real_repo()

        def launches():
            for _ in range(4):
                result = self.invoke(str(repo), "exit")
                self.assertEqual(result.returncode, 37, result.stderr)

        def clears():
            for _ in range(6):
                self.cache_command("clear")

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            tasks = [pool.submit(launches), pool.submit(launches), pool.submit(clears)]
            for task in tasks:
                task.result(timeout=90)


if __name__ == "__main__":
    unittest.main(verbosity=2)
