"""The database backup and restore scripts, run by a shell with fake database clients."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from styrmin_backend.services.backup.strategies.base import BackupStrategy
from styrmin_backend.services.backup.strategies.mariadb import MariadbBackupStrategy
from styrmin_backend.services.backup.strategies.mongodb import MongodbBackupStrategy
from styrmin_backend.services.backup.strategies.neo4j import Neo4jBackupStrategy

# Fails the first $FAILURES calls, then succeeds; counts calls in $CALLS.
_FAKE_CLIENT = """\
#!/bin/sh
n=$(($(cat "$CALLS" 2>/dev/null || echo 0) + 1))
echo "$n" > "$CALLS"
[ "$n" -gt "$FAILURES" ]
"""


# Advances 100s per call, so the 120s deadline has passed by the second check.
_FAKE_DATE = """\
#!/bin/sh
now=$(cat "$CLOCK" 2>/dev/null || echo 0)
echo $((now + 100)) > "$CLOCK"
echo "$now"
"""


@pytest.mark.parametrize(
    ("strategy", "engine", "client", "dump"),
    [
        (MariadbBackupStrategy(), "mariadb", "mariadb", "pre-snapshot.sql"),
        (MongodbBackupStrategy(), "mongodb", "mongorestore", "pre-snapshot.archive"),
    ],
)
class TestRetriedDatabaseLoad:
    """Run the rendered restore script with fake clients in place of the database."""

    @staticmethod
    def _run(
        tmp_path: Path,
        strategy: BackupStrategy,
        client: str,
        dump: str,
        *,
        failures: int,
        fake_date: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], int]:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        shims = {client: _FAKE_CLIENT, "sleep": "#!/bin/sh\n"}
        if fake_date:
            shims["date"] = _FAKE_DATE
        for name, body in shims.items():
            shim = bin_dir / name
            shim.write_text(body)
            shim.chmod(0o755)
        (tmp_path / dump).touch()
        hooks = strategy.get_restore_hooks(
            namespace="test-ns",
            component_name="db",
            config={"backup_mount_path": str(tmp_path)},
        )
        result = subprocess.run(
            hooks[0].post[0].command,
            env={
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "CALLS": str(tmp_path / "calls"),
                "CLOCK": str(tmp_path / "clock"),
                "FAILURES": str(failures),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return result, int((tmp_path / "calls").read_text())

    def test_load_is_retried_until_it_succeeds(
        self,
        tmp_path: Path,
        strategy: BackupStrategy,
        engine: str,
        client: str,
        dump: str,
    ) -> None:
        result, calls = self._run(tmp_path, strategy, client, dump, failures=2)
        assert result.returncode == 0, result.stderr
        assert calls == 3
        assert f"{engine} restore attempt 2 failed; retrying" in result.stderr

    def test_load_fails_once_the_deadline_passes(
        self,
        tmp_path: Path,
        strategy: BackupStrategy,
        engine: str,
        client: str,
        dump: str,
    ) -> None:
        result, calls = self._run(
            tmp_path, strategy, client, dump, failures=1000, fake_date=True
        )
        assert result.returncode == 1
        assert calls == 2
        assert f"{engine} restore failed after 2 attempt(s)" in result.stderr


# Prints the arguments and the JVM settings that neo4j-admin gets.
_FAKE_NEO4J_ADMIN = """\
#!/bin/sh
echo "args=$*"
echo "heap=${HEAP_SIZE-unset}"
echo "java=${JAVA_TOOL_OPTIONS-unset}"
"""


@pytest.mark.parametrize(
    ("memory_max", "env", "heap", "java_options"),
    [
        pytest.param(
            "2147483648", {}, "128m", "-XX:ActiveProcessorCount=2", id="2Gi-limit"
        ),
        pytest.param(
            "8589934592", {}, "512m", "-XX:ActiveProcessorCount=2", id="8Gi-limit"
        ),
        pytest.param(
            "2147483648",
            {"HEAP_SIZE": "1g", "JAVA_TOOL_OPTIONS": "-Xss2m"},
            "1g",
            "-XX:ActiveProcessorCount=2 -Xss2m",
            id="settings-of-the-container-win",
        ),
        pytest.param("max", {}, "unset", "unset", id="no-limit"),
        pytest.param(None, {}, "unset", "unset", id="no-cgroup-v2-file"),
    ],
)
def test_neo4j_backup_sizes_neo4j_admin_for_the_memory_limit(
    tmp_path: Path,
    memory_max: str | None,
    env: dict[str, str],
    heap: str,
    java_options: str,
) -> None:
    for name, body in {
        "neo4j-admin": _FAKE_NEO4J_ADMIN,
        "sync": "#!/bin/sh\n",
    }.items():
        shim = tmp_path / name
        shim.write_text(body)
        shim.chmod(0o755)
    memory_max_file = tmp_path / "memory.max"
    if memory_max is not None:
        memory_max_file.write_text(f"{memory_max}\n")
    hooks = Neo4jBackupStrategy().get_hooks(
        namespace="test-ns",
        component_name="db",
        config={"backup_mount_path": "/backup"},
    )
    shell, flag, script = hooks[0].pre[0].command

    result = subprocess.run(
        [
            shell,
            flag,
            script.replace("/sys/fs/cgroup/memory.max", str(memory_max_file)),
        ],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "args=database backup --to-path=/backup neo4j",
        f"heap={heap}",
        f"java={java_options}",
    ]
