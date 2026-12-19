"""Read release identifiers without importing Qt or the installed package."""
import ast
from pathlib import Path
import re
import sys

SUPPORTED_ARCHES = ("x86_64", "aarch64")


def identifiers(root, arch="x86_64"):
    if arch not in SUPPORTED_ARCHES:
        raise ValueError("Unsupported target architecture: " + str(arch))
    tree = ast.parse((root / "src/satip_desktop/__init__.py").read_text())
    version = next(ast.literal_eval(node.value) for node in tree.body
                   if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "__version__"
                           for target in node.targets))
    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+(?:rc[0-9]+|[.]dev[0-9]+)?", version):
        raise ValueError("Unsupported release version: " + version)
    label = version.replace("rc", "-rc").replace(".dev", "-dev")
    return version, f"SAT-IP-Desktop-{label}-{arch}.AppImage", "v" + version


if __name__ == "__main__":
    args = sys.argv[1:]
    arch = "x86_64"
    if "--arch" in args:
        idx = args.index("--arch")
        if idx + 1 >= len(args):
            raise SystemExit("Usage: python3 packaging/version.py --version|--appimage|--zsync|--tag [--arch x86_64|aarch64]")
        arch = args[idx + 1]
        args = args[:idx] + args[idx + 2:]
    names = ("--version", "--appimage", "--tag", "--zsync")
    if len(args) != 1 or args[0] not in names:
        raise SystemExit("Usage: python3 packaging/version.py --version|--appimage|--zsync|--tag [--arch x86_64|aarch64]")
    version, image, tag = identifiers(Path(__file__).resolve().parents[1], arch=arch)
    print({"--version": version, "--appimage": image, "--tag": tag, "--zsync": image + ".zsync"}[args[0]])
