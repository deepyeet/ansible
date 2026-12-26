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
PIN = "32457f5064a4d9a3d6eceaacbf0665986fd90502"
OLD_PIN = "4782591d4af6b0908ec0e266e03e1d32a27e9c39"


def read(rel_path):
    return (ROOT / rel_path).read_text()


def read_yaml(rel_path):
    return yaml.safe_load(read(rel_path))


def role_tasks():
    """Flatten the role's task list, descending into blocks and
    following import_tasks (A1 release split), in order."""
    flat = []

    def walk(tasks):
        for task in tasks or []:
            imp = task.get("ansible.builtin.import_tasks")
            if imp:
                walk(read_yaml(f"roles/deskgw/tasks/{imp}"))
                continue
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

    def test_flattened_task_order(self):
        # A1: release split must not reorder the Pi run (except the
        # release-dir set_fact, now after disk/user/state tasks,
        # none of which uses it). Lease guard still precedes every
        # mutation it preceded before.
        self.assertEqual(self.names, ['Skip when disabled',
 'deskgw (enabled)',
 'Validate inputs',
 'Check free disk on /',
 'Require minimum free disk',
 'Create deskgw group',
 'Create deskgw user (no shell, no sudo)',
 'State and runtime directories 0700',
 'Release dir is pinned commit (immutable per source)',
 'Install root and release/bin directories',
 'Source and archive staging dirs root-only (no local-user swap)',
 'Install vault deploy key root-only 0600',
 'Ensure git, python3, Pillow and cryptography (empty-Pi recreation)',
 'Clone deskgw source at pinned commit',
 'Verify checkout is exactly the pinned, clean commit',
 'Verify HEAD',
 'Assert pinned clean checkout',
 'Stat existing release packages',
 'Decide whether a release already exists',
 'Diff existing release against pinned checkout (pre-extract)',
 'Assert existing release matches pinned checkout before overwrite',
 'Decide whether extraction is needed',
 'Check for active leases before any gateway mutation',
 'Parse active leases from status',
 'Refuse to restart gateway under an active lease',
 'Warn that deskgw_force overrides active leases',
 'Stat installed ironrdp-agent',
 'Decide whether ironrdp-agent needs (re)install',
 'ironrdp-agent install skipped in check mode',
 'Install pinned ironrdp-agent',
 'Download ironrdp-agent archive (sha256 pinned)',
 'ironrdp-agent extract dir root-only',
 'Extract ironrdp-agent archive',
 'Install ironrdp-agent binary root 0755',
 'Re-stat ironrdp-agent after install',
 'Assert installed ironrdp-agent matches binary pin',
 'Build release archive from source',
 'Extract release',
 'Diff extracted release against pinned checkout',
 'Assert extracted release matches pinned checkout',
 'Record release commit in RELEASE',
 'Bin wrappers',
 'Current symlink to commit release',
 'Systemd unit (hardened)',
 'Check existing provisioning',
 'Provision deskgw from vault bearer (once, stdin, no_log)',
 'Pairing code retrieval (vault provision, output hidden)',
 'Provisioning disabled, no config (service not started)',
 'Manual provision required (no vault bearer)',
 'Re-check provisioning',
 'Host RDP block not managed by this role',
 'Validate host RDP vars when enabled',
 'Stat ironrdp-agent binary when host RDP enabled',
 'Assert ironrdp-agent pin when host RDP enabled',
 'Stat password overlay when host RDP enabled (never read)',
 'Assert password overlay shape when host RDP enabled',
 'Validate owner page prerequisites when enabled',
 'Merge host_rdp block into config (stdin JSON, no secrets)',
 'Enable and start deskgw (only when provisioned)',
 'Flush handlers (restart into new release before health check)',
 'Health check',
 'Read tailscale serve status',
 'Decide whether tailscale serve entry is already correct',
 'Tailscale serve entry would be configured in check mode',
 'Configure tailscale serve for agent API',
 'Re-read tailscale serve status',
 'Assert tailscale serve entry is correct',
 'Host selfcheck',
 'Parse host selfcheck',
 'Show host selfcheck result',
 'Assert host selfcheck passes (or host intentionally disabled)'])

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
        # Lease cap: default stays 60, owner may raise to the 480 ceiling.
        self.assertEqual(self.defaults["deskgw_host_rdp_lease_max_minutes"], 60)
        validate = task_named(self.tasks, "Validate host RDP vars when enabled")
        that = validate["ansible.builtin.assert"]["that"]
        self.assertIn("deskgw_host_rdp_lease_max_minutes is integer", that)
        self.assertIn("1 <= deskgw_host_rdp_lease_max_minutes <= 480", that)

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

    def test_existing_release_diffed_before_extract_and_never_overwritten(self):
        # Pre-extract diff: an existing release is compared against the
        # checkout before extraction can overwrite it; a mismatch fails
        # with rename-aside instructions, a match skips extraction (and
        # its restart notify) entirely.
        stat = task_named(self.tasks, "Stat existing release packages")
        self.assertEqual(stat["loop"], ["deskgw", "desklib"])

        present = task_named(self.tasks, "Decide whether a release already exists")
        self.assertIn("stat.exists",
                      present["ansible.builtin.set_fact"]["deskgw_release_present"])

        pre = task_named(
            self.tasks, "Diff existing release against pinned checkout (pre-extract)")
        argv = pre["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:2], ["diff", "-r"])
        self.assertIn("--exclude=tests", argv)
        self.assertIn("--exclude=__pycache__", argv)
        self.assertEqual(pre["loop"], ["deskgw", "desklib"])
        self.assertFalse(pre["failed_when"])
        self.assertIn("deskgw_release_present", pre["when"])

        check = task_named(
            self.tasks,
            "Assert existing release matches pinned checkout before overwrite")
        fail_msg = check["ansible.builtin.assert"]["fail_msg"]
        # Renamed aside, never deleted, never extracted over; diff
        # errors (missing package dir) land on stderr, so both streams
        # must be in the message.
        self.assertIn("rename", fail_msg)
        self.assertIn("Do not delete", fail_msg)
        self.assertIn("Refusing to extract over it", fail_msg)
        self.assertIn("attribute='stdout'", fail_msg)
        self.assertIn("attribute='stderr'", fail_msg)

        decide = task_named(self.tasks, "Decide whether extraction is needed")
        self.assertIn("not (deskgw_release_present",
                      decide["ansible.builtin.set_fact"]["deskgw_release_needs_extract"])

        extract = task_named(self.tasks, "Extract release")
        self.assertNotIn("creates", extract["ansible.builtin.unarchive"])
        # Conditional: only a release with neither package present is
        # extracted into, so the restart notify cannot fire on a
        # same-pin re-run.
        self.assertIn("deskgw_release_needs_extract", extract["when"])
        self.assertEqual(extract["notify"], "Restart deskgw")
        build = task_named(self.tasks, "Build release archive from source")
        self.assertIn("deskgw_release_needs_extract", build["when"])

        diff = task_named(self.tasks, "Diff extracted release against pinned checkout")
        self.assertEqual(diff["loop"], ["deskgw", "desklib"])
        self.assertFalse(diff["failed_when"])
        post = task_named(self.tasks, "Assert extracted release matches pinned checkout")
        post_msg = post["ansible.builtin.assert"]["fail_msg"]
        self.assertIn("rename", post_msg)
        self.assertIn("Do not delete", post_msg)
        self.assertIn("attribute='stdout'", post_msg)
        self.assertIn("attribute='stderr'", post_msg)

        order = [
            "Assert pinned clean checkout",
            "Stat existing release packages",
            "Diff existing release against pinned checkout (pre-extract)",
            "Assert existing release matches pinned checkout before overwrite",
            "Decide whether extraction is needed",
            "Extract release",
            "Diff extracted release against pinned checkout",
            "Assert extracted release matches pinned checkout",
            "Bin wrappers",
        ]
        indices = [self.names.index(name) for name in order]
        self.assertEqual(indices, sorted(indices), order)

    def test_readme_describes_idempotent_rerun(self):
        readme = read("roles/deskgw/README.md")
        self.assertIn("not re-extracted", readme)
        self.assertIn("notifies no restart", readme)
        self.assertIn("before installing ironrdp-agent", readme)
        self.assertNotIn("extracted to root-owned /opt/deskgw/<commit12> (every run",
                         readme)

    def test_release_file_records_commit(self):
        record = task_named(self.tasks, "Record release commit in RELEASE")
        copy = record["ansible.builtin.copy"]
        self.assertEqual(copy["dest"], "{{ deskgw_release_dir }}/RELEASE")
        self.assertIn("deskgw_repo_commit", copy["content"])
        self.assertLess(self.names.index("Extract release"),
                        self.names.index("Record release commit in RELEASE"))

    def test_lease_guard_runs_before_any_gateway_mutation(self):
        status = task_named(
            self.tasks, "Check for active leases before any gateway mutation")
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
        # Before every mutation that can notify a restart: the
        # ironrdp-agent install/replace, release extraction, and the
        # wrappers/symlink/unit flip -- not merely before the flip,
        # by which time the binary and release were already replaced.
        for later in ("Install pinned ironrdp-agent",
                      "Install ironrdp-agent binary root 0755",
                      "Build release archive from source",
                      "Extract release",
                      "Bin wrappers", "Current symlink to commit release",
                      "Systemd unit (hardened)"):
            self.assertLess(guard_at, self.names.index(later), later)
        self.assertLess(
            self.names.index("Check for active leases before any gateway mutation"),
            guard_at,
        )
        # The pre-extract diff is read-only and runs before the guard,
        # so a mismatched existing release fails before either.
        self.assertLess(
            self.names.index(
                "Assert existing release matches pinned checkout before overwrite"),
            guard_at,
        )

    def test_cryptography_apt_and_owner_defaults_disabled(self):
        apt = task_named(
            self.tasks,
            "Ensure git, python3, Pillow and cryptography (empty-Pi recreation)")
        self.assertIn("python3-cryptography",
                      apt["ansible.builtin.apt"]["name"])
        self.assertIn("python3-pil", apt["ansible.builtin.apt"]["name"])
        self.assertIs(self.defaults["deskgw_owner_enabled"], False)
        self.assertEqual(self.defaults["deskgw_owner_origin"], "")
        self.assertEqual(self.defaults["deskgw_owner_rp_id"], "")
        self.assertEqual(self.defaults["deskgw_owner_port"], 58792)
        self.assertNotIn("deskgw_owner_token_sha256", self.defaults)
        merge = task_named(
            self.tasks,
            "Merge host_rdp block into config (stdin JSON, no secrets)")
        stdin = merge["ansible.builtin.command"]["stdin"]
        self.assertIn("'owner':", stdin)
        self.assertIn("deskgw_owner_enabled", stdin)
        self.assertNotIn("owner_token_sha256", stdin)
        validate = task_named(
            self.tasks, "Validate owner page prerequisites when enabled")
        self.assertIn("deskgw_owner_enabled | bool",
                      when_clauses(validate))

    def test_tailscale_serve_8443_idempotent_after_health(self):
        self.assertEqual(
            self.defaults["deskgw_tailscale_serve_https_port"], 8443)
        self.assertEqual(
            self.defaults["deskgw_tailscale_serve_target"],
            "http://127.0.0.1:58791")
        status = task_named(self.tasks, "Read tailscale serve status")
        self.assertEqual(status["ansible.builtin.command"]["argv"],
                         ["tailscale", "serve", "status", "--json"])
        self.assertFalse(status["changed_when"])
        serve = task_named(
            self.tasks, "Configure tailscale serve for agent API")
        argv = serve["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:3], ["tailscale", "serve", "--bg"])
        # Only when the existing entry is not already correct.
        self.assertIn("not (deskgw_serve_ok | bool)",
                      when_clauses(serve))
        order = ["Health check", "Read tailscale serve status",
                 "Configure tailscale serve for agent API",
                 "Assert tailscale serve entry is correct",
                 "Host selfcheck"]
        indices = [self.names.index(name) for name in order]
        self.assertEqual(indices, sorted(indices), order)

    def test_selfcheck_after_health(self):
        check = task_named(self.tasks, "Host selfcheck")
        argv = check["ansible.builtin.command"]["argv"]
        self.assertTrue(argv[0].endswith("/current/bin/deskgw"))
        self.assertEqual(argv[1], "selfcheck")
        self.assertEqual(check["become_user"], "{{ deskgw_user }}")
        self.assertFalse(check["changed_when"])
        self.assertFalse(check["failed_when"])
        guard = task_named(
            self.tasks,
            "Assert host selfcheck passes (or host intentionally disabled)")
        expr = str(guard["ansible.builtin.assert"])
        self.assertIn("HOST_DISABLED", expr)
        self.assertIn("deskgw_selfcheck.rc == 0", expr)
        self.assertLess(self.names.index("Health check"),
                        self.names.index("Host selfcheck"))


if __name__ == "__main__":
    unittest.main()
