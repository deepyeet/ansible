"""A3 agent_desktop role tests (static + template render)."""
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CTX = {"agent_desktop_user": "muse", "agent_desktop_display": ":90",
       "agent_desktop_width": 1600, "agent_desktop_height": 1000,
       "agent_desktop_server": "xvfb",
       "agent_desktop_vnc_bind": "127.0.0.1"}


def render(rel, **over):
    import jinja2
    env = jinja2.Environment(keep_trailing_newline=True, trim_blocks=True)
    return env.from_string((ROOT / rel).read_text()).render(
        **{**CTX, **over})


class AgentDesktopTests(unittest.TestCase):
    def test_playbook_and_group_vars(self):
        play = yaml.safe_load((ROOT / "playbooks/juju-vm.yml").read_text())
        self.assertEqual(play[0]["hosts"], "juju_vm")
        roles = [r["role"] for r in play[0]["roles"]]
        self.assertEqual(roles, ["dev_toolchain", "agent_desktop",
                                 "remote_mcp"])
        gv = yaml.safe_load(
            (ROOT / "group_vars/juju_vm/vars.yml").read_text())
        inst = gv["remote_mcp_instances"][0]
        self.assertEqual(inst["hardening"], "dev")
        self.assertEqual(inst["disabled_tools"],
                         ["gpu_status", "docker_ps", "docker_logs",
                          "docker_inspect", "docker_control",
                          "docker_stats"])
        self.assertTrue(inst["desktop_socket"].endswith(
            "/deskgw/desktop.sock"))
        self.assertFalse(inst["legacy_migration"])
        self.assertNotIn("uid", inst)
        # Clean VM identity (P1): not the deleted WSL juju-muse node.
        self.assertEqual(inst["hostname"], "juju-vm-mcp")
        self.assertEqual(inst["tags"], "tag:res-mcp")

    def test_inventory_host(self):
        inv = yaml.safe_load((ROOT / "inventory.yml").read_text())
        host = inv["all"]["hosts"]["juju_vm"]
        self.assertEqual(host["ansible_user"], "root")
        self.assertIn("juju_vm", inv["all"]["children"])

    def test_tasks_shared_release_and_restart_scope(self):
        text = (ROOT / "roles/agent_desktop/tasks/main.yml").read_text()
        for part in ("release_check", "release_install",
                     "release_activate"):
            self.assertIn(f"tasks_from: {part}", text)
        # deskgw-only change restarts deskgw-desktop only.
        self.assertIn("deskgw_release_extract.changed", text)
        self.assertNotIn("restart, agent-xserver", text.split(
            "Restart deskgw-desktop on release change only")[1])
        # No sudo/docker for muse (dev-hardening MCP exec != root).
        self.assertIn("for g in sudo docker", text)
        self.assertIn('gpasswd -d "{{ agent_desktop_user }}"', text)
        self.assertIn("/etc/sudoers.d/90-cloud-init-users", text)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_xvfb_unit(self):
        unit = render(
            "roles/agent_desktop/templates/agent-xserver.service.j2")
        self.assertIn("/usr/bin/Xvfb :90 -screen 0 1600x1000x24",
                      unit)
        self.assertIn("-nolisten tcp", unit)
        self.assertIn("RuntimeDirectoryMode=0700", unit)
        self.assertNotIn("Xvnc", unit)
        # Ordering cycle at boot deleted deskgw-desktop/start live.
        self.assertNotIn("After=default.target", unit)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_xvnc_unit(self):
        unit = render(
            "roles/agent_desktop/templates/agent-xserver.service.j2",
            agent_desktop_server="xvnc")
        self.assertIn("/usr/bin/Xvnc :90", unit)
        self.assertIn("-rfbunixpath %t/agent-xserver/vnc.sock", unit)
        self.assertIn("-rfbport -1", unit)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_desktop_service_unit(self):
        unit = render(
            "roles/agent_desktop/templates/deskgw-desktop.service.j2")
        self.assertIn("python3 -P -m deskgw desktop", unit)
        self.assertIn("--socket %t/deskgw/desktop.sock", unit)
        self.assertIn("WorkingDirectory=/opt/deskgw/current", unit)


if __name__ == "__main__":
    unittest.main()
