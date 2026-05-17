import importlib
import pkgutil

import pytest

import libs
import scripts


def _all_submodules(package) -> list[str]:
    out: list[str] = []
    for info in pkgutil.walk_packages(package.__path__, prefix=package.__name__ + "."):
        if info.ispkg:
            continue
        out.append(info.name)
    return sorted(out)


LIB_MODULES = _all_submodules(libs)
SCRIPT_MODULES = _all_submodules(scripts)


@pytest.mark.parametrize("module_name", LIB_MODULES)
def test_libs_module_imports(module_name: str) -> None:
    importlib.import_module(module_name)


@pytest.mark.parametrize("module_name", SCRIPT_MODULES)
def test_scripts_module_imports(module_name: str) -> None:
    importlib.import_module(module_name)
