#!/usr/bin/env python3
"""The registry.local mirror ships only where the homelab CA ships.

`registries.conf.d/mirrors.conf` points docker.io, ghcr.io, quay.io,
codeberg.org and registry.fedoraproject.org at a registry.local mirror that is
tried *first*. registry.local resolves over mDNS — the image enables avahi and
puts mdns4_minimal ahead of dns in nsswitch, and .local is mDNS's own domain —
so the name is claimable by anything on the link. Two things keep that from
being a hijack of every third-party pull, and both are one edit away from being
lost:

  * the mirror is installed only inside the ca-trust-inject conditional, so the
    public ghcr image (no homelab CA, no meaning for the name) never gets it;
  * TLS verification is on, so an impostor needs a cert the homelab CA chain
    validates.

policy.json does not backstop either one: those five scopes are
allowlisted-unverified, and the policy is keyed on the ref the user wrote, not
on the host actually contacted. An unconditional COPY, or `insecure = true`,
would reopen it silently — nothing would fail, pulls would just quietly start
trusting whoever answered.
"""
import re
import unittest

from tests import REPO_ROOT

CONTAINERFILE = REPO_ROOT / "hypervisor.Containerfile"
MIRRORS = REPO_ROOT / "registries.conf.d" / "mirrors.conf"

# A `RUN ...` stanza with its line continuations folded in.
RUN_BLOCK = re.compile(r"^RUN .*?(?<!\\)$", re.MULTILINE | re.DOTALL)


def _run_blocks(text: str) -> list[str]:
    """Every RUN instruction in the file, backslash-continuations joined."""
    blocks, current = [], None
    for line in text.splitlines():
        if current is not None:
            current.append(line)
            if not line.rstrip().endswith("\\"):
                blocks.append("\n".join(current))
                current = None
        elif line.startswith("RUN "):
            current = [line]
            if not line.rstrip().endswith("\\"):
                blocks.append(line)
                current = None
    if current is not None:
        blocks.append("\n".join(current))
    return blocks


class TestRegistryMirrorIsGated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.containerfile = CONTAINERFILE.read_text()
        cls.mirrors = MIRRORS.read_text()

    def _directives(self) -> str:
        """The file with comments and blank lines stripped."""
        return "\n".join(line for line in self.mirrors.splitlines()
                         if line.strip() and not line.lstrip().startswith("#"))

    def test_mirror_is_never_copied_straight_into_etc(self):
        # A bare `COPY registries.conf.d/mirrors.conf /etc/...` is the
        # regression: it puts the mirror in the public image too.
        for line in self.containerfile.splitlines():
            if line.startswith("COPY ") and "mirrors.conf" in line:
                self.assertNotIn("/etc/containers", line, line)

    def test_the_only_install_into_etc_is_ca_gated(self):
        installing = [b for b in _run_blocks(self.containerfile)
                      if "mirrors.conf" in b
                      and "/etc/containers/registries.conf.d" in b]
        self.assertEqual(len(installing), 1, self.containerfile)
        # Same block must be the one testing for an injected anchor, so the
        # mirror cannot outlive the CA that secures it.
        self.assertIn("ca-trust-inject", installing[0])
        self.assertIn(".crt", installing[0])

    def test_tls_verification_stays_on(self):
        # `insecure = true` disables the only check standing between a spoofed
        # mDNS reply and every mirrored pull. Directives only — the file's own
        # header explains why the flag is absent, and saying so is not setting
        # it.
        self.assertNotIn("insecure", self._directives())

    def test_every_mirror_is_its_upstreams_namespace_in_the_cache(self):
        locations = re.findall(r"^location = \"(.+)\"$", self._directives(),
                               re.MULTILINE)
        # One [[registry]] + one [[registry.mirror]] per upstream. The mirror
        # is the cache's namespace for that upstream: zot syncs only names
        # under a destination, so a bare registry.local mirror would send the
        # cache's own repositories upstream.
        self.assertEqual(len(locations) % 2, 0, locations)
        pairs = list(zip(locations[::2], locations[1::2]))
        self.assertGreater(len(pairs), 0)
        for upstream, mirror in pairs:
            self.assertEqual(mirror, f"registry.local/{upstream}")


if __name__ == "__main__":
    unittest.main()
