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
        gv = load("group_vars/juju_vm/vars.yml")
        self.assertRegex(gv["doc_pack_source_commit"], r"^[0-9a-f]{40}$")
        self.assertIs(gv["doc_pack_enabled"], False)
        self.assertEqual(gv["doc_pack_deployment_profile"], "off")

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
