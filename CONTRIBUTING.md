# Contributing to the hypervisor images

What the images are and how to install them are in [README.md](README.md);
[llms.txt](llms.txt) maps the files. The images are the delivery vehicle for
[workloadctl](https://github.com/BenSmith/workloadctl), where almost all
application logic lives; read that repository's
[CONTRIBUTING.md](https://github.com/BenSmith/workloadctl/blob/main/CONTRIBUTING.md)
and llms.txt before changing anything about workloads. This repository consumes
its RPM.

## Image build chain

```
fedora-bootc-minimal (built from upstream Fedora bootc manifests)
  └── hypervisor-bootc            (hypervisor.Containerfile — full stack)
      ├── hypervisor-nvidia:rpmfusion / :negativo17
      └── hypervisor-amd
```

`fedora-versions.yml` is the single source of truth for which Fedora versions
build and which is `:latest`/`stable`. The root `justfile` `{{tag}}` and
`{{fedora_version}}` are derived from it (via `fedora-versions.sh`). Images
are signed with a cosign key (not keyless OIDC) and verified against the
tracked `cosign.pub`; see [docs/ci-image-signing.md](docs/ci-image-signing.md).

## How the image gets workloadctl

- **Pinned releases from Copr.** `hypervisor.Containerfile` pins
  `ARG WORKLOADCTL_VERSION` and `ARG MOATERY_VERSION` (moatery is the egress
  inspector, credential broker and DNS responder workloadctl requires). One
  fetch stage per project downloads the RPM from its Copr project's chroot for
  the Fedora being built and checks it against the key committed as
  `copr/<project>.gpg` (`copr/fetch`). The image installs both, and
  `workloadctl-vm`, the VM workloads' host tools, from workloadctl's project at
  the same version. A workloadctl release that needs a newer moatery is
  refused by the image's own `dnf install`.
- **main's RPMs on the Forgejo builds.** The Forgejo hypervisor workflows
  install workloadctl, `workloadctl-vm` and moatery as main last published
  them to the forge's RPM registry (each repository's Forgejo CI uploads them
  on a push to main). `.forgejo/scripts/forge-rpms.sh` downloads the newest
  from the group of the Fedora being built (`fedora-<version>`: moatery
  installs into its Fedora's Python, so each Fedora has its own build), with
  dnf checking the registry's signed metadata against its key, committed as
  `.forgejo/rpm-registry.gpg` (the registry signs its metadata, not its
  packages). The build is given them as named contexts of the fetch stages'
  names, and the commit the workloadctl RPM names becomes the image label
  `workloadctl.commit`. Dispatching with `rpms: copr` builds the pinned Copr
  releases instead. A missing package or metadata the key did not sign fails
  the build. `hypervisor.Containerfile` itself knows only Copr.
- **Branch builds.** `build-hypervisor-branch.yml` (manual) is the quick
  build for Fedora 44 or 45 with workloadctl and moatery each from a group
  the dispatch names: a branch's (`branch-<slug>-fedora-<version>`, which a
  dispatch of that repository's Forgejo CI on the branch publishes) or
  main's, the default. The image is labelled `workloadctl.group` and
  `moatery.group`. With no `tag` it pushes the quick workflows' tags,
  floating ones moved; with `tag` T it pushes `<version>-T` and each
  variant's `<prefix><version>-T` only. The variants build on the digest
  the base pushed.
- **Local builds.** `WORKLOADCTL_LOCAL` / `MOATERY_LOCAL` (a checkout or an
  RPM) on `just build-base-local` replace a fetch stage with a named build
  context of the stage's name.
- **Bundle images.** The self-built bundles' images
  (`registry.local/workloads/<name>`) are workloadctl's: its repository builds,
  scans and signs them on this forge's runner, with the key this repository's
  `seal-signing-key.yml` seals.
- **Homelab packages.** The Forgejo builds also install every RPM in
  `registry.local/homelab-rpms`, an image a homelab repository publishes and
  signs with the same runner key; `verified-ref.sh` checks the signature and
  the build is given that digest as `HOMELAB_RPMS`. A missing or unsigned
  image fails the build. Every other build passes nothing and installs none.
- **Releases.** workloadctl's GitHub releases build into the
  `benjamin-coder-smith/workloadctl` Copr project through Packit; bumping
  `WORKLOADCTL_VERSION` to a released version is all the image needs.

## Conventions

- **No history in tracked files.** Comments state the present constraint and
  why it holds: no "used to be", no incident narrative, no dates, no audit or
  plan IDs, in tests either. History goes in commit messages.
- **Tracked files may not cite untracked docs.** A citation has to be
  followable from a clean checkout: don't cite a doc you intend to write
  later; write it, or state the fact inline instead.
  `tests/test_doc_citations.py` enforces this repo-wide (every `*.md`
  reference and every markdown link target in every tracked file must resolve
  to a tracked file). workloadctl's docs are its repository's, cited by URL.

## Commands

```bash
# --- the image's checks (tests/: Containerfiles, scripts, workflows; no podman) ---
just test

# --- image builds (root, requires podman; *-local skip the registry push) ---
just build-base-local                                   # hypervisor-bootc from local minimal
WORKLOADCTL_LOCAL=../workloadctl just build-base-local  # workloadctl from a checkout (or an RPM)
MOATERY_LOCAL=../moatery just build-base-local          # moatery from a checkout (or an RPM)
just build-nvidia-rpmfusion-local
just build-all-local
just build-iso-base                    # installer ISO
just aio-local                         # build + qcow2 + deploy to a libvirt VM
```

## CI

GitHub Actions (`.github/workflows/`) and a mirrored Forgejo runner
(`.forgejo/workflows/`) build images daily: minimal first, then every
hypervisor variant on it (07:00 UTC, midnight Pacific daylight time; GitHub
chains the hypervisor build to the minimal one, Forgejo schedules it at
09:00 UTC). Forgejo itself runs in a container, so container-in-container CI
builds don't work there; its runner is a VM workload (`runs-on: native`).

- `image-test.yml` (both forges) — **PR gate**: `just test`.
- `runtime-gate.yml` (Forgejo only) — **cadence gate**: the published image
  turned into a qcow2 by bootc-image-builder and booted under KVM with a swtpm
  vTPM, with workloadctl's runtime checks run against it, checked out at the
  commit the image's `workloadctl.commit` label names, or else the release the
  image pins (`v<WORKLOADCTL_VERSION>`; workloadctl's main until that tag
  exists). Weekly (Tue 11:00 UTC) and on dispatch.

workloadctl's own test workflows, its dev runtime rung included, are its
repository's.
