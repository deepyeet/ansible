"""U2.1b doc-pack role tests: structure, gate defaults, anonymity."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
ROLE = ROOT / "roles" / "remote_mcp_doc_pack"


def load(rel):
    return yaml.safe_load((ROOT / rel).read_text())


class DocPackRole(unittest.TestCase):
    def test_plays_exist_and_order(self):
        for name in ("01-host-prereqs", "02-image", "03-worker"):
            play = load(f"playbooks/doc-worker-{name}.yml")
            self.assertEqual(play[0]["hosts"], "juju_vm")

    def test_gate_defaults_off(self):
        defaults = load("roles/remote_mcp_doc_pack/defaults/main.yml")
        self.assertIs(defaults["doc_pack_enabled"], False)
        self.assertEqual(defaults["doc_pack_deployment_profile"], "off")
        self.assertEqual(defaults["doc_pack_default_document_access"], "off")
        self.assertEqual(defaults["doc_pack_include_ghostscript"], "0")

    def test_group_vars_pin_and_gate(self):
        # U2.7 live rollout: vm-doc enabled, fail-closed defaults,
        # exactly one full principal; role defaults stay off.
        gv = load("group_vars/juju_vm/vars.yml")
        self.assertRegex(gv["doc_pack_source_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(gv["doc_pack_source_commit"],
                         gv["remote_mcp_repo_commit"])
        self.assertIs(gv["doc_pack_enabled"], True)
        self.assertEqual(gv["doc_pack_deployment_profile"], "vm-doc")
        self.assertEqual(gv["doc_pack_default_document_access"], "off")
        self.assertEqual(gv["doc_pack_loopback_document_access"], "off")
        self.assertEqual(len(gv["doc_pack_principal_access"]), 1)
        self.assertEqual(gv["doc_pack_principal_access"][0]["access"],
                         "full")

    def test_skip_build_when_pinned_and_rollback_var(self):
        image = (ROLE / "tasks" / "image.yml").read_text()
        self.assertIn("Check for already-built pinned image", image)
        self.assertIn("doc_pack_pinned.stdout is match('^build')", image)
        defaults = load("roles/remote_mcp_doc_pack/defaults/main.yml")
        self.assertEqual(defaults["doc_pack_rollback_digest"], "")
        worker = (ROLE / "tasks" / "worker.yml").read_text()
        self.assertIn("doc_pack_rollback_digest", worker)

    def test_readme_privilege_wording(self):
        readme = (ROLE / "README.md").read_text()
        self.assertIn("no sudo", readme)
        self.assertIn("connects to", readme)
        self.assertIn("vault-less", readme)
        self.assertIn("doc_pack_rollback_digest", readme)

    def test_no_public_image_push(self):
        for path in ROLE.rglob("*"):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn("docker push", text, str(path))
                self.assertNotIn("buildx build --push", text, str(path))

    def test_unit_uses_digest_and_launcher(self):
        unit = (ROLE / "templates" /
                "remote-mcp-doc-worker.service.j2").read_text()
        self.assertIn("run_worker.py", unit)
        self.assertIn("@{{ doc_pack_image_digest }}", unit)
        self.assertIn("Requires=docker.service", unit)

    def test_yaml_parses(self):
        for path in list(ROLE.rglob("*.yml")) + list(
                (ROOT / "playbooks").glob("doc-worker-*.yml")):
            yaml.safe_load(path.read_text())


if __name__ == "__main__":
    unittest.main()
