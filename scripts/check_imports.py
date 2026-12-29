import importlib
import pkgutil
import sys
import traceback

PACKAGES = ("backend", "agent")


def main() -> int:
    failed = []
    for package_name in PACKAGES:
        package = importlib.import_module(package_name)
        for info in pkgutil.walk_packages(package.__path__, package_name + "."):
            try:
                importlib.import_module(info.name)
            except Exception:
                failed.append(info.name)
                traceback.print_exc()
    print("FAILED: " + ", ".join(failed) if failed else "All modules imported.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())