#!/usr/bin/env python3
"""Validate this repository's GitHub Actions workflows.

The repository ships one workflow per architecture (amd64/arm64/arm32, each in a
plain and a "release" variant). They are near-copies of each other, which makes
silent drift the main risk: a workflow can end up pulling the wrong platform or
writing the wrong output suffix and nothing would notice, because no workflow
runs on pull requests.

Checks performed:
  1. Every workflow file is valid YAML and declares at least one trigger.
  2. Every architecture has both a plain and a release workflow.
  3. Each workflow pulls the platform matching its architecture and writes the
     matching artifact suffix.
  4. Every inline ``run:`` script is syntactically valid bash.

Usage:  python3 scripts/check_workflows.py [--workflows-dir .github/workflows]
Exit code is non-zero when a check fails.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import yaml
except ImportError:  # pragma: no cover - dependency is declared in CI
    print("error: PyYAML is required (pip install pyyaml)", file=sys.stderr)
    sys.exit(2)

# architecture -> (docker platform, artifact suffix)
ARCHITECTURES = {
    "amd64": ("linux/amd64", "amd64"),
    "arm64": ("linux/arm64", "arm64"),
    "arm32": ("linux/arm/v7", "arm32"),
}

# GitHub expressions such as ${{ github.event.inputs.docker_images }} are not
# valid bash, so they are replaced by a placeholder before syntax checking.
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")


def workflow_name(path):
    """Extract the architecture prefix from a workflow file name."""
    base = os.path.basename(path)
    stem = base.rsplit(".", 1)[0]
    for arch in ARCHITECTURES:
        if stem == arch or stem.startswith(arch + "-"):
            return arch
    return None


def run_blocks(steps):
    for step in steps or []:
        if isinstance(step, dict) and isinstance(step.get("run"), str):
            yield step["run"]


def find_bash():
    """Locate a working bash.

    ``shutil.which("bash")`` is unreliable on Windows, where it frequently
    resolves to the WSL launcher stub that fails with "execvpe(/bin/bash)
    failed". Git for Windows ships a real bash, so it is preferred there.
    """
    override = os.environ.get("CHECK_WORKFLOWS_BASH")
    candidates = [override] if override else []
    if sys.platform == "win32":
        candidates += [
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
        ]
    else:
        candidates += ["/bin/bash", "/usr/bin/bash"]
    found = shutil.which("bash")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if not candidate or not os.path.exists(candidate):
            continue
        try:
            probe = subprocess.run(
                [candidate, "-c", "true"], capture_output=True, timeout=30
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0:
            return candidate
    return None


def check_bash(script, path, errors, bash):
    """Syntax check a shell snippet with ``bash -n``."""
    if bash is None:
        print("warning: no usable bash found, skipping shell syntax check", file=sys.stderr)
        return
    sanitised = EXPRESSION.sub("EXPRESSION", script)
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as handle:
        handle.write(sanitised)
        tmp = handle.name
    try:
        result = subprocess.run(
            [bash, "-n", tmp], capture_output=True, text=True
        )
        if result.returncode != 0:
            errors.append(
                "%s: invalid bash syntax:\n%s" % (path, result.stderr.strip())
            )
    finally:
        os.unlink(tmp)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--workflows-dir", default=".github/workflows",
        help="directory containing the workflow files",
    )
    args = parser.parse_args()

    if not os.path.isdir(args.workflows_dir):
        print("error: %s is not a directory" % args.workflows_dir, file=sys.stderr)
        return 2

    files = sorted(
        os.path.join(args.workflows_dir, name)
        for name in os.listdir(args.workflows_dir)
        if name.endswith((".yml", ".yaml"))
    )
    if not files:
        print("error: no workflow files found in %s" % args.workflows_dir, file=sys.stderr)
        return 2

    errors = []
    seen = {}
    bash = find_bash()

    for path in files:
        with open(path, encoding="utf-8") as handle:
            try:
                doc = yaml.safe_load(handle)
            except yaml.YAMLError as exc:
                errors.append("%s: invalid YAML: %s" % (path, exc))
                continue

        if not isinstance(doc, dict):
            errors.append("%s: workflow is not a mapping" % path)
            continue

        # PyYAML parses the bare key ``on`` as the boolean True (YAML 1.1).
        triggers = doc.get("on", doc.get(True))
        if not triggers:
            errors.append("%s: workflow declares no trigger" % path)

        jobs = doc.get("jobs") or {}
        if not jobs:
            errors.append("%s: workflow declares no jobs" % path)

        steps = []
        for job in jobs.values():
            if isinstance(job, dict):
                steps.extend(job.get("steps") or [])

        for script in run_blocks(steps):
            check_bash(script, path, errors, bash)

        arch = workflow_name(path)
        if arch is None:
            continue
        seen.setdefault(arch, []).append(path)

        platform, suffix = ARCHITECTURES[arch]
        body = "\n".join(run_blocks(steps))
        if ('--platform "%s"' % platform) not in body:
            errors.append(
                "%s: expected to pull platform %s" % (path, platform)
            )
        if ("${image_name}-%s.tar" % suffix) not in body:
            errors.append(
                "%s: expected to write artifacts with suffix %s" % (path, suffix)
            )

    for arch in ARCHITECTURES:
        found = seen.get(arch, [])
        if len(found) != 2:
            errors.append(
                "expected 2 workflows for %s (plain + release), found %d: %s"
                % (arch, len(found), ", ".join(os.path.basename(f) for f in found))
            )

    if errors:
        print("workflow validation failed:")
        for error in errors:
            print("  - %s" % error)
        return 1

    print("workflow validation passed: %d workflows checked" % len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
