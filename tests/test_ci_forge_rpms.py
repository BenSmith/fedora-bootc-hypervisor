"""The Forgejo hypervisor builds install workloadctl and moatery from the forge.

Each repository's Forgejo CI publishes main's RPMs to the forge's RPM
registry, and a dispatch on a branch that branch's to groups of its own.
The Forgejo hypervisor workflows fetch the newest with forge-rpms.sh, main's
or, in the branch workflow, each package from the group the dispatch names, and hand them to the build as contexts named as hypervisor.Containerfile's fetch
stages: a context of any other name is ignored, and the image quietly gets
the Copr release. The runtime gate checks workloadctl out at the commit the
image's label names. The registry signs its metadata, not its packages, so
dnf checks the metadata against the registry's key and each package against
the metadata's checksum. These run the steps' own scripts, and
forge-rpms.sh against stand-ins for dnf and rpm.
"""
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests import REPO_ROOT
from tests.test_ci_shared_runner import HYPERVISOR, jobs, steps

WORKFLOWS = REPO_ROOT / ".forgejo" / "workflows"
SCRIPT = REPO_ROOT / ".forgejo" / "scripts" / "forge-rpms.sh"
FETCH = "Fetch forge RPMs"
BUILD = "Build base hypervisor"
LABEL = "workloadctl.commit"

BRANCH = "build-hypervisor-branch.yml"
# The workflows with an `rpms` input, the Copr releases one choice.
COPR = tuple(w for w in HYPERVISOR if w != BRANCH)

# A group named in STUB_EMPTY holds nothing; any other holds every package
# at STUB_VR, and a download leaves each package it is asked for.
DNF = """#!/bin/bash
echo "$@" >> "$STUB_ARGS"
[ -z "$STUB_REFUSE" ] || exit 1
for a; do case "$a" in --repofrompath=*) group=${a##*/} ;; esac; done
case "$1" in
  repoquery)
    [ -z "$STUB_VR" ] || [ "$group" = "$STUB_EMPTY" ] || echo "$STUB_VR" ;;
  download)
    for a; do case "$a" in --destdir=*) d=${a#--destdir=} ;; esac; done
    mkdir -p "$d"
    for a; do case "$a" in -*|download) ;;
      *) echo "$a $group" > "$d/$a.noarch.rpm" ;; esac; done ;;
esac
"""
RPM = """#!/bin/bash
printf '%s' "$STUB_VCS"
"""


def run_script(step):
    return textwrap.dedent(step.split("        run: |\n", 1)[1])


def base_steps(workflow):
    job = jobs((WORKFLOWS / workflow).read_text())["base"]
    return {step.split("\n", 1)[0]: step for step in steps(job)}


class ForgeRpms(unittest.TestCase):

    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.work)])
        self.bin = self.work / "bin"
        self.bin.mkdir()
        for name, text in (("dnf", DNF), ("rpm", RPM)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    def env(self, **extra):
        return {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
                "STUB_VR": "1.0-1", "STUB_VCS": "(none)",
                "STUB_ARGS": str(self.work / "dnf-args"), **extra}

    def fetch(self, wl="fedora-45", moat="fedora-45", **extra):
        dest = self.work / "dest"
        done = subprocess.run(["bash", str(SCRIPT), "https://forge.example/rpm",
                               wl, moat, str(dest)], env=self.env(**extra),
                              capture_output=True, text=True)
        return done, dest

    def test_it_lays_out_what_the_fetch_stages_leave(self):
        done, dest = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        containerfile = (REPO_ROOT / "hypervisor.Containerfile").read_text()
        for stage, rpm, built in (
                ("workloadctl", "workloadctl", "workloadctl-1.0-1"),
                ("workloadctl", "workloadctl-vm", "workloadctl-vm-1.0-1"),
                ("moatery", "moatery", "moatery-1.0-1")):
            with self.subTest(rpm=rpm):
                self.assertIn(f"COPY --from={stage} /{rpm}.rpm ", containerfile)
                self.assertEqual((dest / stage / f"{rpm}.rpm").read_text(),
                                 built + " fedora-45\n")

    def test_each_package_comes_from_its_own_group(self):
        """A branch of one repository beside main of the other: each
        call reads one group, the one named for what it fetches."""
        done, dest = self.fetch(wl="branch-a-fedora-45", moat="fedora-45")
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = (self.work / "dnf-args").read_text().splitlines()
        self.assertEqual(len(calls), 4)
        for call in calls:
            groups = re.findall(r"--repofrompath=(\S+)", call)
            # The package queried or fetched is the call's last argument.
            moatery = call.split()[-1].startswith("moatery")
            with self.subTest(call=call):
                self.assertEqual(groups, [
                    "forge-moatery,https://forge.example/rpm/fedora-45"
                    if moatery else
                    "forge-workloadctl,https://forge.example/rpm/"
                    "branch-a-fedora-45"])
        self.assertEqual((dest / "moatery/moatery.rpm").read_text(),
                         "moatery-1.0-1 fedora-45\n")
        self.assertEqual((dest / "workloadctl/workloadctl-vm.rpm").read_text(),
                         "workloadctl-vm-1.0-1 branch-a-fedora-45\n")

    def test_a_group_without_moatery_is_refused_by_name(self):
        done, dest = self.fetch(moat="branch-nonesuch-fedora-45",
                                STUB_EMPTY="branch-nonesuch-fedora-45")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no moatery in branch-nonesuch-fedora-45", done.stderr)
        self.assertEqual(list(dest.rglob("*.rpm")), [])

    def test_each_workflow_passes_the_groups_of_the_version_it_builds(self):
        """moatery installs into its Fedora's Python: a Fedora 45 image
        (Python 3.15) refused the Fedora 44 build the runner had made."""
        for workflow in COPR:
            with self.subTest(workflow=workflow):
                step = base_steps(workflow)[FETCH]
                self.assertIn('forge-rpms.sh "$REPO" \\\n'
                              '            "fedora-$VERSION" "fedora-$VERSION" '
                              '"$dir")', step)
                text = (WORKFLOWS / workflow).read_text()
                self.assertTrue(
                    "VERSION: ${{ matrix.fedora_version }}" in step
                    or "\n  VERSION: '" in text)
        step = base_steps(BRANCH)[FETCH]
        self.assertIn('forge-rpms.sh "$REPO" \\\n'
                      '            "$WORKLOADCTL_GROUP" "$MOATERY_GROUP" "$dir")',
                      step)
        for name in ("workloadctl_group", "moatery_group"):
            self.assertIn(f"{name.upper()}: ${{{{ needs.setup.outputs.{name} }}}}",
                          step)

    def test_it_prints_the_commit_the_workloadctl_rpm_names(self):
        done, _ = self.fetch(STUB_VCS="0123abc")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "0123abc")
        done, _ = self.fetch()
        self.assertEqual(done.stdout, "")

    def test_metadata_the_registry_key_did_not_sign_is_refused(self):
        """The packages are unsigned: gpgcheck would refuse every one, and
        without repo_gpgcheck nothing is checked at all."""
        text = SCRIPT.read_text()
        for opt in ('--setopt="$id.repo_gpgcheck=1"',
                    '--setopt="$id.gpgcheck=0"',
                    '--setopt="$id.gpgkey=file://$key"'):
            self.assertIn(opt, text)
        self.assertIn('/../rpm-registry.gpg")', text)
        self.assertTrue((REPO_ROOT / ".forgejo" / "rpm-registry.gpg").read_text()
                        .startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----"))
        done, dest = self.fetch(STUB_REFUSE="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(dest.rglob("*.rpm")), [])

    def test_a_registry_without_workloadctl_is_refused(self):
        done, _ = self.fetch(STUB_VR="")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no workloadctl in fedora-45", done.stderr)

    def test_an_unreachable_registry_is_an_error_not_an_empty_one(self):
        """dnf skips a repository it cannot load and reports what the others
        hold: here, nothing, the same as an empty registry."""
        self.assertIn('--setopt="$id.skip_if_unavailable=0"', SCRIPT.read_text())

    def test_workloadctl_vm_is_fetched_at_workloadctls_version(self):
        self.assertIn('"workloadctl-$wl_vr" "workloadctl-vm-$wl_vr"',
                      SCRIPT.read_text())

    def test_the_workflows_fetch_them_unless_dispatched_for_copr(self):
        """The branch workflow has no Copr choice: its point is the forge's
        groups."""
        named = base_steps(BRANCH)
        self.assertLess(list(named).index(FETCH), list(named).index(BUILD))
        self.assertNotIn("\n        if:", named[FETCH])
        self.assertNotIn("\n      rpms:\n", (WORKFLOWS / BRANCH).read_text())
        for workflow in COPR:
            with self.subTest(workflow=workflow):
                named = base_steps(workflow)
                names = list(named)
                self.assertLess(names.index(FETCH), names.index(BUILD))
                self.assertIn("        if: inputs.rpms != 'copr'\n", named[FETCH])
                text = (WORKFLOWS / workflow).read_text()
                self.assertRegex(text, r"rpms:\n(?:        .*\n)*?"
                                       r"        default: 'forge'\n")

    def test_a_fetch_that_fails_fails_the_build(self):
        for workflow in HYPERVISOR:
            with self.subTest(workflow=workflow):
                stub = self.work / workflow / ".forgejo" / "scripts" / SCRIPT.name
                stub.parent.mkdir(parents=True)
                stub.write_text("exit 1\n")
                output = self.work / workflow / "output"
                done = subprocess.run(
                    ["bash", "-e", "-c", run_script(base_steps(workflow)[FETCH])],
                    cwd=self.work / workflow, capture_output=True, text=True,
                    env=dict(os.environ, GITHUB_OUTPUT=str(output),
                             GITHUB_WORKSPACE=str(self.work / workflow)))
                self.assertNotEqual(done.returncode, 0)

    def build_args(self, workflow, **env):
        """What the build step hands `sudo`, given the fetch's outputs."""
        argv = self.work / "argv"
        sudo = self.bin / "sudo"
        sudo.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {argv}\n')
        sudo.chmod(0o755)
        named = base_steps(workflow)
        self.assertIn("FORGE_RPMS: ${{ steps.forge.outputs.dir }}", named[BUILD])
        self.assertIn("WORKLOADCTL_COMMIT: ${{ steps.forge.outputs.commit }}",
                      named[BUILD])
        subprocess.run(["bash", "-e", "-c", run_script(named[BUILD])],
                       cwd=self.work, check=True, env=self.env(**env))
        return argv.read_text().splitlines()

    def test_the_build_is_given_them_as_the_fetch_stages(self):
        stages = re.findall(r"(?m)^FROM \S+ AS (\S+)$",
                            (REPO_ROOT / "hypervisor.Containerfile").read_text())
        for workflow in HYPERVISOR:
            with self.subTest(workflow=workflow):
                args = self.build_args(workflow, FORGE_RPMS="/f",
                                       WORKLOADCTL_COMMIT="0123abc")
                contexts = [args[i + 1] for i, a in enumerate(args)
                            if a == "--build-context"]
                self.assertEqual(contexts, ["workloadctl=/f/workloadctl",
                                            "moatery=/f/moatery"])
                for context in contexts:
                    self.assertIn(context.split("=")[0], stages)
                self.assertIn(f"{LABEL}=0123abc", args)

    def test_a_copr_build_is_given_neither(self):
        for workflow in COPR:
            with self.subTest(workflow=workflow):
                args = self.build_args(workflow, FORGE_RPMS="",
                                       WORKLOADCTL_COMMIT="")
                self.assertNotIn("--build-context", args)
                self.assertNotIn("--label", args)

    def test_github_builds_fetch_none(self):
        for path in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
            with self.subTest(workflow=path.name):
                self.assertNotIn(SCRIPT.name, path.read_text())

    def test_the_gate_checks_out_the_commit_the_image_is_labelled_with(self):
        job = jobs((WORKFLOWS / "runtime-gate.yml").read_text())["runtime-gate"]
        named = {step.split("\n", 1)[0]: step for step in steps(job)}
        pin = named["workloadctl at the image's commit or pin"]
        self.assertIn("ref: ${{ steps.pin.outputs.ref }}",
                      named["Checkout workloadctl"])
        sudo = self.bin / "sudo"
        sudo.write_text('#!/bin/bash\n[ "$2" != image ] || echo "$STUB_LABEL"\n')
        sudo.chmod(0o755)
        output = self.work / "output"
        output.touch()
        done = subprocess.run(["bash", "-e", "-c", run_script(pin)],
                              cwd=self.work, capture_output=True, text=True,
                              env=self.env(GITHUB_OUTPUT=str(output),
                                           STUB_LABEL="0123abc"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(output.read_text(), "ref=0123abc\n")
        self.assertIn(f'index .Labels "{LABEL}"', pin)


# Logs each call; a push leaves a digest where --digestfile says.
SUDO = """#!/bin/bash
echo "$@" >> "$STUB_SUDO"
prev=
for a; do [ "$prev" != --digestfile ] || echo sha256:feed > "$a"; prev=$a; done
"""


class BranchWorkflow(unittest.TestCase):
    """build-hypervisor-branch.yml: the quick build, its tags replaced
    whole by a custom one, its variants on the base it pushed."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.work)])
        self.bin = self.work / "bin"
        self.bin.mkdir()
        (self.bin / "sudo").write_text(SUDO)
        (self.bin / "sudo").chmod(0o755)
        self.text = (WORKFLOWS / BRANCH).read_text()

    def run_step(self, script, **env):
        output = self.work / "output"
        output.write_text("")
        log = self.work / "sudo"
        log.write_text("")
        done = subprocess.run(
            ["bash", "-e", "-c", script], cwd=REPO_ROOT,
            capture_output=True, text=True,
            env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
                 "TMPDIR": str(self.work), "GITHUB_OUTPUT": str(output),
                 "STUB_SUDO": str(log), "REGISTRY": "registry.example",
                 "VERSION": "45", **env})
        out = dict(line.split("=", 1) for line in
                   output.read_text().splitlines())
        return done, out, log.read_text()

    def setup(self, **env):
        script = run_script(jobs(self.text)["setup"])
        return self.run_step(script, **{"TAG": "", "WORKLOADCTL_BRANCH": "",
                                        "MOATERY_BRANCH": "", **env})

    def step(self, job, name):
        named = {s.split("\n", 1)[0]: s for s in steps(jobs(self.text)[job])}
        return named[name]

    def test_no_tag_is_the_quick_scheme_and_main_is_the_default(self):
        done, out, _ = self.setup()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(out["tag"], r"\A\d{8}-\d{4}\Z")
        self.assertEqual(out["custom"], "")
        self.assertEqual(out["workloadctl_group"], "fedora-45")
        self.assertEqual(out["moatery_group"], "fedora-45")

    def test_a_custom_tag_and_branches_are_passed_on(self):
        done, out, _ = self.setup(TAG="try-1.b", MOATERY_BRANCH="filters-design",
                                  VERSION="44")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((out["tag"], out["custom"]), ("try-1.b", "1"))
        self.assertEqual(out["moatery_group"], "branch-filters-design-fedora-44")
        self.assertEqual(out["workloadctl_group"], "fedora-44")

    def test_a_branch_is_named_as_its_repositorys_ci_names_it(self):
        """moatery's and workloadctl's branch-names: their tests hold the
        same branch to the same group."""
        for branch, group in (("Fix/no-Hosts.2", "branch-fix-no-hosts-2-fedora-45"),
                              ("main", "fedora-45")):
            with self.subTest(branch=branch):
                done, out, _ = self.setup(WORKLOADCTL_BRANCH=branch)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(out["workloadctl_group"], group)

    def test_a_tag_podman_cannot_push_is_refused(self):
        for tag in ("-x", "a b", "a/b", "x" * 65):
            with self.subTest(tag=tag):
                done, out, _ = self.setup(TAG=tag)
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn("tag", out)

    def test_the_labels_name_both_groups(self):
        build = self.step("base", BUILD)
        for name in ("workloadctl_group", "moatery_group"):
            self.assertIn(f"{name.upper()}: ${{{{ needs.setup.outputs.{name} }}}}",
                          build)
        done, _, argv = self.run_step(run_script(build), FORGE_RPMS="/f",
                                      WORKLOADCTL_COMMIT="", LOCAL_BUILD="b",
                                      WORKLOADCTL_GROUP="branch-a-fedora-45",
                                      MOATERY_GROUP="fedora-45")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--label workloadctl.group=branch-a-fedora-45 "
                      "--label moatery.group=fedora-45 ", argv)

    def push(self, job, custom, **env):
        name = "Tag and push base" if job == "base" else "Tag and push variant"
        return self.run_step(run_script(self.step(job, name)),
                             TAG="T", BASE_TAG="T", CUSTOM=custom, STABLE="45",
                             LOCAL_RECHUNKED="r", **env)

    def copies(self, argv):
        return re.findall(r"^skopeo copy .* (docker://\S+)$", argv, re.M)

    def test_a_custom_tag_moves_no_floating_tag(self):
        done, out, argv = self.push("base", "1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("push", argv)
        self.assertIn("registry.example/hypervisor-bootc:45-T\n", argv)
        self.assertEqual(self.copies(argv), [])
        self.assertEqual(out["digest"], "sha256:feed")
        for prefix, floating in (("", ""), ("negativo17-", "negativo17")):
            with self.subTest(prefix=prefix):
                done, out, argv = self.push(
                    "variant", "1", IMAGE="hypervisor-nvidia", PREFIX=prefix,
                    FLOATING=floating)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"hypervisor-nvidia:{prefix}45-T\n", argv)
                self.assertEqual(self.copies(argv), [])
                self.assertEqual(out["floating_tag"], "")

    def test_no_custom_tag_moves_the_quick_floating_tags(self):
        done, _, argv = self.push("base", "")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.copies(argv), [
            "docker://registry.example/hypervisor-bootc:45",
            "docker://registry.example/hypervisor-bootc:latest"])
        done, out, argv = self.push("variant", "", IMAGE="hypervisor-nvidia",
                                    PREFIX="negativo17-", FLOATING="negativo17")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.copies(argv), [
            "docker://registry.example/hypervisor-nvidia:negativo17-45",
            "docker://registry.example/hypervisor-nvidia:negativo17"])
        self.assertEqual(out["floating_tag"], "negativo17-45")

    def test_the_variants_build_on_the_digest_the_base_pushed(self):
        """With a custom tag <version> does not move, and another run can
        move it: a variant built on it has some other build's base."""
        self.assertIn("      digest: ${{ steps.push.outputs.digest }}\n",
                      jobs(self.text)["base"])
        self.assertIn("        id: push\n", self.step("base", "Tag and push base"))
        build = self.step("variant", "Build variant")
        self.assertIn("BASE_DIGEST: ${{ needs.base.outputs.digest }}", build)
        done, _, argv = self.run_step(run_script(build), CONTAINERFILE="c",
                                      BASE_DIGEST="sha256:feed",
                                      LOCAL_BUILD="b", NVIDIA_RPMS="")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--build-arg BASE=registry.example/hypervisor-bootc "
                      "--build-arg BASE_DIGEST=sha256:feed ", argv)
        done, _, argv = self.run_step(run_script(build), CONTAINERFILE="c",
                                      BASE_DIGEST="", LOCAL_BUILD="b",
                                      NVIDIA_RPMS="")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(argv, "")
        for containerfile in ("hypervisor-amd.Containerfile",
                              "hypervisor-nvidia-negativo17.Containerfile"):
            with self.subTest(containerfile=containerfile):
                self.assertIn("FROM ${BASE}${BASE_DIGEST:+@${BASE_DIGEST}}",
                              (REPO_ROOT / containerfile).read_text())


if __name__ == "__main__":
    unittest.main()
