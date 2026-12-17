"""Validate the tailscale_ingress deployment contracts.

Mirrors tests/torrenter/test_templates.py: render role templates with
dummy variables under StrictUndefined and assert the compose/serve
contract, without production inventory secrets. Route validation is
exercised through the same templates/_validate.json.j2 the role
asserts render, so test and role cannot drift.
"""

import json
import re
import unittest
from pathlib import Path

import jinja2
import yaml


ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/tailscale_ingress"
TEMPLATES = ROLE / "templates"

# Exact pin as resolved from the Docker Hub registry API 2026-12-17
# (v1.106.7 did not exist; v1.106.6 newest stable patch, linux/arm64
# manifest sha256:2f408510... under this index digest). Updating the
# pin must update this test deliberately.
IMAGE_VERSION = "v1.106.6"
IMAGE_DIGEST = (
    "sha256:b6f00ab1c0a8423591e587847c58ac21f64c043fc644a161a7f85791dbd94f45"
)

ROUTES = [
    {
        "name": "dikciz",
        "mount": "/dikciz/",
        "backend_name": "pixel-7.tail1d4696.ts.net",
        "backend_ip": "100.76.109.84",
        "backend_port": 19002,
        "scheme": "http",
    },
    {
        "name": "wsl",
        "mount": "/wsl/",
        "backend_name": "juju-wsl.tail1d4696.ts.net",
        "backend_ip": "100.82.235.109",
        "backend_port": 8080,
        "scheme": "http",
    },
]


def base_variables(**overrides):
    variables = {
        "tailscale_ingress_image_repository": "tailscale/tailscale",
        "tailscale_ingress_image_version": IMAGE_VERSION,
        "tailscale_ingress_image_digest": IMAGE_DIGEST,
        "tailscale_ingress_hostname": "ingress",
        "tailscale_ingress_tailnet_domain": "tail1d4696.ts.net",
        "tailscale_ingress_project_name": "ingress",
        "tailscale_ingress_service_name": "ingress",
        "tailscale_ingress_container_name": "tailscale-ingress",
        "tailscale_ingress_network_name": "ingress",
        "tailscale_ingress_state_volume_name": "tailscale-ingress-state",
        "tailscale_ingress_auth_key": "",
        "tailscale_ingress_routes": [dict(route) for route in ROUTES],
        "tailscale_ingress_mem_limit": "256m",
        "tailscale_ingress_cpus": "0.5",
        "tailscale_ingress_pids_limit": 128,
        "tailscale_ingress_stop_grace_period": "30s",
        "tailscale_ingress_local_addr_port": "127.0.0.1:9002",
    }
    variables.update(overrides)
    return variables


class TemplateTests(unittest.TestCase):
    def render(self, name, **variables):
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["to_json"] = json.dumps
        # Ansible's `match` test: re.match, anchored at the start.
        environment.tests["match"] = (
            lambda value, pattern: isinstance(value, str)
            and re.match(pattern, value) is not None
        )
        return environment.from_string((TEMPLATES / name).read_text()).render(
            **variables
        )

    def validation_errors(self, **overrides):
        return json.loads(
            self.render("_validate.json.j2", **base_variables(**overrides))
        )

    def test_compose_renders_ingress_contract(self):
        content = self.render("compose.yaml.j2", **base_variables())
        compose = yaml.safe_load(content)
        self.assertEqual(compose["name"], "ingress")
        self.assertEqual(list(compose["services"]), ["ingress"])
        service = compose["services"]["ingress"]
        self.assertEqual(
            service["image"],
            f"tailscale/tailscale:{IMAGE_VERSION}@{IMAGE_DIGEST}",
        )
        self.assertEqual(service["platform"], "linux/arm64")
        self.assertEqual(service["container_name"], "tailscale-ingress")
        self.assertEqual(service["hostname"], "ingress")
        self.assertEqual(service["restart"], "unless-stopped")
        self.assertEqual(service["stop_grace_period"], "30s")
        self.assertEqual(service["cap_drop"], ["ALL"])
        # NET_ADMIN only: adding NET_RAW must change this test
        # deliberately, with breakage evidence in the role README.
        self.assertEqual(service["cap_add"], ["NET_ADMIN"])
        self.assertEqual(service["devices"], ["/dev/net/tun:/dev/net/tun"])
        self.assertEqual(service["security_opt"], ["no-new-privileges:true"])
        self.assertTrue(service["read_only"])
        self.assertEqual(service["tmpfs"], ["/tmp", "/var/run/tailscale"])
        self.assertNotIn("ports", service)
        self.assertNotIn("depends_on", service)
        self.assertNotIn("network_mode", service)
        environment = service["environment"]
        self.assertEqual(environment["TS_HOSTNAME"], "ingress")
        self.assertEqual(environment["TS_STATE_DIR"], "/var/lib/tailscale")
        self.assertEqual(environment["TS_SERVE_CONFIG"], "/config/serve.json")
        self.assertEqual(environment["TS_USERSPACE"], "false")
        self.assertEqual(environment["TS_ACCEPT_DNS"], "false")
        self.assertEqual(environment["TS_AUTH_ONCE"], "true")
        self.assertEqual(
            environment["TS_AUTHKEY"], "file:/run/secrets/ts_authkey"
        )
        self.assertEqual(environment["TS_EXTRA_ARGS"], "--accept-routes=false")
        self.assertEqual(environment["TS_ENABLE_HEALTH_CHECK"], "true")
        self.assertEqual(environment["TS_LOCAL_ADDR_PORT"], "127.0.0.1:9002")
        self.assertIn("ingress-state:/var/lib/tailscale", service["volumes"])
        self.assertIn("./config:/config:ro", service["volumes"])
        self.assertIn(
            "./secrets/ts_authkey:/run/secrets/ts_authkey:ro",
            service["volumes"],
        )
        self.assertEqual(service["networks"], ["ingress"])
        self.assertEqual(service["mem_limit"], "256m")
        self.assertEqual(service["cpus"], 0.5)
        self.assertEqual(service["pids_limit"], 128)
        healthcheck = service["healthcheck"]
        self.assertIn("http://127.0.0.1:9002/readyz", healthcheck["test"][1])
        for field in ("interval", "timeout", "retries", "start_period"):
            self.assertIn(field, healthcheck)
        self.assertEqual(
            compose["volumes"]["ingress-state"]["name"],
            "tailscale-ingress-state",
        )
        self.assertEqual(compose["networks"]["ingress"]["name"], "ingress")
        # No auth key material, no env_file anywhere in the rendered stack.
        self.assertNotIn("tskey-", content)
        self.assertNotIn("env_file", service)

    def test_serve_json_renders_routes(self):
        content = self.render("serve.json.j2", **base_variables())
        serve = json.loads(content)
        self.assertIn("${TS_CERT_DOMAIN}", content)
        self.assertEqual(serve["TCP"], {"443": {"HTTPS": True}})
        self.assertEqual(serve["AllowFunnel"], {"${TS_CERT_DOMAIN}:443": False})
        handlers = serve["Web"]["${TS_CERT_DOMAIN}:443"]["Handlers"]
        self.assertEqual(
            handlers,
            {
                "/dikciz/": {"Proxy": "http://100.76.109.84:19002"},
                "/wsl/": {"Proxy": "http://100.82.235.109:8080"},
            },
        )
        self.assertNotIn("/", handlers)

    def test_serve_json_backend_path_prefix(self):
        routes = [dict(ROUTES[0], backend_path_prefix="/app")]
        content = self.render(
            "serve.json.j2", **base_variables(tailscale_ingress_routes=routes)
        )
        handlers = json.loads(content)["Web"]["${TS_CERT_DOMAIN}:443"]["Handlers"]
        self.assertEqual(
            handlers, {"/dikciz/": {"Proxy": "http://100.76.109.84:19002/app"}}
        )

    def test_valid_routes_pass_validation(self):
        self.assertEqual(self.validation_errors(), [])

    def test_invalid_routes_are_rejected(self):
        def route(**overrides):
            return [dict(ROUTES[0], **overrides)]

        cases = {
            "no routes": [],
            "duplicate mount": [dict(ROUTES[0]), dict(ROUTES[1], mount="/dikciz/")],
            "duplicate name": [dict(ROUTES[0]), dict(ROUTES[1], name="dikciz")],
            "root mount": route(mount="/"),
            "mount without trailing slash": route(mount="/dikciz"),
            "uppercase mount": route(mount="/Dikciz/"),
            "nested mounts": [
                dict(ROUTES[0]),
                dict(ROUTES[1], name="admin", mount="/dikciz/admin/"),
            ],
            "LAN backend": route(backend_ip="192.168.1.10"),
            "gateway backend": route(backend_ip="172.17.0.1"),
            "below CGNAT": route(backend_ip="100.63.0.1"),
            "above CGNAT": route(backend_ip="100.128.0.1"),
            "bad octet": route(backend_ip="100.76.109.999"),
            "leading-zero octet": route(backend_ip="100.076.109.84"),
            "leading-zero last octet": route(backend_ip="100.76.109.084"),
            "backend_name wrong tailnet": route(
                backend_name="pixel-7.other-tailnet.ts.net"
            ),
            "hostname backend": route(backend_ip="pixel-7.tail1d4696.ts.net"),
            "port zero": route(backend_port=0),
            "port too large": route(backend_port=65536),
            "port as string": route(backend_port="19002"),
            "https scheme": route(scheme="https"),
            "bad slug": route(name="Dikciz_1"),
            "unknown key": route(backned_port=19002),
            "missing port": [
                {k: v for k, v in ROUTES[0].items() if k != "backend_port"}
            ],
        }
        for label, routes in cases.items():
            with self.subTest(label=label):
                errors = self.validation_errors(tailscale_ingress_routes=routes)
                self.assertTrue(errors, f"{label} was not rejected")

    def test_invalid_image_pin_and_auth_key_are_rejected(self):
        cases = {
            "floating tag": {"tailscale_ingress_image_version": "stable"},
            "minor tag": {"tailscale_ingress_image_version": "v1.106"},
            "missing digest": {"tailscale_ingress_image_digest": ""},
            "short digest": {"tailscale_ingress_image_digest": "sha256:abc123"},
            "auth key with whitespace": {
                "tailscale_ingress_auth_key": "tskey-auth-abc def"
            },
            "auth key wrong shape": {"tailscale_ingress_auth_key": "hunter2"},
            "bad service name": {"tailscale_ingress_service_name": "Ingress_1!"},
            "empty service name": {"tailscale_ingress_service_name": ""},
            "health endpoint all interfaces": {
                "tailscale_ingress_local_addr_port": "0.0.0.0:9002"
            },
            "health endpoint bracket wildcard": {
                "tailscale_ingress_local_addr_port": "[::]:9002"
            },
            "health endpoint LAN": {
                "tailscale_ingress_local_addr_port": "192.168.1.10:9002"
            },
            "health endpoint port zero": {
                "tailscale_ingress_local_addr_port": "127.0.0.1:0"
            },
            "health endpoint port too large": {
                "tailscale_ingress_local_addr_port": "127.0.0.1:65536"
            },
            "health endpoint leading-zero port": {
                "tailscale_ingress_local_addr_port": "127.0.0.1:09002"
            },
            "health endpoint no port": {
                "tailscale_ingress_local_addr_port": "127.0.0.1"
            },
        }
        for label, overrides in cases.items():
            with self.subTest(label=label):
                self.assertTrue(self.validation_errors(**overrides))

    def test_defaults_pin_and_no_secret(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(
            defaults["tailscale_ingress_image_version"], IMAGE_VERSION
        )
        self.assertEqual(defaults["tailscale_ingress_image_digest"], IMAGE_DIGEST)
        self.assertRegex(
            defaults["tailscale_ingress_image_arm64_manifest_digest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        self.assertIn(
            "vault_tailscale_ingress_auth_key",
            defaults["tailscale_ingress_auth_key"],
        )
        self.assertIn("default('')", defaults["tailscale_ingress_auth_key"])
        self.assertEqual(defaults["tailscale_ingress_routes"], [])
        for path in ROLE.rglob("*"):
            if path.is_file():
                self.assertNotIn(
                    "tskey-auth-", path.read_text(), f"secret material in {path}"
                )

    def test_meta_has_no_dependencies_and_no_handlers(self):
        meta = yaml.safe_load((ROLE / "meta/main.yml").read_text())
        self.assertEqual(meta["dependencies"], [])
        self.assertFalse((ROLE / "handlers").exists())

    def test_docker_commands_are_scoped_and_safe(self):
        forbidden = {"down", "prune", "kill", "rm", "restart"}
        for path in sorted((ROLE / "tasks").glob("*.yml")):
            text = path.read_text()
            self.assertNotIn("geerlingguy", text, path.name)
            for task in yaml.safe_load(text) or []:
                self._check_task_docker_argv(task, forbidden, path.name)

    def _check_task_docker_argv(self, task, forbidden, filename):
        if not isinstance(task, dict):
            return
        for key in ("block", "rescue", "always"):
            for subtask in task.get(key) or []:
                self._check_task_docker_argv(subtask, forbidden, filename)
        command = task.get("ansible.builtin.command") or {}
        argv = command.get("argv") or []
        argv = [str(item) for item in argv]
        if not argv or argv[0] != "docker":
            return
        self.assertTrue(
            forbidden.isdisjoint(argv),
            f"{filename}: forbidden docker token in {argv}",
        )
        if argv[1:2] == ["compose"]:
            if argv == ["docker", "compose", "version"]:
                return  # read-only plugin presence check, no project
            self.assertIn("-p", argv, f"{filename}: unscoped compose {argv}")
            self.assertIn("-f", argv, f"{filename}: compose without -f {argv}")
            if "up" in argv:
                self.assertIn("--no-deps", argv)
                self.assertEqual(
                    argv[argv.index("--pull") + 1], "never", f"{filename}: {argv}"
                )
            if "pull" in argv:
                # Pull targets only the ingress service, never the stack.
                self.assertIn("{{ tailscale_ingress_service_name }}", argv[-1])

    def test_transmission_snapshot_covers_full_torrenter_stack(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        torrenter_template = (
            ROOT / "roles/torrenter/templates/compose.yaml.j2"
        ).read_text()
        container_names = re.findall(
            r"^\s+container_name:\s+(\S+)\s*$",
            torrenter_template,
            flags=re.MULTILINE,
        )
        self.assertTrue(container_names)
        self.assertEqual(
            defaults["tailscale_ingress_transmission_containers"],
            container_names,
        )
        # Snapshot compares ID + StartedAt (restart detection), in
        # both the preflight (before) and runtime (after) tasks.
        for filename in ("preflight.yml", "runtime.yml"):
            text = (ROLE / "tasks" / filename).read_text()
            self.assertIn("{{.Id}} {{.State.StartedAt}}", text, filename)

    def test_preflight_precedes_files_and_pull_is_skippable(self):
        main = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        includes = [
            task["ansible.builtin.include_tasks"]
            for task in main
            if "ansible.builtin.include_tasks" in task
        ]
        # Preflights (and the Transmission/image snapshots) run
        # before files.yml renders anything or writes the secret.
        self.assertEqual(
            includes,
            ["validate.yml", "preflight.yml", "files.yml", "runtime.yml"],
        )
        runtime = yaml.safe_load((ROLE / "tasks/runtime.yml").read_text())
        pull = next(
            task
            for task in runtime
            if "pull" in (task.get("ansible.builtin.command") or {}).get(
                "argv", []
            )
        )
        self.assertIn("tailscale_ingress_image_before.rc != 0", pull["when"])
        # Cert curl is time-bounded; no vacuous openssl cross-check
        # (comment mentions aside, no task invokes it).
        runtime_text = (ROLE / "tasks/runtime.yml").read_text()
        self.assertIn("--connect-timeout", runtime_text)
        self.assertIn("--max-time", runtime_text)

        def argv_tokens(tasks):
            for task in tasks or []:
                if not isinstance(task, dict):
                    continue
                command = task.get("ansible.builtin.command") or {}
                yield from (str(item) for item in command.get("argv") or [])
                for key in ("block", "rescue", "always"):
                    yield from argv_tokens(task.get(key))

        self.assertNotIn("openssl", list(argv_tokens(runtime)))

    def test_playbook_and_site_import(self):
        playbook = yaml.safe_load((ROOT / "playbooks/ingress.yml").read_text())
        self.assertEqual(playbook[0]["hosts"], "monolith")
        roles = playbook[0]["roles"]
        self.assertEqual(roles[0]["role"], "tailscale_ingress")
        self.assertEqual(roles[0]["tags"], ["ingress"])

        site = yaml.safe_load((ROOT / "site.yml").read_text())
        imports = [
            entry
            for entry in site
            if entry.get("ansible.builtin.import_playbook")
            == "playbooks/ingress.yml"
        ]
        self.assertEqual(len(imports), 1)
        self.assertEqual(imports[0]["tags"], ["ingress"])
        # Ingress is not a role in the monolith play; it enters
        # site.yml only via the tagged import above. That does NOT
        # exclude it from an untagged full site.yml run (tags filter
        # only with --tags/--skip-tags) -- merge timing in the role
        # README covers the consequence.
        monolith_roles = [
            role.get("role") if isinstance(role, dict) else role
            for entry in site
            if entry.get("hosts") == "monolith"
            for role in entry.get("roles", [])
        ]
        self.assertNotIn("tailscale_ingress", monolith_roles)

    def test_group_vars_route_is_valid(self):
        group_vars = yaml.safe_load(
            (ROOT / "group_vars/monolith/vars.yml").read_text()
        )
        errors = self.validation_errors(
            tailscale_ingress_routes=group_vars["tailscale_ingress_routes"]
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            group_vars["tailscale_ingress_tailnet_domain"], "tail1d4696.ts.net"
        )


if __name__ == "__main__":
    unittest.main()
