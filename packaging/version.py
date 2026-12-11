"""Read release identifiers without importing Qt or the installed package."""
import ast
from pathlib import Path
import re
import sys


def identifiers(root):
    tree = ast.parse((root / "src/satip_desktop/__init__.py").read_text())
    version = next(ast.literal_eval(node.value) for node in tree.body
                   if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "__version__"
                           for target in node.targets))
    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+(?:rc[0-9]+|[.]dev[0-9]+)?", version):
        raise ValueError("Unsupported release version: " + version)
    label = version.replace("rc", "-rc").replace(".dev", "-dev")
    return version, f"SAT-IP-Desktop-{label}-x86_64.AppImage", "v" + version


if __name__ == "__main__":
    names = ("--version", "--appimage", "--tag")
    if len(sys.argv) != 2 or sys.argv[1] not in names:
        raise SystemExit("Usage: python3 packaging/version.py --version|--appimage|--tag")
    print(identifiers(Path(__file__).resolve().parents[1])[names.index(sys.argv[1])])
