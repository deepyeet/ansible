# deskgw Ansible role (Pi, Lightroom gateway; host RDP disabled by default)

Replaces `deploy/install-pi.sh` + `deploy/u10-pi-deskgw.sh` root scripts.
Owner runs it against the Pi; a routine run must not downgrade the
live gateway, rewrite its config, or restart it under a lease (below).

## Use (in ansible repo)
No prebuilt deskgw artifact: the role clones the deskgw source repo on the Pi
at a pinned commit and builds the release archive there during the run,
so an empty Pi + this repo + vault recreates the service. The one
prebuilt binary is ironrdp-agent (below), pinned by sha256. The source pin (`deskgw_repo_url`, `deskgw_repo_commit`, full 40-char
SHA) lives only in `roles/deskgw/defaults/main.yml` — that is the one
place to bump on upgrade. Never set it in the playbook `vars:` (they
outrank group_vars and would silently shadow a bump elsewhere) or in
group_vars. Owner sets `deskgw_enabled: true` (the playbook already
does), optionally `deskgw_repo_subdir` (default `connector/deskgw`)
private repo cloned over SSH (`git@github.com:deepyeet/deskgw.git`) with read-only deploy key from vault `vault_deskgw_deploy_key`, installed root-only 0600 at `deskgw_repo_key_file` (default `/opt/deskgw/deploy_key`). Run
`deploy/make-vault-bearer.sh` once (vault password prompt only).

```yaml
- hosts: monolith
  become: true
  roles:
    - role: deskgw
      tags: [deskgw]
```

Check first: `ansible-playbook playbooks/deskgw.yml --check --diff --tags deskgw`
Apply: `ansible-playbook playbooks/deskgw.yml --tags deskgw`
Note: check mode skips clone/build/extraction/provision/start and the
ironrdp-agent download/install, so clean check does not prove those.

## Relay (lrcrelay, Windows host)
Same source repo, same pinned commit, subdir `connector/lrcrelay`.
Not built by this Pi role. Build from source on any Go machine:
`git clone <repo> && git checkout <commit> && cd connector/lrcrelay &&
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -ldflags='-s -w' -o lrcrelay.exe .`
then install on juju-pc with `deploy/install-host.ps1` (hash the exe you
just built; pairing code from `deskgwctl pair`). `deploy/build-artifacts.sh`
remains as a convenience builder, not a deployment dependency.

## Secrets
None in repo. `deploy/make-vault-bearer.sh` generates the bearer and
encrypts it into group_vars/monolith/vault.yml via ansible-vault
encrypt_string (owner types vault password once, value never shown);
role passes it via stdin with
no_log, never prints it. Without it provisioning is manual (role prints the
command, service not started). Pairing code is not printed by the role;
retrieve after start: `sudo -u deskgw /opt/deskgw/current/bin/deskgwctl pair`.
Keys/config generated on target under `/var/lib/deskgw` (0700). Re-runs never
rotate secrets.

## What it does
deskgw system user nologin, state/run 0700, git+python3 ensured, source
cloned root-only to /opt/deskgw/src/<commit>, HEAD==pin and clean tree
asserted. An existing /opt/deskgw/<commit12> release is diffed
(`diff -r` against the checkout, excluding tests and __pycache__)
*before* anything extracts over it: a mismatch — hand-made, partial,
or hand-edited live release — fails the run untouched, and the
operator renames it aside (never deletes it) and re-runs. A matching
release is not re-extracted at all. Only a release dir with neither
package present gets the archive built on target in root-only
/opt/deskgw/archives and extracted into it, then diffed again against
the checkout to prove the archive was faithful. Then the commit is
written to /opt/deskgw/<commit12>/RELEASE, current symlink + bin/
wrappers, hardened systemd unit, disk gate, and pinned ironrdp-agent
installed to /opt/deskgw/ironrdp-agent (root:root 0755; see Host RDP).
Idempotent: a same-pin re-run with everything already in place
extracts nothing, downloads no ironrdp-agent (an already-correct
binary skips it), changes no wrapper/symlink/unit, and therefore
notifies no restart. Check-mode safe (clone/build/provision and the
ironrdp-agent download/install skipped in check).

Lease guard: before installing ironrdp-agent, extracting a release,
or flipping wrappers/symlink/unit — every mutation that can notify a
restart — the role runs `deskgwctl status` as deskgw; an active lease
fails the run before anything is mutated (a restart would end it),
even for a would-be no-op re-run, unless `-e deskgw_force=true`. A
failed status (fresh Pi, service down) continues. Arm: `sudo -u deskgw /opt/deskgw/current/bin/deskgwctl arm lr-write --minutes 480 --reason edits`
The role also owns the agent API tailscale serve entry (https 8443 ->
127.0.0.1:58791, `deskgw_tailscale_serve_https_port`/`_target`):
serve status is read first, `tailscale serve --bg` runs only when the
entry is missing/wrong, and the entry is re-asserted after, so re-runs
report no change. After the health check (401 unauth) the role runs
`deskgw selfcheck` as deskgw against the live config and fails on any
failed check except a sole HOST_DISABLED (intentionally disabled host;
not accepted when manage+enable were requested). Verify muse cannot
read /var/lib/deskgw, reboot no-lease test. Disabled by default:
deskgw_enabled in group_vars/monolith/vars.yml.

## Upgrade / rollback
Upgrade: bump deskgw_repo_commit in roles/deskgw/defaults/main.yml
(the only pin), re-run; new commit release dir, current
symlink flips, handler restarts, health check (401 unauth) verifies.
Rollback: set deskgw_repo_commit back to the previous SHA and re-run
(source/archive/release for it are retained); config/secrets unchanged.
ironrdp-agent upgrade/rollback: bump deskgw_ironrdp_agent_version,
deskgw_ironrdp_agent_url, deskgw_ironrdp_agent_archive_sha256 (from the
upstream release's .sha256 sidecar) and
deskgw_ironrdp_agent_binary_sha256 (sha256 of the extracted binary)
together in defaults, then re-run; the role downloads only when the
installed binary differs from the pin and asserts the result.
Removal: disable service, remove unit,
/opt/deskgw, /var/lib/deskgw, deskgw user.

## Host RDP (disabled by default, DESIGN-RDP)
Release archive ships `deskgw` + `desklib`; role installs `python3-pil`
and `python3-cryptography` (ES256 passkey verification, fail-closed
without it);
unit sets HOME/XDG_RUNTIME_DIR=/run/deskgw. `deskgw_host_rdp_manage`
(default false) gates whether the role owns the host_rdp block in
config.json at all: false leaves the live block byte-identical (the
role prints "live host_rdp block left unchanged"), so a hand-edited
enabled block survives routine runs. Only set it true once host,
username, domain and cert pin all come from vault. Host stays off
unless manage is true and `deskgw_host_rdp_enabled: true` plus tailnet
host, username, cert_sha256 and
binary_sha256 pins (role asserts them, the binary checksum, and that the
password overlay pre-exists as a 0600 regular file owned by deskgw — it is
never read). The role merges only connection parameters + overlay PATH into
config.json via `deskgw host-config` (stdin JSON); no password value ever
passes through Ansible, the repo, or config. Owner passkey page (U11)
is disabled by default (`deskgw_owner_enabled: false`); enabling needs
manage+host enabled, exact `deskgw_owner_origin`
(https://<rp_id>:8444) and matching `deskgw_owner_rp_id`, listens on
loopback `deskgw_owner_port` (58792) only, and must be served as
tailscale serve 8444 with a phone-only tailnet policy (never the PC;
that serve entry is not managed by this role), then enrolled via
`deskgwctl owner-enroll`. The pre-U11 `deskgw_owner_token_sha256` var
is gone. The ironrdp-agent binary is no longer an owner-side step:
whenever the role is enabled it installs the pinned upstream release
(defaults: deskgw_ironrdp_agent_version 0.2.0, linux-arm64 archive from
github.com/Devolutions/IronRDP, archive + binary sha256 pins) to
/opt/deskgw/ironrdp-agent root:root 0755, staging the archive under
root-only /opt/deskgw/archives. It is installed before host RDP is ever
enabled and is not executed while host RDP is disabled;
deskgw_host_rdp_binary_sha256 defaults to the installed binary's pin.
Still owner-side before any enable: U0 spike, Windows firewall Pi-only
3389, tailnet ACL, and extending monolith nftables muse/muse2 egress
drop to host:3389.
Rollback: `deskgw_host_rdp_manage: true` with
`deskgw_host_rdp_enabled: false`, re-run (merges the disabled block),
revoke lease, remove overlay + firewall rule; Lightroom untouched.
With manage false a re-run changes nothing in config.json, by design.
