"""The build the board is running: which modules it has, where their register windows are, what the GUI
shows for the tiles. The data comes from the build's package (manifest.json + regmap/*.json,
written by RedPitaya-FPGA/prj/rptile2/tools/package_build.py from builds/<name>/manifest.toml and uploaded by
the installer together with the bitstream).

Where it is read from: $RPTILE2_BUILD_DIR, else board-service/build/ next to this file. On the board that
folder is replaced by the installer whenever a build is uploaded; in a development checkout it holds the
development build (`package_build.py --build <name> --dev board-service/build`), which is also what the mock
backend and the tests use.
"""
import importlib
import json
import os

SERVICE_DIR = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.environ.get("RPTILE2_BUILD_DIR") or os.path.join(SERVICE_DIR, "build")


class BuildError(RuntimeError):
    pass


def regmap_dir(build_dir=BUILD_DIR):
    return os.path.join(build_dir, "regmap")


def load(build_dir=BUILD_DIR):
    """The build's manifest as a dict, checked for the things the service relies on."""
    path = os.path.join(build_dir, "manifest.json")
    try:
        with open(path, encoding="utf-8") as f:
            manifest = json.load(f)
    except OSError as e:
        raise BuildError(f"no build on this board ({path}: {e}) - upload a build with the installer, "
                         f"or for development run package_build.py --dev") from None
    except json.JSONDecodeError as e:
        raise BuildError(f"{path} is not valid JSON: {e}") from None
    if manifest.get("schema") != 1:
        raise BuildError(f"{path}: unsupported manifest schema {manifest.get('schema')!r}")
    for module in manifest.get("modules", []):
        reg_path = os.path.join(regmap_dir(build_dir), f"{module['name']}.json")
        if not os.path.isfile(reg_path):
            raise BuildError(f"build '{manifest['build']['id']}': module '{module['name']}' has no regmap ({reg_path})")
    return manifest


def module_names(manifest):
    return [m["name"] for m in manifest.get("modules", [])]


# modules whose api exists in modules/ but that packages built before it do not list in their manifest
IMPLIED_API = {"pid": "pid"}


def api_modules(manifest):
    """The board-service modules (modules/<api>.py) of this build, in manifest order."""
    out = []
    for m in manifest.get("modules", []):
        api = m.get("api") or IMPLIED_API.get(m["name"])
        if api:
            out.append(importlib.import_module(f"modules.{api}"))
    return out


def summary(manifest):
    b, p = manifest["build"], manifest.get("package", {})
    return {
        "id": b["id"], "title": b["title"], "version": b["version"], "description": b.get("description", ""),
        "timestamp": p.get("timestamp"), "fpga_git": p.get("fpga_git"), "fpga_dirty": p.get("fpga_dirty"),
    }
