"""클라우드 구성(서버 3대) 제어 회귀 테스트: SSH·Nginx·원격 .env 는 모두 바꿔 끼워 실제 서버 없이 검증합니다."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from server_admin import cloud, operations as op
from server_admin.security import write_private, read_private


def ok(text=""):
    return SimpleNamespace(returncode=0, stdout=text, stderr="")


def fail(text="boom"):
    return SimpleNamespace(returncode=1, stdout="", stderr=text)


def cloud_config(**node1):
    nodes = {"node1": {"host": "172.31.29.2", "port": 8000, "enabled": True, "weight": 50},
             "node2": {"host": "172.31.18.163", "port": 8000, "enabled": True, "weight": 50}}
    nodes["node1"].update(node1)
    return {"provider": "cloud", "load_balancer": "nginx", "ssh_user": "ubuntu", "drain_timeout_seconds": 15, "nodes": nodes}


class CloudUnitTest(unittest.TestCase):
    def test_validate_rejects_bad_host_user_and_nodes(self):
        cloud.validate(cloud_config(), op.NODES)
        for bad in (cloud_config(host="1.2.3.4;rm -rf /"), cloud_config(host=""), cloud_config(port=22), cloud_config(weight=101)):
            with self.assertRaises(cloud.CloudError):
                cloud.validate(bad, op.NODES)
        bad = cloud_config(); bad["ssh_user"] = "root;id"
        with self.assertRaises(cloud.CloudError):
            cloud.validate(bad, op.NODES)
        bad = cloud_config(); del bad["nodes"]["node2"]
        with self.assertRaises(cloud.CloudError):
            cloud.validate(bad, op.NODES)

    def test_nginx_marks_excluded_node_down_and_hides_internal_path(self):
        text = cloud.render_nginx(cloud_config(enabled=False))
        self.assertIn("server 172.31.29.2:8000 weight=50 down;", text)
        self.assertIn("server 172.31.18.163:8000 weight=50;", text)
        self.assertIn("location /__node/", text)
        self.assertIn(cloud.ACCESS_LOG, text)
        self.assertIn('set $rag_origin "http://rag.internal";', text)
        self.assertIn("weight=1 down", cloud.render_nginx(cloud_config(weight=0)))   # 가중치 0 은 down

    def test_apply_nginx_refuses_all_down_and_rolls_back_on_test_failure(self):
        config = cloud_config(enabled=False); config["nodes"]["node2"]["weight"] = 0
        with mock.patch.object(cloud, "_run") as run:
            with self.assertRaises(cloud.CloudError):
                cloud.apply_nginx(config)
            run.assert_not_called()
        calls = []
        def fake(args, **kw):
            calls.append(args)
            return fail("emerg") if args[:3] == ["sudo", "-n", "nginx"] else ok()
        with mock.patch.object(cloud, "_run", side_effect=fake):
            with self.assertRaises(cloud.CloudError) as error:
                cloud.apply_nginx(cloud_config())
        self.assertIn("되돌렸습니다", str(error.exception))
        self.assertTrue(any(c[:4] == ["sudo", "-n", "install", "-m"] and c[-1] == cloud.NGINX_CONF and "previous" in c[-2] for c in calls))
        self.assertFalse(any("reload" in c for c in calls))

    def test_service_uses_fixed_remote_command(self):
        with mock.patch.object(cloud, "_run", return_value=ok()) as run:
            cloud.service(cloud_config(), "node2", "restart")
        args = run.call_args.args[0]
        self.assertEqual(args[-6:], ["ubuntu@172.31.18.163", "sudo", "-n", "systemctl", "restart", "rag-chat"])
        self.assertIn("BatchMode=yes", args)
        with self.assertRaises(cloud.CloudError):
            cloud.service(cloud_config(), "node1", "rm")

    def test_remote_env_sends_key_by_stdin_only(self):
        key = "K" * 40
        with mock.patch.object(cloud, "_run", return_value=ok("OK")) as run:
            cloud.set_remote_env(cloud_config(), "node1", {"DATA_VERSION": "v2", "HMAC_KEY": key})
        self.assertNotIn(key, " ".join(run.call_args.args[0]))
        self.assertIn(key, run.call_args.kwargs["input_text"])
        with self.assertRaises(cloud.CloudError):
            cloud.set_remote_env(cloud_config(), "node1", {"POSTGRES_PASSWORD": "x"})

    def test_records_map_upstream_to_node(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "rag.log")
            now = time.time()
            lines = [{"t": now, "up": "172.31.29.2:8000", "version": "v1", "uri": "/api/chat", "method": "POST", "status": 200, "rt": 1.25},
                     {"t": now, "up": "172.31.29.2:8000, 172.31.18.163:8000", "version": "v2", "uri": "/login", "method": "GET", "status": 200, "rt": 0.01},
                     {"t": now - 99999, "up": "x", "version": "", "uri": "/", "method": "GET", "status": 200, "rt": 0}]
            Path(path).write_text("\n".join(json.dumps(l) for l in lines) + "\nnot json\n", encoding="utf-8")
            rows = cloud.records(cloud_config(), now - 60, path)
        self.assertEqual([(r["node"], r["kind"], r["ms"]) for r in rows], [("node1", "chat", 1250), ("node2", "page", 10)])


class CloudOperationsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.environment = mock.patch.dict(os.environ, {"SERVER_ADMIN_STATE_DIR": self.directory.name})
        self.environment.start()
        write_private("operations.json", cloud_config())

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def test_settings_accepts_cloud(self):
        self.assertTrue(op.is_cloud())
        self.assertTrue(op.managed("node1"))

    def test_routing_applies_nginx_before_saving(self):
        with mock.patch.object(op, "healthy", return_value=True), mock.patch.object(cloud, "apply_nginx") as apply:
            op.set_routing("node1", enabled=False)
        self.assertFalse(apply.call_args.args[0]["nodes"]["node1"]["enabled"])
        self.assertFalse(read_private("operations.json")["nodes"]["node1"]["enabled"])
        with mock.patch.object(op, "healthy", return_value=True), mock.patch.object(cloud, "apply_nginx", side_effect=cloud.CloudError("x")):
            with self.assertRaises(op.OperationError):
                op.set_routing("node2", weight=10)
        self.assertEqual(read_private("operations.json")["nodes"]["node2"]["weight"], 50)   # 실패하면 저장하지 않음

    def test_last_healthy_server_is_protected(self):
        write_private("operations.json", cloud_config(enabled=False))
        with mock.patch.object(op, "healthy", return_value=True), mock.patch.object(cloud, "apply_nginx") as apply:
            with self.assertRaises(op.OperationError):
                op.set_routing("node2", enabled=False)
        apply.assert_not_called()

    def test_restart_drains_then_restarts_and_restores_traffic(self):
        events, active = [], iter([2, 1, 0])
        def node_json(node, path, timeout=1, data=None):
            return {"active": next(active)} if path == "/__node/active" else {"data_version": "v1"}
        with mock.patch.object(op, "node_json", side_effect=node_json), \
             mock.patch.object(op, "healthy", side_effect=lambda n: events.count(("service", n, "stop")) == events.count(("service", n, "start"))), \
             mock.patch.object(cloud, "apply_nginx", side_effect=lambda c: events.append(("nginx", c["nodes"]["node1"]["enabled"]))), \
             mock.patch.object(cloud, "service", side_effect=lambda c, n, a: events.append(("service", n, a))), \
             mock.patch.object(cloud, "wait", side_effect=lambda pred, s, step=1.0: pred()), \
             mock.patch.object(op, "audit"), mock.patch.object(time, "sleep"):
            op.control("node1", "restart", "node1:restart")
        self.assertEqual(events, [("nginx", False), ("service", "node1", "stop"), ("service", "node1", "start"), ("nginx", True)])

    def test_drain_timeout_keeps_node_excluded(self):
        write_private("operations.json", {**cloud_config(), "drain_timeout_seconds": 15})
        with mock.patch.object(op, "node_json", return_value={"active": 1}), mock.patch.object(op, "healthy", return_value=True), \
             mock.patch.object(cloud, "apply_nginx"), mock.patch.object(cloud, "service") as service, mock.patch.object(op, "audit"), \
             mock.patch.object(time, "sleep"), mock.patch.object(time, "monotonic", side_effect=itertools_count()):
            with self.assertRaises(op.DrainDeferred):
                op.control("node1", "stop", "node1:stop")
        service.assert_not_called()
        self.assertFalse(read_private("operations.json")["nodes"]["node1"]["enabled"])

    def test_unknown_active_status_never_stops_server(self):
        for invalid in (None, {}, {"active": None}, {"active": False},
                        {"active": -1}, {"active": "0"}):
            with self.subTest(status=invalid):
                write_private("operations.json", cloud_config())
                with mock.patch.object(op, "node_json", return_value=invalid), \
                     mock.patch.object(op, "healthy", return_value=True), \
                     mock.patch.object(cloud, "apply_nginx"), \
                     mock.patch.object(cloud, "service") as service, \
                     mock.patch.object(op, "audit"), mock.patch.object(time, "sleep"), \
                     mock.patch.object(time, "monotonic", side_effect=itertools_count()):
                    with self.assertRaises(op.DrainDeferred):
                        op.control("node1", "stop", "node1:stop")
                service.assert_not_called()
                self.assertFalse(read_private("operations.json")["nodes"]["node1"]["enabled"])

    def test_drain_recovers_after_temporary_status_timeout(self):
        with mock.patch.object(op, "node_json", side_effect=[None, {"active": 1}, {"active": 0}]), \
             mock.patch.object(op, "healthy", return_value=True), \
             mock.patch.object(cloud, "apply_nginx"), mock.patch.object(time, "sleep"):
            op.drain("node1")
        self.assertFalse(read_private("operations.json")["nodes"]["node1"]["enabled"])

    def test_setup_checks_ssh_and_applies_nginx(self):
        write_private("operations.json", {"provider": "local"})
        with mock.patch.object(cloud, "check_node") as check, mock.patch.object(cloud, "apply_nginx") as apply, mock.patch.object(op, "audit"):
            config = op.setup_cloud({"node1": "172.31.29.2", "node2": "172.31.18.163"}, "ubuntu")
        self.assertEqual(check.call_count, 2)
        apply.assert_called_once()
        self.assertEqual(read_private("operations.json")["nodes"]["node2"]["host"], "172.31.18.163")
        self.assertEqual(config["provider"], "cloud")
        with self.assertRaises(op.OperationError):
            op.setup_cloud({"node1": "172.31.29.2"}, "ubuntu")

    def test_status_shows_addresses(self):
        with mock.patch.object(op, "node_json", return_value={"active": 0, "requests": 3}), mock.patch.object(op, "healthy", return_value=True), \
             mock.patch.object(cloud, "nginx_running", return_value=True):
            status = op.operational_status()
        self.assertEqual(status["provider"], "cloud")
        self.assertEqual(status["nodes"][0]["address"], "172.31.29.2:8000")
        self.assertEqual(status["load_balancer"]["port"], 80)


def itertools_count():
    import itertools
    return itertools.count(0, 5)


class DataVersionCloudTest(unittest.TestCase):
    def setUp(self):
        from server_admin import data_versions as dvm
        self.dvm = dvm
        self.directory = tempfile.TemporaryDirectory()
        self.environment = mock.patch.dict(os.environ, {"SERVER_ADMIN_STATE_DIR": self.directory.name})
        self.environment.start()
        write_private("operations.json", cloud_config())

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def _registry(self, rows):
        engine = mock.MagicMock()
        return mock.patch.object(self.dvm, "_engine", return_value=engine), mock.patch.object(self.dvm, "_registry", return_value=rows)

    def test_switch_writes_remote_env_then_restarts(self):
        dvm = self.dvm
        dvm._save_key("v2", "N" * 40)
        e, r = self._registry([{"version": "v2", "status": "READY"}])
        with e, r, mock.patch.object(dvm, "_env_file", return_value={"HMAC_KEY": "O" * 40, "DATA_VERSION": "v1"}), \
             mock.patch.object(cloud, "set_remote_env") as remote, mock.patch.object(op, "control") as control, \
             mock.patch.object(dvm, "running_version", return_value="v2"), mock.patch.object(dvm, "audit"):
            result = dvm.switch("node1", "v2")
        remote.assert_called_once_with(mock.ANY, "node1", {"DATA_VERSION": "v2", "HMAC_KEY": "N" * 40})
        control.assert_called_once_with("node1", "restart", "node1:restart")
        self.assertEqual(result["running"], "v2")
        self.assertEqual(dvm.assignments()["node1"], "v2")

    def test_switch_failure_restores_previous_env(self):
        dvm = self.dvm
        dvm._save_key("v2", "N" * 40)
        e, r = self._registry([{"version": "v2", "status": "READY"}])
        calls = []
        def control(node, action, confirmation):
            calls.append(action)
            if len(calls) == 1:
                raise op.OperationError("기동 실패")
        with e, r, mock.patch.object(dvm, "_env_file", return_value={"HMAC_KEY": "O" * 40, "DATA_VERSION": "v1"}), \
             mock.patch.object(cloud, "set_remote_env") as remote, mock.patch.object(op, "control", side_effect=control), \
             mock.patch.object(dvm, "audit"):
            with self.assertRaises(dvm.DataVersionUIError):
                dvm.switch("node1", "v2")
        self.assertEqual(remote.call_args_list[-1].args[2], {"DATA_VERSION": "v1", "HMAC_KEY": "O" * 40})
        self.assertEqual(calls, ["restart", "restart"])
        self.assertIsNone(dvm.assignments().get("node1"))

    def test_build_source_from_env(self):
        dvm = self.dvm
        with mock.patch.object(dvm, "_env_file", return_value={}):
            self.assertEqual(dvm._source_args(), ([], []))
        with mock.patch.object(dvm, "_env_file", return_value={"DV_SOURCE_DATA": "no/such/file.jsonl"}):
            with self.assertRaises(dvm.DataVersionUIError):
                dvm._source_args()
        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as handle:
            path = handle.name
        try:
            with mock.patch.object(dvm, "_env_file", return_value={"DV_SOURCE_DATA": path}):
                self.assertEqual(dvm._source_args(), (["--data", path], ["--source", path]))
        finally:
            os.unlink(path)


class RemoteEnvTest(unittest.TestCase):
    def test_only_two_keys_and_backup(self):
        from server_admin import remote_env
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as state:
            env = Path(repo) / ".env"
            env.write_text("POSTGRES_PASSWORD=p\nHMAC_KEY=" + "O" * 40 + "\nDATA_VERSION=v1\n", encoding="utf-8")
            with mock.patch.object(remote_env, "REPO", Path(repo)), mock.patch.dict(os.environ, {"SERVER_ADMIN_STATE_DIR": state}), \
                 mock.patch("sys.stdin", SimpleNamespace(read=lambda n: json.dumps({"DATA_VERSION": "v2", "HMAC_KEY": "N" * 40}))), \
                 mock.patch("builtins.print"):
                remote_env.main()
            text = env.read_text(encoding="utf-8")
            self.assertIn("DATA_VERSION=v2", text)
            self.assertIn("HMAC_KEY=" + "N" * 40, text)
            self.assertIn("POSTGRES_PASSWORD=p", text)
            self.assertEqual(len(list((Path(state) / "env_backups").iterdir())), 1)
            for bad in ({"POSTGRES_PASSWORD": "x"}, {"HMAC_KEY": "short"}, {"DATA_VERSION": "v1;rm"}):
                with mock.patch.object(remote_env, "REPO", Path(repo)), mock.patch.dict(os.environ, {"SERVER_ADMIN_STATE_DIR": state}), \
                     mock.patch("sys.stdin", SimpleNamespace(read=lambda n, b=bad: json.dumps(b))):
                    with self.assertRaises(SystemExit):
                        remote_env.main()


if __name__ == "__main__":
    unittest.main()
