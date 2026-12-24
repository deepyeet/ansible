# slot_sniper_coord

Runs the slot-sniper coordinator as one container in the Pi's root
Docker stack (owner decision 2026-12-20). Full design:
`slot-sniper-go/docs/DEPLOY_DOCKER_ANSIBLE.md`. `files/Dockerfile` mirrors `slot-sniper-go/Dockerfile` (canonical there); keep identical.

**Prep-deployed 2026-12-20, not enrolled.** The guard
`slot_sniper_coord_enabled` defaults `false` and the playbook
`playbooks/slot-sniper-coord.yml` is not imported by `site.yml`.
On 2026-12-20 the owner authorized a prep-mode deploy on the Pi:
`enabled=true`, `enroll=false`, `slot_sniper_coord_prep_loopback=true`,
image tag = slot-sniper-go git short hash. Prep mode runs the live
image with `--unsafe-loopback-test` (container-internal 127.0.0.1
only, synthetic placeholder principals, `network_mode: none`, no
tsnet volume mount, no auth key) — it proves image, hardening,
state, doctor, backup, and isolation while enrolling nothing and
dialing nothing. Enrollment (steps below) replaces prep mode:
real config principals, `prep_loopback=false`, `enroll=true` once.
Nothing here creates auth keys or touches ACLs/tags. Applying with
the guard off is a no-op.

## Owner steps at enrollment time

1. Merge the PR (owner merges; the agent's GitHub App cannot open
   PRs on this repo).
2. Tailnet policy: define `tag:r-ss-coord` / `tag:p-ss-exec` /
   `tag:p-ss-agent-ctl` owners and the grants (paper-only until now).
3. Place source on the Pi at `~/src/slot-sniper-go` (or set
   `slot_sniper_coord_source_dir`), at the exact commit being
   deployed.
4. Place `/srv/slot-sniper/config/coord.toml` and
   `policy.toml` by hand (shape below; files `0640`, group = the
   container GID 10001 so the container can read them), or capture
   them into vault as `vault_slot_sniper_coord_toml` /
   `vault_slot_sniper_policy_toml` and set
   `slot_sniper_coord_manage_config: true`: the role then copies
   the vault contents verbatim (no_log, diff suppressed) and
   force-recreates the container when either file changes.
   Default is off, leaving hand-placed files untouched.
5. Set vars (group_vars/monolith or `-e`):
   `slot_sniper_coord_enabled: true`,
   `slot_sniper_coord_image_tag: <git short hash>`,
   `slot_sniper_coord_enroll: true` for the first apply only.
6. Place Docker's default seccomp profile matching the Pi's engine
   version at `/srv/slot-sniper/seccomp-default.json` (moby/profiles
   `seccomp/default.json` at the matching tag). The role derives
   `seccomp.json` = default + `adjtimex` allow; without it the
   clock-sync check gets EPERM and no lease claim ever succeeds.
   Never grant `CAP_SYS_TIME` instead.
7. Place `/srv/slot-sniper/enroll.env` (mode `0600`,
   one line `TS_AUTHKEY=<one-time, pre-approved, tag:r-ss-coord key>`).
   Never in git, never in vault.
8. Apply: `ansible-playbook playbooks/slot-sniper-coord.yml`.
   The role builds the image on the Pi, runs `doctor` as a
   pre-start gate, starts only the `coord` service, and waits for
   the healthcheck.
9. Immediately after it is healthy: delete/blank `enroll.env`, set
   `slot_sniper_coord_enroll: false`, re-apply (container recreates
   without the key; node identity persists in `state/tsnet/`).

## coord.toml shape (container paths)

```toml
data_dir = "/var/lib/slot-sniper"
db_path = "/var/lib/slot-sniper/state.db"
tsnet_hostname = "ss-coord"
tsnet_state_dir = "/var/lib/slot-sniper/tsnet"
policy_path = "/etc/slot-sniper/policy.toml"
listen_addr = ":443"
use_tls = false

[[principals]]
id = "owner-1"
class = "owner"
user_login = "<owner tailnet login>"
allowed_node_ids = ["<owner device StableID>"]
accounts = ["*"]

[[principals]]
id = "agent-1"
class = "agent_ctl"
required_tag = "tag:p-ss-agent-ctl"
node_id = "<agent ctl node StableID, after it enrolls>"
accounts = ["<bounded account>"]
```

`policy.toml` is the bootstrap policy (later changes go through
`ctl policy apply`); doctor audits both files before every start.

**Policy drift:** with `slot_sniper_coord_manage_config: true`,
vault is the source of truth for both files. A `ctl policy apply`
(or hand edit) on the Pi that is not captured back into vault
will be reverted on the next apply, and the container
force-recreated. Capture first, then apply.

## Update / rollback

Bump `slot_sniper_coord_image_tag` to the new git short hash, update
the placed source to that commit, re-apply. Rollback is the same
with the previous hash (old images remain on the Pi; prune by hand).
State is untouched by image changes; DB migrations run on coord
start (doctor gate applies/checks them first).

## Removal

Set `slot_sniper_coord_enabled: false` stops managing it but does
not delete anything. Full removal, owner-run on the Pi:
`docker compose -f /srv/slot-sniper/compose.yaml down`
(add `-v` only if also destroying state — the bind-mounted
`state/` dir still needs a manual `rm -rf` decision), remove the
backup cron entry, revert the ansible merge, and delete the
`ss-coord` node + tag grants in the Tailscale console.

Source/seccomp recreation: role clones pinned slot_sniper_coord_repo_commit from deepyeet/slot-sniper-go via vault deploy key to /srv/slot-sniper/src; seccomp base vendored files/seccomp/default.json sha256 01536f1d1df938ae611eba20d6349e0de7a99b6ecdee1549427a0b01b8301e28 (Docker 29.1.3). Config vault-managed by default.
