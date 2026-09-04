from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from autodl_research_pilot.remote import (  # noqa: E402
    RemoteInspectionError,
    SSHConnection,
    connection_from_developer_pro,
    connection_from_elastic_containers,
    connection_from_payload,
    inspect_runtime,
)


class FakeProClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def pro_instance_snapshot(self, instance_uuid, *, reveal_secrets=False):
        self.calls.append((instance_uuid, reveal_secrets))
        return self.payload


class FakeElasticClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def enterprise_list_containers(self, request, *, reveal_secrets=False):
        self.calls.append((dict(request), reveal_secrets))
        return self.payload


class FakeSession:
    def __init__(
        self,
        *,
        python_payload=None,
        python_available=True,
        shell_free=500,
        network_fail=False,
    ):
        self.python_payload = python_payload
        self.python_available = python_available
        self.shell_free = shell_free
        self.network_fail = network_fail
        self.commands = []
        self.closed = False

    def run(self, command, *, timeout=None):
        self.commands.append((command, timeout))
        if command.startswith("for p in "):
            return "/usr/bin/python3\n" if self.python_available else "NONE\n"
        if "pynvml" in command:
            if self.python_payload is None:
                raise RuntimeError("python metrics unavailable")
            return json.dumps(self.python_payload)
        if "getconf _NPROCESSORS_ONLN" in command:
            return (
                "logical_count=16\naffinity_cores=16\nload_one=1.5\nload_five=1.0\n"
                "load_fifteen=0.5\nhost_memory_total_bytes=68719476736\n"
                "host_memory_available_bytes=51539607552\n"
            )
        if "df -P -B1" in command:
            return (
                "kind=directory\ntotal_bytes=999999999999\n"
                f"free_bytes={self.shell_free}\ninodes_total=1000000\n"
                "inodes_free=900000\n"
            )
        if command.startswith("nvidia-smi"):
            return "0, NVIDIA RTX, 24576, 4096, 73, 245.5, 67\n"
        if command.startswith("curl "):
            if self.network_fail:
                raise RuntimeError("route unavailable")
            return "__AUTODL_PILOT_NETWORK__206\t1048576\t5242880\t0.2"
        if command.startswith("bash -lc ") and "/etc/network_turbo" in command:
            if self.network_fail:
                raise RuntimeError("route unavailable")
            return "__AUTODL_PILOT_NETWORK__206\t1048576\t10485760\t0.1"
        raise AssertionError(f"unexpected fixed probe: {command[:80]}")

    def close(self):
        self.closed = True


def python_metrics(*, workdir_free=500):
    return {
        "cpu": {"logical_count": 32},
        "load": {"one": 2.0, "five": 1.5, "fifteen": 1.0},
        "memory": {
            "total_bytes": 128 * 1024**3,
            "available_bytes": 96 * 1024**3,
        },
        "filesystems": [
            {
                "label": "root",
                "path": "/",
                "exists": True,
                "is_dir": True,
                "total_bytes": 10_000,
                "free_bytes": 1_000,
                "inodes_total": 100,
                "inodes_free": 90,
                "device_id": 1,
            },
            {
                "label": "data",
                "path": "/root/autodl-tmp",
                "exists": True,
                "is_dir": True,
                "total_bytes": 20_000,
                "free_bytes": 2_000,
                "inodes_total": 200,
                "inodes_free": 180,
                "device_id": 2,
            },
            {
                "label": "shared_fs",
                "path": "/root/autodl-fs",
                "exists": True,
                "is_dir": True,
                "total_bytes": 30_000,
                "free_bytes": 3_000,
                "inodes_total": 300,
                "inodes_free": 270,
                "device_id": 3,
            },
            {
                "label": "workdir",
                "path": "/workspace",
                "exists": True,
                "is_dir": True,
                "total_bytes": 999_999_999,
                "free_bytes": workdir_free,
                "inodes_total": 400,
                "inodes_free": 360,
                "device_id": 1,
            },
        ],
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA RTX PRO",
                "memory_total_bytes": 96 * 1024**3,
                "memory_used_bytes": 12 * 1024**3,
                "utilization_gpu_percent": 82.0,
                "power_watts": 301.2,
                "temperature_c": 69.0,
                "source": "pynvml",
            }
        ],
    }


class RemoteConnectionTests(unittest.TestCase):
    def test_developer_snapshot_is_requested_with_reveal_secrets_and_never_exposed(self):
        secret = "ROOT_PASSWORD_SECRET"
        client = FakeProClient(
            {
                "uuid": "pro-one",
                "root_password": secret,
                "connection": {"nodes": [{"proxy_host": "pro.example", "ssh_port": 2022}]},
            }
        )
        connection = connection_from_developer_pro(client, "pro-one")
        self.assertEqual(client.calls, [("pro-one", True)])
        self.assertEqual(connection.password, secret)
        self.assertEqual(connection.host, "pro.example")
        self.assertEqual(connection.port, 2022)
        self.assertNotIn(secret, repr(connection))
        self.assertNotIn(secret, json.dumps(connection.public()))

    def test_official_pro_snapshot_without_uuid_uses_requested_instance_identity(self):
        client = FakeProClient(
            {
                "proxy_host": "pro.example",
                "ssh_port": 2022,
                "root_password": "SECRET",
            }
        )
        connection = connection_from_developer_pro(client, "pro-requested")

        self.assertEqual(connection.resource_id, "pro-requested")
        self.assertEqual((connection.host, connection.port), ("pro.example", 2022))

    def test_elastic_container_list_parses_ssh_command_and_selects_exact_container(self):
        client = FakeElasticClient(
            {
                "list": [
                    {
                        "container_uuid": "container-one",
                        "info": {
                            "root_password": "ONE_SECRET",
                            "ssh_command": "ssh -p 2201 root@one.example",
                        },
                    },
                    {
                        "container_uuid": "container-two",
                        "info": {
                            "root_password": "TWO_SECRET",
                            "ssh_command": "ssh user@two.example -p 2202",
                        },
                    },
                ]
            }
        )
        connection = connection_from_elastic_containers(
            client,
            {"deployment_uuid": "deployment-one"},
            container_uuid="container-two",
        )
        self.assertEqual(client.calls, [({"deployment_uuid": "deployment-one"}, True)])
        self.assertEqual((connection.host, connection.port, connection.username), ("two.example", 2202, "user"))
        self.assertEqual(connection.password, "TWO_SECRET")
        self.assertEqual(connection.resource_id, "container-two")

    def test_ambiguous_or_password_free_payload_is_rejected(self):
        with self.assertRaisesRegex(RemoteInspectionError, "exactly one"):
            connection_from_payload(
                {"list": [{"host": "one", "ssh_port": 22}, {"host": "two", "ssh_port": 22}]},
                source="fixture",
            )


class RuntimeInspectionTests(unittest.TestCase):
    def connection(self):
        return SSHConnection(
            host="worker.example",
            port=2200,
            password="SSH_PASSWORD_SECRET",
            source="fixture",
            resource_id="worker-one",
        )

    def test_python_metrics_cover_runtime_and_actual_free_space(self):
        payload = python_metrics(workdir_free=500)
        payload["autopanel"] = {
            "cpu_usage_percent": 41.5,
            "memory_usage_mib": 2048,
            "gpu_list": [{"index": 0, "utilization": 82}],
        }
        session = FakeSession(python_payload=payload)
        result = inspect_runtime(
            self.connection(),
            expected_workdir="/workspace",
            required_free_bytes=400,
            session_factory=lambda _connection: session,
        )
        self.assertTrue(result["preflight_ok"])
        self.assertEqual(result["cpu"]["logical_count"], 32)
        self.assertEqual(result["memory"]["available_bytes"], 96 * 1024**3)
        self.assertEqual(result["gpus"][0]["source"], "pynvml")
        self.assertEqual(result["gpus"][0]["power_watts"], 301.2)
        self.assertEqual(result["autopanel"]["cpu_usage_percent"], 41.5)
        self.assertEqual(result["capacity"]["actual_free_bytes"], 500)
        self.assertFalse(result["capacity"]["uses_provider_nominal_total"])
        self.assertFalse(result["network"]["enabled"])
        self.assertTrue(session.closed)
        self.assertNotIn("SSH_PASSWORD_SECRET", json.dumps(result))

    def test_provider_client_entrypoint_resolves_connection_in_memory(self):
        client = FakeProClient(
            {
                "uuid": "pro-one",
                "root_password": "PROVIDER_PASSWORD",
                "proxy_host": "worker.example",
                "ssh_port": 2200,
            }
        )
        session = FakeSession(python_payload=python_metrics())
        result = inspect_runtime(
            client,
            "pro",
            "pro-one",
            required_free_bytes=None,
            session_factory=lambda connection: session,
        )
        self.assertTrue(result["preflight_ok"])
        self.assertEqual(client.calls, [("pro-one", True)])
        self.assertNotIn("PROVIDER_PASSWORD", json.dumps(result))

    def test_actual_free_shortfall_blocks_even_when_nominal_total_is_large(self):
        session = FakeSession(python_payload=python_metrics(workdir_free=50))
        result = inspect_runtime(
            self.connection(),
            expected_workdir="/workspace",
            required_free_bytes=100,
            session_factory=lambda _connection: session,
        )
        self.assertFalse(result["preflight_ok"])
        self.assertEqual(result["blockers"], ["actual_free_bytes_below_requirement"])
        workdir = next(row for row in result["filesystems"] if row["path"] == "/workspace")
        self.assertGreater(workdir["total_bytes"], 100)

    def test_missing_python_uses_shell_proc_df_and_nvidia_smi_fallback(self):
        session = FakeSession(python_available=False, shell_free=800)
        result = inspect_runtime(
            self.connection(),
            expected_workdir="/workspace",
            required_free_bytes=700,
            session_factory=lambda _connection: session,
        )
        self.assertTrue(result["preflight_ok"])
        self.assertFalse(result["python"]["available"])
        self.assertFalse(result["python"]["metrics_probe_used"])
        self.assertEqual(result["cpu"]["logical_count"], 16)
        self.assertEqual(result["gpus"][0]["source"], "nvidia-smi")
        self.assertEqual(result["gpus"][0]["memory_total_bytes"], 24576 * 1024**2)
        self.assertEqual(result["filesystems"][0]["inodes_free"], 900000)
        self.assertTrue(any("df -P -B1" in command for command, _ in session.commands))

    def test_shell_fallback_uses_cgroup_and_affinity_limits(self):
        class CgroupSession(FakeSession):
            def run(self, command, *, timeout=None):
                if "getconf _NPROCESSORS_ONLN" in command:
                    return (
                        "logical_count=128\naffinity_cores=8\n"
                        "cpu_quota=400000\ncpu_period=100000\n"
                        "host_memory_total_bytes=549755813888\n"
                        "host_memory_available_bytes=500000000000\n"
                        "memory_limit=34359738368\nmemory_current=8589934592\n"
                        "load_one=1\nload_five=1\nload_fifteen=1\n"
                    )
                return super().run(command, timeout=timeout)

        session = CgroupSession(python_available=False)
        result = inspect_runtime(
            self.connection(), session_factory=lambda _connection: session
        )

        self.assertEqual(result["cpu"]["effective_cores"], 4)
        self.assertEqual(result["memory"]["total_bytes"], 32 * 1024**3)
        self.assertEqual(result["memory"]["available_bytes"], 24 * 1024**3)

    def test_autopanel_without_total_vram_still_reads_nvidia_capacity(self):
        payload = python_metrics()
        payload["gpus"] = [
            {
                "index": 0,
                "memory_used_bytes": 4 * 1024**3,
                "utilization_gpu_percent": 73,
                "source": "autopanel",
            }
        ]
        session = FakeSession(python_payload=payload)
        result = inspect_runtime(
            self.connection(),
            session_factory=lambda _connection: session,
        )

        self.assertEqual(result["gpus"][0]["source"], "nvidia-smi")
        self.assertEqual(result["gpus"][0]["memory_total_bytes"], 24576 * 1024**2)

    def test_network_probe_is_optional_and_bounded(self):
        session = FakeSession(python_payload=python_metrics())
        result = inspect_runtime(
            self.connection(),
            expected_workdir="/workspace",
            network_probe_url="https://huggingface.co/config.json",
            network_probe_seconds=5,
            session_factory=lambda _connection: session,
        )
        self.assertTrue(result["network"]["ok"])
        self.assertEqual(result["network"]["origin"], "https://huggingface.co")
        self.assertEqual(result["network"]["http_status"], 206)
        self.assertEqual(result["network"]["selected_route"], "network_turbo")
        self.assertEqual(set(result["network"]["routes"]), {"direct", "network_turbo"})
        curl_commands = [
            command
            for command, _ in session.commands
            if command.startswith("curl ") or command.startswith("bash -lc ")
        ]
        self.assertEqual(len(curl_commands), 2)
        self.assertTrue(all("--max-time 5" in command for command in curl_commands))

    def test_network_request_without_explicit_source_does_not_probe_huggingface(self):
        session = FakeSession(python_payload=python_metrics())
        result = inspect_runtime(
            self.connection(),
            network=True,
            session_factory=lambda _connection: session,
        )

        self.assertFalse(result["network"]["enabled"])
        self.assertEqual(result["network"]["reason"], "network_probe_url_required")
        self.assertFalse(result["preflight_ok"])
        self.assertIn("network_probe_url_required", result["blockers"])
        self.assertFalse(
            any(
                command.startswith("curl ") or command.startswith("bash -lc ")
                for command, _ in session.commands
            )
        )

    def test_requested_network_with_no_working_route_blocks_preflight(self):
        session = FakeSession(python_payload=python_metrics(), network_fail=True)
        result = inspect_runtime(
            self.connection(),
            network=True,
            network_probe_url="https://huggingface.co/robots.txt",
            session_factory=lambda _connection: session,
        )

        self.assertFalse(result["preflight_ok"])
        self.assertIn("network_probe_failed", result["blockers"])

    def test_each_supported_source_is_probed_and_any_failure_blocks(self):
        class PerSourceSession(FakeSession):
            def run(self, command, *, timeout=None):
                if (
                    (command.startswith("curl ") or command.startswith("bash -lc "))
                    and "pypi.org" in command
                ):
                    self.commands.append((command, timeout))
                    raise RuntimeError("PyPI route unavailable")
                return super().run(command, timeout=timeout)

        session = PerSourceSession(python_payload=python_metrics())
        result = inspect_runtime(
            self.connection(),
            network=True,
            network_probe_urls={
                "huggingface": "https://huggingface.co/robots.txt",
                "pypi": "https://pypi.org/simple/pip/",
            },
            required_network_sources=("huggingface", "pypi"),
            session_factory=lambda _connection: session,
        )

        self.assertFalse(result["preflight_ok"])
        self.assertIn("network_probe_failed", result["blockers"])
        self.assertEqual(result["network"]["failed_sources"], ["pypi"])
        self.assertTrue(result["network"]["sources"]["huggingface"]["ok"])
        self.assertFalse(result["network"]["sources"]["pypi"]["ok"])

    def test_unknown_required_secondary_source_is_explicit_and_blocks(self):
        session = FakeSession(python_payload=python_metrics())
        result = inspect_runtime(
            self.connection(),
            network=True,
            network_probe_urls={
                "huggingface": "https://huggingface.co/robots.txt",
            },
            required_network_sources=("huggingface", "private-object-store"),
            session_factory=lambda _connection: session,
        )

        self.assertFalse(result["preflight_ok"])
        self.assertIn("network_probe_url_required", result["blockers"])
        self.assertEqual(
            result["network"]["missing_sources"], ["private-object-store"]
        )

    def test_explicit_private_source_url_can_satisfy_required_probe(self):
        session = FakeSession(python_payload=python_metrics())
        result = inspect_runtime(
            self.connection(),
            network=True,
            network_probe_urls={
                "huggingface": "https://huggingface.co/robots.txt",
                "private-object-store": "https://data.example.test/probe.bin",
            },
            required_network_sources=("huggingface", "private-object-store"),
            session_factory=lambda _connection: session,
        )

        self.assertTrue(result["preflight_ok"])
        self.assertEqual(result["network"]["missing_sources"], [])
        self.assertTrue(
            result["network"]["sources"]["private-object-store"]["ok"]
        )

    def test_network_probe_rejects_credential_bearing_url_before_ssh(self):
        created = []
        with self.assertRaisesRegex(ValueError, "credential-free"):
            inspect_runtime(
                self.connection(),
                network_probe_url="https://user:secret@example.test/file",
                session_factory=lambda connection: created.append(connection),
            )
        self.assertEqual(created, [])

    def test_session_factory_failure_is_redacted(self):
        def fail(_connection):
            raise RuntimeError("SSH_PASSWORD_SECRET")

        with self.assertRaises(RemoteInspectionError) as captured:
            inspect_runtime(self.connection(), session_factory=fail)
        self.assertNotIn("SSH_PASSWORD_SECRET", str(captured.exception))


if __name__ == "__main__":
    unittest.main()
