# tailscale_ingress

Dedicated tailnet node `ingress.tail1d4696.ts.net` running as one
container in the Pi's **root** Docker stack. It terminates HTTPS on
:443 only, with a publicly trusted Let's Encrypt certificate for its
full MagicDNS name, and path-multiplexes to backends that stay plain
HTTP on their tailnet IPs:

- `https://ingress.tail1d4696.ts.net/dikciz/mcp` →
  `http://<pixel-7-tailnet-ip>:19002/mcp`
- `https://ingress.tail1d4696.ts.net/dikciz/v1/automation` → same
  backend, `/v1/automation`
- Future `/wsl/`, `/pi/` by adding one route entry each.

Serve strips the mount prefix, so backends see their native paths and
need no change. There is no root `/` handler: unknown prefixes get
Serve's 404.

Design decisions that are settled, not to be re-litigated per deploy:

- **Kernel mode** (`TS_USERSPACE=false`, `/dev/net/tun`, `NET_ADMIN`
  only). Serve proxying to a remote (non-localhost) target is ahead of
  Tailscale's documented "local service" model; it is spike-verified
  on the pinned build (gate below) and re-verified on every upgrade.
  Fallback if the spike fails: userspace mode + localhost forwarder
  sidecar, same routes data.
- **Bearer-only gating is the v1 gate, explicitly accepted.** Target
  ACL grants (below) are applied and document intent, but until the
  existing policy's broad allow is narrowed they may not restrict
  anyone. Never claim "only the connector can reach ingress" until
  narrowing has landed; v1 acceptance documents *actual*
  reachability. Narrowing is a tracked follow-up owned by the user,
  not a v1 gate and not silently dropped.
- **Outbound LAN reachability is a documented residual.** No ports
  are published (inbound), but via Docker bridge NAT the container
  can *initiate* connections to the Pi LAN and internet; that egress
  is required for the Tailscale control plane/DERP/WireGuard. It is
  bounded by the LAN-auth gate below, not by Tailscale policy and
  not by the dedicated bridge network (which is not LAN isolation).
- **Image is tag+digest pinned** from a registry resolution, never a
  floating tag. Current pin: `tailscale/tailscale:v1.106.6@sha256:b6f00ab1…`
  (see `defaults/main.yml` for full digests). Resolved 2026-12-17
  from the Docker Hub registry API: `v1.106.7` did not exist (404),
  `v1.106.6` was the newest stable patch, `v1.106` resolved to the
  same index digest, `stable`/`latest` lagged on v1.104, and the
  index contains a `linux/arm64` manifest
  (`sha256:2f408510…`). ≥1.106 is required for `/readyz`.
- **No Docker daemon entanglement.** No `geerlingguy.docker`
  dependency, no daemon.json, no handlers, no systemd docker tasks.
  The role asserts Docker + compose plugin + arm64 and otherwise
  leaves the daemon and the Transmission stack alone.

## Layout

- Stack dir: `/home/{{ ansible_user }}/ansible_docker/ingress/`
  (`compose.yaml` 0644, `config/serve.json` 0644,
  `secrets/` 0700 root, `secrets/ts_authkey` 0600 root:root).
  There is no `.env` in this stack.
- Compose project `ingress`, service `ingress`, container
  `tailscale-ingress`, dedicated bridge network `ingress`, named
  volume `tailscale-ingress-state` (`TS_STATE_DIR`). The volume
  holds the node private key and TLS/ACME keys — it *is* the node's
  identity. `docker compose down -v` against this project is
  forbidden; state loss means re-enrollment.
- Containment: `cap_drop: [ALL]` + `NET_ADMIN` only,
  `no-new-privileges`, read-only rootfs + tmpfs (`/tmp`,
  `/var/run/tailscale`), mem 256m / cpus 0.5 / pids 128,
  `stop_grace_period: 30s`, `restart: unless-stopped`, healthcheck
  on loopback `127.0.0.1:9002/readyz`. Logging inherits the daemon's
  journald driver; no `--verbose`.
- `/readyz` means "has tailnet IP and serve config applied". It is
  **not** cert proof and not backend proof; the role verifies the
  cert by a real TLS handshake, and backend health is the
  connector's own failure signal. Healthcheck failure marks the
  container unhealthy; it does not restart it.
- Monitoring is an accepted v1 gap: no external monitor, alerting,
  or watchdog. Ingress down / cert renewal failing / node logged
  out may go unnoticed until a connector call fails.

### NET_RAW evidence log

First spike runs `NET_ADMIN` only. `NET_RAW` (or
CHOWN/DAC_OVERRIDE/FOWNER) is added only if a concrete operation
observably breaks without it, with the log line / failing operation
recorded here and `tests/ingress/test_templates.py` updated to match.
Pre-emptively granting it "because examples do" is not accepted.

- (none yet — not yet deployed; spike pending)

## Variables

All variables are `tailscale_ingress_*` (see `defaults/main.yml`).
Host-specific values live in `group_vars/monolith/vars.yml`:

```yaml
tailscale_ingress_tailnet_domain: tail1d4696.ts.net
tailscale_ingress_routes:
  - name: dikciz                 # slug, unique
    mount: /dikciz/              # ^/[a-z0-9][a-z0-9-]*/$ , never "/"
    backend_name: pixel-7.tail1d4696.ts.net   # suffix cross-checked, never resolved
    backend_ip: 100.76.109.84    # 100.64.0.0/10 literal, verify live
    backend_port: 19002
    scheme: http                 # http only; https+insecure never
    # backend_path_prefix: ""    # default empty = prefix stripped
```

Validation (role asserts + template tests, same
`templates/_validate.json.j2`): unique slug names; unique mounts, no
root mount, **no nested/overlapping mounts** (`/dikciz/` +
`/dikciz/admin/` is rejected — Serve longest-match would shadow, and
bearer/ACL reasoning assumes flat disjoint mounts); ports 1–65535;
backend IP a CGNAT-range IPv4 literal with no leading-zero octets
(some parsers read those as octal; also the guard keeping declared
routes off the LAN/Docker gateway); scheme `http`; exact `vX.Y.Z`
image tag + `sha256:` digest; compose service/project/container/
network/volume names well-formed; health endpoint exactly
`127.0.0.1:<port>` (loopback only). Backend addressing uses the IP
literal, not the MagicDNS name: with `TS_ACCEPT_DNS=false` the
container cannot resolve `*.ts.net`, and literals keep DNS out of
the request path. `backend_name` is cross-checked only for the
declared tailnet-domain suffix (catches a wrong-tailnet typo); it
is never resolved, so it does **not** verify name↔IP agreement —
verify `backend_ip` against the Machines page at enrollment.

The auth key is `tailscale_ingress_auth_key`, referencing
`vault_tailscale_ingress_auth_key` in
`group_vars/monolith/vault.yml`, default `''`. No secret in the repo.

## Deploy

```sh
ansible-playbook playbooks/ingress.yml --check --diff   # validate + file diffs
ansible-playbook playbooks/ingress.yml                  # scoped deploy
ansible-playbook site.yml --tags ingress                # equivalent
python3 -m unittest tests.ingress.test_templates        # template tests
```

Prefer the scoped playbook. Note the tag semantics honestly: the
`site.yml` import carries `tags: [ingress]`, but tags only filter
when `--tags`/`--skip-tags` is given — an **untagged** full
`site.yml` run *does* include the ingress play (after the monolith
play, torrenter included). **Merge timing:** merging this branch
therefore activates ingress on the next untagged `site.yml` run,
with whatever auth key is in vault at that moment (empty = a
container stuck in `NeedsLogin`, health wait failing the play).
Merge only when enrollment (policy, auth key, spike window) is
ready to proceed, or keep the branch unmerged until then; do not
merge "to land the code" ahead of the enrollment window. Runtime
and preflight steps are skipped in check mode; route validation
and file rendering are not.

Deploy sequence (role-enforced): validate routes/pin → preflights
(aarch64, `/dev/net/tun`, Docker server arm64, compose plugin,
Transmission container ID + StartedAt snapshot, pinned-image
inspect, ≥512 MiB free only when a pull is actually needed) —
**before any file is rendered or the auth-key secret written**, so
a host that cannot run the container fails with no credential on
disk → render files → `docker compose -p ingress config --quiet` →
explicit pull of the pinned digest only, skipped when that
tag@digest is already present → assert image arch/digest → scoped
`up -d --no-deps --pull never ingress` (force-recreate only when a
rendered file changed) → wait healthy → assert applied serve config
matches declared routes (declared TCP entries a subset of applied,
Web keyed exactly `ingress.<domain>:443`, `AllowFunnel` absent or
all-false) → assert node identity (hostname, `Self.DNSName` exactly
`ingress.<domain>.`, `tag:ingress`, online) and prefs (WantRunning,
accept-routes off, CorpDNS off, shields-up off, SSH off — this
catches `TS_AUTH_ONCE` drift, where compose env changes silently do
not re-apply) → cert verified by real TLS handshake (root request
expects Serve 404; curl without `-k`, with connect/total timeouts,
proves chain/SAN/expiry) → assert Transmission container IDs and
StartedAt unchanged. A failed pull aborts before any stop/recreate;
the running container is untouched.

Idempotent: unchanged files + already-present pinned image (pull
skipped) + already-running container report no change.

**ACL narrowing impact on the cert check:** the deploy-time cert
curl runs from the Pi host to `ingress:443`. It passes in v1 only
because the broad allow still covers the Pi node. When narrowing
lands, either add a grant for the Pi node → `tag:ingress tcp:443`
(deliberate, recorded — it widens who can reach the bearer
endpoint to include the Pi) or set
`tailscale_ingress_verify_cert: false` and verify the cert from
the connector side instead. Do not discover this as a mysterious
deploy failure after narrowing; decide it as part of the
narrowing change.

## Enrollment runbook (first deploy)

Prerequisites, all checked before starting the container — a missing
one discovered after enrollment looks like an ingress bug and wastes
the one-off auth key:

1. **Policy audit** — read the whole current policy file:
   - Broad grants present? They define actual v1 reachability.
   - `ssh` rules: no rule granting SSH to/from `tag:ingress`,
     `autogroup:tagged`, or `*`.
   - `autoApprovers`: `tag:ingress` / `autogroup:tagged` not listed
     for routes/exit nodes (ingress advertises neither; an entry
     would silently approve a future/compromised advertisement).
   - `nodeAttrs` / Funnel: no `funnel` attribute for `tag:ingress`,
     `*`, or `autogroup:tagged`. A covering entry is a **go-live
     blocker** — Funnel would expose the bearer endpoint to the
     public internet. (`AllowFunnel: false` in serve config is the
     second, independent gate.)
   - MagicDNS enabled, HTTPS certificates enabled (admin → DNS;
     `ingress.tail1d4696.ts.net` will appear in public CT logs),
     Serve usable, and whether **Tailnet Lock** is enabled (if so,
     plan the signing step from a trusted device; re-enrollment
     needs it again).
   - Name `ingress` free on the Machines page (a collision yields
     `ingress-1` and breaks the connector URL).
2. **Confirm the connector's source identity and resolver** before
   writing any grant: which node the Muse custom connector's
   traffic actually originates from (may not be the muse VM), its
   IPv4 **and** IPv6 tailnet addresses (MagicDNS returns both; an
   IPv4-only grant silently misses IPv6 once narrowing lands), how
   it resolves `ingress.tail1d4696.ts.net`, and that it validates
   the public cert.
3. **Apply target policy** (the user): `tagOwners` gains
   `tag:ingress: ["autogroup:admin"]`; `hosts` aliases for connector
   source and each backend, v4+v6; grants
   `connector-src{,-v6} → tag:ingress tcp:443` and
   `tag:ingress → pixel-7{,-v6} tcp:19002`. Tagging the Pixel is
   rejected (would replace its user identity). No debugging grant
   for the user's own devices in the target state; break-glass after
   narrowing is a temporary admin-console grant, removed after.
   Remember grants union: with a broad allow intact these do not
   yet restrict anyone (bearer-only v1, above).
4. **Mint the auth key** (the user, admin → Settings → Keys):
   one-off, pre-approved, tagged `tag:ingress`, non-ephemeral,
   shortest practical expiry (1 day). Never a reusable key — on disk
   it would be a join-the-tailnet-as-`tag:ingress` credential. Put
   it in `group_vars/monolith/vault.yml` as
   `vault_tailscale_ingress_auth_key`. It is templated to the 0600
   secret file and consumed as `TS_AUTHKEY=file:/run/secrets/ts_authkey`;
   it never appears in compose, `.env`, or `docker inspect`.
5. **Deploy** the scoped playbook; watch `docker logs
   tailscale-ingress` for login + serve application and for
   SO_MARK/fwmark warnings. Treat log access as sensitive during
   enrollment (a failed auth prints a login URL). Confirm the
   secret file was readable as rendered (0600 root:root under
   `cap_drop: [ALL]`).
6. **Verify** per the spike gate below and record actual
   reachability. Verify "key expiry disabled" on the Machines page
   (tagged devices get this by default; disable manually if not —
   otherwise ingress dies silently at 180 days).
7. **Blank the vault key and redeploy.** Confirm the node stays up,
   prefs assert passes, and no credential remains on disk. (Spike
   confirms containerboot tolerates an empty `file:` auth key with
   existing state; if it does not, remove the mount instead —
   either way no credential remains.) A consumed one-off key is
   worthless to a thief; key expiry/revocation does not deauthorize
   the enrolled node.
8. Point the Muse custom connector at
   `https://ingress.tail1d4696.ts.net/dikciz` — part of the spike
   gate, not an afterthought after curl passes. Configure it to
   match observed bare-mount behavior, not the other way round.

## Spike gate (enrollment is not done until all pass)

Curl alone passing is explicitly not sufficient.

1. Preflights + enrollment above; node enrolls tagged with
   `NET_ADMIN` only, key expiry disabled, secret file read and
   later blanked.
2. Serve config applied, `AllowFunnel` false, prefs assert passes;
   cert publicly valid from the connector's side by real TLS
   handshake (chain/SAN/expiry). `/readyz` green is necessary, not
   sufficient.
3. Path semantics: `/dikciz/mcp` reaches Dikciz as `/mcp`,
   `/dikciz/v1/automation` as `/v1/automation`, bearer passes
   through; bare `/dikciz` and `/dikciz/` behavior observed and
   recorded (status, any redirect and its `Location`); any backend
   redirect stays under `/dikciz/` (Serve does not rewrite
   locations; an escaping redirect is a backend fix or design
   change). Host header is preserved as
   `ingress.tail1d4696.ts.net` — backend must accept it.
   `Tailscale-User-*` identity headers are not populated for
   tagged sources; never build auth on them.
4. **Actual Muse connector end-to-end:** the real custom
   connector, configured as it will be used (vault credential
   injection), completes whatever discovery it performs — including
   any well-known endpoints, at the mount or at origin root, exact
   URLs/statuses recorded. If discovery requires an origin-root
   well-known handler this design does not serve, the spike
   **fails** and the design is revised deliberately; do not add a
   root handler speculatively and do not declare curl equivalent.
   Then a real MCP session (initialize, tool listing, tool call,
   long-lived/streaming response) and a `/v1/automation` call
   succeed. No-bearer and wrong-bearer requests are rejected by
   the backend.
5. **SO_MARK assertions:** backend-observed source IP is the
   ingress node's tailnet IP (not a Docker bridge/LAN address); no
   SO_MARK/fwmark/setsockopt warning in logs; peer path sane
   (direct or DERP, not looping). Repeat after a container restart
   (identity/IP/cert preserved, clean shutdown inside
   `stop_grace_period`) and after peer reconnect (Pixel Tailscale
   toggled or Dikciz restarted).
6. Caps: all of the above with `NET_ADMIN` only, or the breakage
   evidence is in the NET_RAW log above.
7. Actual reachability + LAN-auth gate record completed (below).
8. Transmission container IDs and StartedAt (all torrenter
   containers, not just gluetun/transmission) unchanged from the
   preflight snapshot throughout (observe only).
9. **Healthcheck tooling:** the compose healthcheck shells out to
   `wget` inside the pinned image. Confirm `wget` exists in that
   image and the container actually transitions to `healthy`
   (`docker inspect` health status), not merely that `/readyz`
   answers when probed another way. If `wget` is absent the
   healthcheck can never pass and every deploy stalls at the
   health wait; replace the probe with a tool the image provably
   ships and record the evidence here.

### v1 acceptance: documented actual reachability

Written record (date + policy state), linked from here once done.
Pass conditions are bearer rejection and the explicit blockers —
not ACL refusal, which becomes assertable only after narrowing.

- Connector source → `ingress:443` with bearer: works end-to-end;
  without/with wrong bearer: rejected by backend.
- Non-connector tailnet device → `ingress:443`: actual result
  (expected in v1: reaches Serve, rejected at bearer; reaching it
  is not a v1 failure, reaching the backend without bearer
  rejection is).
- Direct → `pixel-7:19002` over IPv4 **and** IPv6: actual result,
  bearer rejection confirmed if reachable.
- Connector source → ingress non-443; ingress → non-backend
  tailnet destinations: actual results.
- Public internet → ingress: no Funnel, not reachable; policy
  audit confirms no funnel attribute via `*` / `tag:ingress` /
  `autogroup:tagged`, and records `ssh`/`autoApprovers` findings.
- **LAN-auth gate:** from the container's network position, the LAN
  services actually reachable (gateway/host services, NAS, router
  admin — a bounded check of known services, not a LAN scan) are
  listed, and each requires real authentication. Any
  unauthenticated sensitive service reachable from ingress blocks
  go-live until authenticated or egress is restricted by a
  separate decision (host firewall / `DOCKER-USER` rules touch
  shared Docker networking and are not smuggled into this role).
- The narrowing follow-up's tracked-item reference.

## Re-enrollment (state volume lost / node deleted / identity change)

1. Delete the old node in the admin console so `ingress` can be
   reclaimed; check for duplicate/unexpected `tag:ingress` nodes.
2. Mint a fresh one-off tagged key (above); have Tailnet Lock
   signing ready if enabled.
3. Put key in vault, deploy scoped playbook, watch logs; sign if
   required.
4. Re-verify hostname/FQDN, tag, key expiry disabled, prefs,
   serve status, cert (note Let's Encrypt rate-limit risk if
   re-enrolling repeatedly — persist state, treat this as rare),
   connector end-to-end, actual reachability re-recorded. Tailnet
   IP may change; ACLs reference the tag and the connector uses
   the name, so nothing else should need edits.
5. Blank the vault key, redeploy, confirm no credential on disk.

Blank secret file + `TS_AUTH_ONCE` + no state = a node sitting in
`NeedsLogin` forever, reported unready by `/readyz` but never
auto-repaired. Recovery is this runbook, not a restart loop.
Prefs drift correction is likewise deliberate: run `tailscale up`
with corrected arguments inside the container (or re-enroll if
identity itself must change), then redeploy to re-assert.

## Adding a backend (e.g. `/wsl/`)

1. Backend binds its tailnet IP, has its own bearer/credential,
   accepts `Host: ingress.tail1d4696.ts.net`, emits no
   mount-escaping redirects.
2. the user adds grant `tag:ingress → <backend>:tcp:<port>` and
   `hosts` aliases (v4+v6) if needed.
3. Add one `tailscale_ingress_routes` entry; run template tests.
4. Deploy scoped playbook; verify through the actual connector for
   that backend plus curl-with-bearer as a diagnostic; record
   actual reachability for the new route; verify existing routes
   still work.
5. Point the new connector at
   `https://ingress.tail1d4696.ts.net/wsl`.

No container, ACL-structure, or cert changes per backend. A future
`/pi/` backend must be dialed via the Pi host's tailnet IP
(hairpin through WireGuard, ACL semantics preserved), never via
the Docker bridge gateway, and must bind the tailnet IP or
localhost-with-forwarding — decided when `/pi/` is real.

## Upgrade / rollback

Re-resolve from the registry (Docker Hub/GHCR API or
`docker manifest inspect`): newest stable exact-patch tag (check
whether a newer patch/minor superseded the pin; a minor-line jump
is a deliberate recorded decision), verify a `linux/arm64`
manifest, record the manifest-list digest. Bump
`tailscale_ingress_image_version` + `tailscale_ingress_image_digest`
(+ arm64 manifest digest) together, update the template test pin,
redeploy, re-run the spike verification list (remote-target
proxying, prefix strip incl. bare mount, SO_MARK, cert, caps/
read-only still sufficient, connector end-to-end). Never a
floating tag, never `pull` hoping the tag moved. Rollback is
reverting the pin and redeploying; state is version-tolerant
within reason, but a major downgrade after state migration is not
guaranteed.

## Transmission safety

Separate compose project, directory, bridge network, and named
volume; no shared networks, no `network_mode: service:*`, no
cross-project `depends_on`. No daemon changes or handlers (above).
Every docker *compose* command that acts on the stack carries
`-p ingress` and the ingress compose file (the sole exception is
the read-only `docker compose version` plugin check);
`up -d --no-deps --pull never ingress`; never `down`, `down -v`,
`prune`, `kill`, or unscoped compose operations; pull is the
pinned ingress digest only, and skipped when already present.
The remaining docker commands are not compose at all and carry no
`-p`/`-f`: read-only `docker version`, `docker image inspect`
(pinned reference), `docker inspect` (ingress health; torrenter
ID + StartedAt snapshot), and `docker exec tailscale-ingress
tailscale serve status/status/debug prefs` status reads. None of
them mutates anything outside the ingress container, and none
targets a torrenter container except the read-only snapshot
inspect. No published ports, so no host
port conflicts. Resource limits bound CPU/memory/pids. The only
shared fate is the Docker daemon and host itself; kernel-mode TUN
and netfilter changes are confined to the ingress netns — host
iptables and the host tailscaled (exit node, `--ssh`) are
untouched. Ingress advertises no routes/exit node, accepts no
routes (`--accept-routes=false`), accepts no DNS, no SSH, no
shields-up (which would block the inbound :443 it exists to serve).

## Failure modes

| Failure | Effect | Recovery |
|---|---|---|
| Remote-target serve proxying broken on pinned build | 502 from Serve | Spike first; userspace+forwarder fallback |
| Pixel asleep / Dikciz down | 502 on `/dikciz/*` only | Expected; ingress and other routes unaffected |
| State volume lost | New identity, name/IP change, cert reissue | Re-enrollment runbook; avoid `down -v` |
| Auth key leaked before use | Attacker enrolls as `tag:ingress` | One-off + 1-day expiry + vault; check Machines for duplicates |
| Broad ACL allow remains | Ingress/backends reachable by members | Accepted v1; bearer gate; narrowing follow-up |
| Funnel attribute covers `autogroup:tagged` | Could become internet-facing | Policy audit; go-live blocker |
| Container LAN egress abused | Probing LAN/host services via NAT | No LAN routes; LAN-auth gate; egress restriction is a separate decision |
| SO_MARK/fwmark failure | Routing loops, wrong source IP, DERP-only | Spike assertions, incl. after restart/reconnect |
| Connector discovery/redirect mismatch | Connector fails despite curl OK | Spike gate is the actual connector; revise design deliberately |
| Grant written for wrong source identity | Narrowing later breaks connector | Confirm source identity (v4+v6) + resolver pre-grant |
| `TS_AUTH_ONCE` prefs drift | Declared config silently not in effect | Deploy-time prefs assert; deliberate correction |
| Cert issuance/renewal failure | TLS errors; `/readyz` may still pass | Real-handshake cert check at deploy; persist state |
| HTTPS not enabled tailnet-wide | Serve cannot get cert | Prerequisite check before enrollment |
| Name `ingress` taken | Node becomes `ingress-1` | Check before enrollment |
| Caps/read-only too tight | tailscaled fails to start | `NET_ADMIN` only first; add caps only on observed breakage |
| MCP streaming through Serve | SSE buffered/timed out | Spike with real `/mcp` session incl. long-lived stream |
| Host header rejected by backend | 4xx from Dikciz | Spike; backend allowlist change (Serve cannot rewrite Host) |
| Pi reboot / daemon restart | Restarts via `unless-stopped`, state intact | Verify after next natural reboot; do not reboot Pi for this |

Logs: `docker logs tailscale-ingress` (journald-backed). If ingress
silently dies, `docker compose -p ingress up -d` / inspect logs;
state persists across all of it. The role never uses `docker kill`
on this service.
