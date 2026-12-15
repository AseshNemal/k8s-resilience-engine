"""Build, install, update or uninstall the v2 Docker Desktop extension. Touches only the v2 image.

    python extension_v2/scripts/manage.py install|update|uninstall|status [--dry-run]

Run from the repository root. The v1 extension (k8s-resilience-engine) is never touched.
"""

import argparse
import subprocess
import sys

IMAGE = "k8s-resilience-v2:dev"
DOCKERFILE = "extension_v2/Dockerfile"


def run(command: list[str], dry_run: bool) -> int:
    print("$ " + " ".join(command))
    return 0 if dry_run else subprocess.run(command).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["install", "update", "uninstall", "status"])
    parser.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    args = parser.parse_args()

    build = ["docker", "build", "-f", DOCKERFILE, "-t", IMAGE, "."]
    steps = {
        "install": [build, ["docker", "extension", "install", "--force", IMAGE]],
        "update": [build, ["docker", "extension", "update", "--force", IMAGE]],
        "uninstall": [["docker", "extension", "rm", IMAGE]],
        "status": [["docker", "extension", "ls"]],
    }[args.action]
    for command in steps:
        code = run(command, args.dry_run)
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
