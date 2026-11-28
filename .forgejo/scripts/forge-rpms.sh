#!/bin/bash
# The newest workloadctl and workloadctl-vm in group WL_GROUP, and the newest
# moatery in group MOAT_GROUP, of REPO, a Forgejo RPM registry, under DEST as
# the build contexts that stand in for hypervisor.Containerfile's workloadctl
# and moatery stages. Prints the commit the workloadctl RPM names, or nothing
# when it names none.
#
# The registry signs its metadata, not its packages: dnf refuses metadata
# the registry's key (rpm-registry.gpg) did not sign, and a package whose
# checksum is not the one the metadata names. moatery installs into its
# Fedora's Python, so the registry holds a build per Fedora: main's in the
# group fedora-<version> with the workloadctl RPMs beside it, and a branch's
# in branch-<slug>-fedora-<version> (each repository's branch-names script).
#
#   bash .forgejo/scripts/forge-rpms.sh "$SERVER/api/packages/$OWNER/rpm" \
#     WL_GROUP MOAT_GROUP DEST
set -euo pipefail
repo=$1
wl_group=$2
moat_group=$3
dest=$4
key=$(realpath "$(dirname "$0")/../rpm-registry.gpg")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# dnf's options for GROUP as the repository ID. A repository dnf cannot load
# is otherwise skipped, and then holds nothing.
from() {
  local id=$1
  opts=(-y --repofrompath="$id,$repo/$2" --repo="$id"
        --setopt="$id.skip_if_unavailable=0"
        --setopt="$id.repo_gpgcheck=1" --setopt="$id.gpgcheck=0"
        --setopt="$id.gpgkey=file://$key")
}

# The newest version-release of NAME in the repository `from` set. Refreshed:
# the ID reads another group on another run, and the download that follows
# reads what this fetched.
newest() {
  local vr
  vr=$(dnf repoquery -q --refresh "${opts[@]}" --latest-limit=1 \
    --qf '%{version}-%{release}\n' "$1")
  if [ -z "$vr" ]; then
    echo "::error::no $1 in $2" >&2
    return 1
  fi
  echo "$vr"
}

from forge-workloadctl "$wl_group"
wl_opts=("${opts[@]}")
# workloadctl-vm requires workloadctl at its exact version and release.
wl_vr=$(newest workloadctl "$wl_group")
from forge-moatery "$moat_group"
moat_opts=("${opts[@]}")
moat_vr=$(newest moatery "$moat_group")
dnf download -q "${wl_opts[@]}" --arch=noarch --destdir="$work/rpms" \
  "workloadctl-$wl_vr" "workloadctl-vm-$wl_vr"
dnf download -q "${moat_opts[@]}" --arch=noarch --destdir="$work/rpms" \
  "moatery-$moat_vr"
mkdir -p "$dest/workloadctl" "$dest/moatery"
for pair in workloadctl-[0-9]:workloadctl/workloadctl \
            workloadctl-vm-:workloadctl/workloadctl-vm moatery-:moatery/moatery; do
  # Unquoted: workloadctl-[0-9] is a pattern. mktemp names have no spaces.
  set -- $work/rpms/${pair%%:*}*.rpm
  if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
    echo "::error::expected one ${pair%%:*}* RPM, got $#" >&2
    exit 1
  fi
  install -m 0644 "$1" "$dest/${pair#*:}.rpm"
done
rpm -qp --qf '%{VCS}' "$dest/workloadctl/workloadctl.rpm" | grep -v '^(none)$' || true
