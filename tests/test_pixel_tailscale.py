"""Unit tests for the pixel_tailscale role templates and configuration."""
import os
from pathlib import Path
import unittest
import yaml

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
from ansible._internal._datatag._tags import TrustedAsTemplate

ROOT = Path(__file__).resolve().parent.parent


def read_yaml(rel_path):
    return yaml.safe_load((ROOT / rel_path).read_text())


def resolve_variables(variables):
    """Resolve Jinja references inside the defaults themselves.

    Several defaults are defined in terms of other defaults, e.g.
    ``pixel_tailscale_socket: "{{ pixel_tailscale_base_dir }}/run/..."``.
    Ansible resolves those lazily at render time; here the dict comes
    from ``yaml.safe_load``, so resolve it explicitly, iterating until
    stable (dependency order in the file is not guaranteed).
    """
    resolved = dict(variables)
    for _ in range(5):
        changed = False
        templar = Templar(loader=DataLoader(), variables=resolved)
        for key, value in list(resolved.items()):
            if isinstance(value, str) and "{{" in value:
                rendered = templar.template(TrustedAsTemplate().tag(value))
                if rendered != value:
                    resolved[key] = rendered
                    changed = True
        if not changed:
            break
    return resolved


def render_template(rel_path, variables):
    # ansible-core >= 2.19 only templates strings tagged as trusted
    # (TrustedAsTemplate); a plain string read from disk is returned
    # unchanged, silently, with no error. These templates are the repo's
    # own files under test, so tag the source as trusted before rendering.
    # Without this, Templar.template() returns the input verbatim and
    # every assertion on a rendered value fails.
    template_src = (ROOT / rel_path).read_text()
    return Templar(loader=DataLoader(), variables=variables).template(
        TrustedAsTemplate().tag(template_src), preserve_trailing_newlines=True
    )


class PixelTailscaleTemplateTests(unittest.TestCase):
    def setUp(self):
        self.defaults = resolve_variables(
            read_yaml("roles/pixel_tailscale/defaults/main.yml")
        )

    def test_defaults_structure(self):
        required_keys = [
            "pixel_tailscale_version",
            "pixel_tailscale_tarball_checksum",
            "pixel_tailscale_daemon_checksum",
            "pixel_tailscale_cli_checksum",
            "pixel_tailscale_base_dir",
            "pixel_tailscale_bin_dir",
            "pixel_tailscale_state_dir",
            "pixel_tailscale_run_dir",
            "pixel_tailscale_log_path",
            "pixel_tailscale_socket",
            "pixel_tailscale_pid_file",
            "pixel_tailscale_tun_mode",
            "pixel_tailscale_ssh_enabled",
            "pixel_tailscale_hostname",
            "pixel_tailscale_tags",
        ]
        for key in required_keys:
            self.assertIn(key, self.defaults, f"Missing default variable: {key}")

    def test_render_tailscaled_service_script(self):
        script = render_template(
            "roles/pixel_tailscale/templates/tailscaled.sh.j2", self.defaults
        )
        self.assertIn("#!/system/bin/sh", script)
        self.assertIn("sys.boot_completed", script)
        self.assertIn("tailscaled", script)
        self.assertIn('"$0" run', script)
        self.assertIn("/data/adb/tailscale/run/tailscaled.sock", script)
        self.assertIn(self.defaults["pixel_tailscale_tun_mode"], script)
        self.assertIn("--statedir=", script)
        self.assertIn("/system/etc/group", script)
        self.assertIn("mount --bind", script)
        self.assertIn("restorecon", script)
        # Log-state dir: boot env has no HOME, cwd /, no /tmp, so without
        # TS_LOGS_DIR tailscaled panics "no safe place found to store log state".
        self.assertIn("TS_LOGS_DIR", script)
        # Guard against the harness silently returning the template
        # unrendered (ansible-core >= 2.19 template trust): no Jinja
        # expression may survive rendering.
        self.assertNotIn("{{", script)

    def test_render_tailscale_wrapper_script(self):
        wrapper = render_template(
            "roles/pixel_tailscale/templates/tailscale_wrapper.sh.j2", self.defaults
        )
        self.assertIn("#!/system/bin/sh", wrapper)
        self.assertIn("--socket=/data/adb/tailscale/run/tailscaled.sock", wrapper)
        self.assertIn('"$@"', wrapper)
        self.assertNotIn("{{", wrapper)

    def test_render_magisk_module_prop(self):
        prop = render_template(
            "roles/pixel_tailscale/templates/module.prop.j2", self.defaults
        )
        self.assertIn("id=tailscale", prop)
        self.assertIn(f"version=v{self.defaults['pixel_tailscale_version']}", prop)
        self.assertIn("author=Ansible", prop)
        self.assertNotIn("{{", prop)

    def test_render_passwd_and_group(self):
        passwd = render_template("roles/pixel_tailscale/templates/passwd.j2", self.defaults)
        group = render_template("roles/pixel_tailscale/templates/group.j2", self.defaults)
        self.assertIn("root:x:0:0:root:", passwd)
        self.assertIn("root:x:0:", group)

    def test_render_getent_script(self):
        getent = render_template("roles/pixel_tailscale/templates/getent.j2", self.defaults)
        self.assertIn("#!/system/bin/sh", getent)
        self.assertIn("/etc/passwd", getent)
        self.assertIn("/etc/group", getent)


if __name__ == "__main__":
    unittest.main()
