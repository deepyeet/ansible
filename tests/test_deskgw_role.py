"""Unit tests for the deskgw role safety invariants (U0a).

Static checks over the role YAML only; nothing here runs the playbook
or touches a target. They pin the properties that keep a routine run
from downgrading the live gateway, wiping its hand-edited host_rdp
config block, skipping a broken release, or restarting under a lease.
"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PIN = "4782591d4af6b0908ec0e266e03e1d32a27e9c39"
OLD_PIN = "e70ac5770cd6b6961759f1d9b0c1a7f352101da7"


def read(rel_path):
    return (ROOT / rel_path).read_text()


def read_yaml(rel_path):
    return yaml.safe_load(read(rel_path))


def role_tasks():
    """Flatten the role's task list, descending into blocks, in order."""
    flat = []

    def walk(tasks):
        for task in tasks or []:
            flat.append(task)
            walk(task.get("block"))

    walk(read_yaml("roles/deskgw/tasks/main.yml"))
    return flat


def task_named(tasks, name):
    matches = [t for t in tasks if t.get("name") == name]
    assert len(matches) == 1, f"expected one task named {name!r}, got {len(matches)}"
    return matches[0]


def when_clauses(task):
    when = task.get("when", [])
    return [when] if isinstance(when, str) else list(when)


class DeskgwRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playbook = read_yaml("playbooks/deskgw.yml")
        cls.defaults = read_yaml("roles/deskgw/defaults/main.yml")
        cls.tasks = role_tasks()
        cls.names = [t.get("name") for t in cls.tasks]

    def test_one_pin_in_total(self):
        # The pin lives only in role defaults. Playbook vars: outrank
        # group_vars, so a pin there would shadow every other bump.
        self.assertEqual(self.defaults["deskgw_repo_commit"], PIN)
        play_vars = self.playbook[0].get("vars", {})
        self.assertNotIn("deskgw_repo_commit", play_vars)
        self.assertNotIn("deskgw_repo_url", play_vars)
        # Exactly one definition of the commit across playbook+defaults,
        # and the old guessed-CLI pin is gone from the role entirely.
        definitions = 0
        for rel in ("playbooks/deskgw.yml", "roles/deskgw/defaults/main.yml"):
            definitions += len(re.findall(r"(?m)^\s*deskgw_repo_commit\s*:", read(rel)))
            self.assertNotIn(OLD_PIN, read(rel))
        self.assertEqual(definitions, 1)
        self.assertNotIn(OLD_PIN, read("roles/deskgw/tasks/main.yml"))
        self.assertNotIn(OLD_PIN, read("roles/deskgw/README.md"))

    def test_host_rdp_not_managed_by_default(self):
        self.assertIs(self.defaults["deskgw_host_rdp_manage"], False)
        self.assertIs(self.defaults["deskgw_force"], False)
        notice = task_named(self.tasks, "Host RDP block not managed by this role")
        self.assertEqual(
            notice["ansible.builtin.debug"]["msg"],
            "live host_rdp block left unchanged",
        )
        self.assertIn("not (deskgw_host_rdp_manage | bool)", when_clauses(notice))

    def test_manage_guards_host_validation_stat_assert_and_merge(self):
        guarded = [
            "Validate host RDP vars when enabled",
            "Stat ironrdp-agent binary when host RDP enabled",
            "Assert ironrdp-agent pin when host RDP enabled",
            "Stat password overlay when host RDP enabled (never read)",
            "Assert password overlay shape when host RDP enabled",
            "Merge host_rdp block into config (stdin JSON, no secrets)",
        ]
        for name in guarded:
            with self.subTest(task=name):
                self.assertIn(
                    "deskgw_host_rdp_manage | bool",
                    when_clauses(task_named(self.tasks, name)),
                )
        # The merge is the only task that writes host config, so with
        # manage=false nothing can rewrite config.json's host_rdp block.
        writers = [
            t["name"]
            for t in self.tasks
            if "host-config" in str(t.get("ansible.builtin.command", {}))
        ]
        self.assertEqual(
            writers, ["Merge host_rdp block into config (stdin JSON, no secrets)"]
        )

    def test_extract_has_no_creates_and_release_is_diffed(self):
        extract = task_named(self.tasks, "Extract release")
        self.assertNotIn("creates", extract["ansible.builtin.unarchive"])

        diff = task_named(self.tasks, "Diff extracted release against pinned checkout")
        argv = diff["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:2], ["diff", "-r"])
        self.assertIn("--exclude=tests", argv)
        self.assertIn("--exclude=__pycache__", argv)
        self.assertEqual(diff["loop"], ["deskgw", "desklib"])
        self.assertFalse(diff["failed_when"])

        check = task_named(self.tasks, "Assert extracted release matches pinned checkout")
        # A hand-made/partial release is renamed aside, never deleted.
        self.assertIn("rename", check["ansible.builtin.assert"]["fail_msg"])
        self.assertIn("Do not delete", check["ansible.builtin.assert"]["fail_msg"])

        self.assertLess(self.names.index("Extract release"),
                        self.names.index("Diff extracted release against pinned checkout"))
        self.assertLess(self.names.index("Assert extracted release matches pinned checkout"),
                        self.names.index("Bin wrappers"))

    def test_release_file_records_commit(self):
        record = task_named(self.tasks, "Record release commit in RELEASE")
        copy = record["ansible.builtin.copy"]
        self.assertEqual(copy["dest"], "{{ deskgw_release_dir }}/RELEASE")
        self.assertIn("deskgw_repo_commit", copy["content"])
        self.assertLess(self.names.index("Extract release"),
                        self.names.index("Record release commit in RELEASE"))

    def test_lease_guard_runs_before_release_flip(self):
        status = task_named(self.tasks, "Check for active leases before flipping release")
        argv = status["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[-1], "status")
        self.assertTrue(argv[0].endswith("/current/bin/deskgwctl"))
        self.assertEqual(status["become_user"], "{{ deskgw_user }}")
        # A failed status (fresh Pi, service down) must not fail the run.
        self.assertFalse(status["failed_when"])
        self.assertFalse(status["changed_when"])

        parse = task_named(self.tasks, "Parse active leases from status")
        expr = parse["ansible.builtin.set_fact"]["deskgw_active_leases"]
        self.assertIn("from_json", expr)
        self.assertIn("'status'", expr)
        self.assertIn("'leases'", expr)

        guard = task_named(self.tasks, "Refuse to restart gateway under an active lease")
        self.assertIn("deskgw_force", str(guard["ansible.builtin.assert"]))
        self.assertIn("deskgw_active_leases", str(guard["ansible.builtin.assert"]))

        guard_at = self.names.index("Refuse to restart gateway under an active lease")
        for later in ("Bin wrappers", "Current symlink to commit release",
                      "Systemd unit (hardened)"):
            self.assertLess(guard_at, self.names.index(later), later)
        self.assertLess(
            self.names.index("Check for active leases before flipping release"),
            guard_at,
        )


if __name__ == "__main__":
    unittest.main()
