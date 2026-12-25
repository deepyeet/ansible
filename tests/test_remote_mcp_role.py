"""A2 remote_mcp role tests: template rendering + anonymity.

Strict hardening renders as before A2 except StartLimit* moved
to [Unit] (systemd ignored them in [Service], observed live); dev profile and optional config keys only
appear when set. No literal tag: values with a person's name in
the role -- name-bearing callers come from vault variables.
"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

OLD_UNIT = """[Unit]
Description=remote-mcp (native MCP tools as user muse, tsnet node pi-muse)
StartLimitIntervalSec=300
StartLimitBurst=10
[Service]
Type=simple
ExecStart=/usr/local/bin/remote-mcp --hostname pi-muse --tags tag:pi-muse
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=%h -/mnt/expansion/muse
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
UMask=0077
[Install]
WantedBy=default.target
"""

PI_INSTANCE = {
    "user": "muse", "uid": 1001, "hostname": "pi-muse",
    "tags": "tag:pi-muse",
    "allowed_callers": ["node:muse.tail1d4696.ts.net"],
    "token_sha256_var": "vault_remote_mcp_token_sha256",
    "read_write_paths": "%h -/mnt/expansion/muse",
}
VM_INSTANCE = {
    "user": "muse", "hostname": "juju-vm-mcp", "tags": "tag:res-mcp",
    "allowed_callers": ["node:muse.tail1d4696.ts.net"],
    "token_sha256_var": "vault_remote_mcp_vm_token_sha256",
    "read_write_paths": "%h", "hardening": "dev",
    "disabled_tools": ["gpu_status", "docker_ps"],
    "desktop_socket": "/run/user/1000/deskgw/desktop.sock",
    "environment": {"DISPLAY": ":90"},
    "legacy_migration": False,
    "remove_dropins": ["10-tags.conf", "20-wave.conf"],
    "code_index": {"enabled": True},
    "lsp": {"enabled": True, "max_instances": 2},
}


def render(rel, instance, **extra):
    import jinja2
    env = jinja2.Environment(keep_trailing_newline=True, trim_blocks=True)
    env.filters["to_json"] = __import__("json").dumps
    env.globals["lookup"] = lambda kind, var: "a" * 64
    template = env.from_string((ROOT / rel).read_text())
    return template.render(instance=instance,
                           remote_mcp_binary="/usr/local/bin/remote-mcp",
                           **extra)


class RemoteMcpRoleTests(unittest.TestCase):
    def test_defaults_instances_empty(self):
        defaults = yaml.safe_load(
            (ROOT / "roles/remote_mcp/defaults/main.yml").read_text())
        self.assertEqual(defaults["remote_mcp_instances"], [])

    def test_no_name_bearing_tag_literals_in_role(self):
        for path in (ROOT / "roles/remote_mcp").rglob("*"):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn("principal-", text, str(path))

    def test_instance_tasks_uid_and_legacy_gates(self):
        text = (ROOT / "roles/remote_mcp/tasks/instance.yml").read_text()
        self.assertIn("instance.uid | default(omit)", text)
        self.assertIn("remote_mcp_instance_uid", text)
        self.assertEqual(
            text.count("instance.legacy_migration | default(true)"), 3)

    def test_dropin_removal_and_vm_pin(self):
        text = (ROOT / "roles/remote_mcp/tasks/instance.yml").read_text()
        self.assertIn("instance.remove_dropins | default([])", text)
        self.assertIn("remote_mcp_dropins.changed", text)
        group = yaml.safe_load(
            (ROOT / "group_vars/juju_vm/vars.yml").read_text())
        pin = group["remote_mcp_repo_commit"]
        self.assertRegex(pin, r"^[0-9a-f]{40}$")
        defaults = yaml.safe_load(
            (ROOT / "roles/remote_mcp/defaults/main.yml").read_text())
        # VM pin moves independently of the Pi role-default pin.
        self.assertNotEqual(pin, defaults["remote_mcp_repo_commit"])
        instance = group["remote_mcp_instances"][0]
        self.assertTrue(instance["code_index"]["enabled"])
        self.assertTrue(instance["lsp"]["enabled"])
        self.assertEqual(instance["remove_dropins"],
                         ["10-tags.conf", "20-wave.conf"])

    def test_main_no_role_wide_token_assert_gotoolchain(self):
        text = (ROOT / "roles/remote_mcp/tasks/main.yml").read_text()
        self.assertNotIn("vault_remote_mcp_token_sha256 | default", text)
        self.assertIn("GOTOOLCHAIN: auto", text)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_strict_unit_byte_identical(self):
        rendered = render(
            "roles/remote_mcp/templates/remote-mcp.service.j2",
            PI_INSTANCE)
        self.assertEqual(rendered, OLD_UNIT)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_dev_unit_and_config(self):
        unit = render("roles/remote_mcp/templates/remote-mcp.service.j2",
                      VM_INSTANCE)
        self.assertIn("UMask=0022", unit)
        self.assertIn("KillMode=mixed", unit)
        self.assertIn("Environment=DISPLAY=:90", unit)
        self.assertNotIn("ProtectSystem", unit)
        self.assertNotIn("NoNewPrivileges", unit)
        config = render("roles/remote_mcp/templates/config.json.j2",
                        VM_INSTANCE)
        self.assertIn('"disabled_tools": ["gpu_status", "docker_ps"]',
                      config)
        self.assertIn('"desktop_socket": '
                      '"/run/user/1000/deskgw/desktop.sock"', config)
        self.assertIn('"code_index": {"enabled": true}', config)
        self.assertIn('"lsp": {"enabled": true, "max_instances": 2}',
                      config)

    @unittest.skipUnless(
        __import__("importlib").util.find_spec("jinja2"),
        "jinja2 not installed")
    def test_pi_config_has_no_optional_keys(self):
        # The binary now on the Pi rejects unknown config keys.
        config = render("roles/remote_mcp/templates/config.json.j2",
                        PI_INSTANCE)
        self.assertNotIn("disabled_tools", config)
        self.assertNotIn("desktop_socket", config)
        self.assertNotIn("code_index", config)
        self.assertNotIn('"lsp"', config)


if __name__ == "__main__":
    unittest.main()
