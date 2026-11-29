#!/usr/bin/env python3
"""The NVIDIA image's systemd-modules-load loads one module at a time.

nvidia.conf lists four modules that all depend on nvidia, whose softdeps
reach a module the autoload block maps to `install ... /bin/false`. Loaded
in parallel, a sibling's SIGCHLD can interrupt the main thread's wait on a
concurrent load of the same file, and the kernel returns EINTR rather than
restarting it. A drop-in installed where systemd does not read it, or a
variable name systemd does not read, would still build green.
"""
import re
import unittest

from tests import REPO_ROOT

CONTAINERFILE = REPO_ROOT / "hypervisor-nvidia-negativo17.Containerfile"
DROP_IN = REPO_ROOT / "systemd" / "modules-load-serial.conf"
TARGET = "/usr/lib/systemd/system/systemd-modules-load.service.d/50-serial.conf"


class SerialModulesLoad(unittest.TestCase):

    def test_the_drop_in_is_installed_over_the_service(self):
        containerfile = CONTAINERFILE.read_text().replace("\\\n", " ")
        self.assertRegex(containerfile,
                         r"COPY systemd/modules-load-serial\.conf\s+"
                         + re.escape(TARGET))

    def test_it_sets_one_probe_thread(self):
        lines = [ln.strip() for ln in DROP_IN.read_text().splitlines()
                 if not ln.startswith("#")]
        self.assertEqual(lines[0], "[Service]")
        self.assertIn("Environment=SYSTEMD_MODULES_LOAD_NUM_THREADS=1", lines)


if __name__ == "__main__":
    unittest.main()
