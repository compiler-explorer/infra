import importlib.util
import zipfile
from pathlib import Path
from unittest.mock import patch

_SCRIPT = Path(__file__).parents[2] / "scripts" / "build_lambda_deterministic.py"
_spec = importlib.util.spec_from_file_location("build_lambda_deterministic", _SCRIPT)
assert _spec and _spec.loader
build_lambda = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_lambda)


def _build(root: Path, mode: int) -> bytes:
    source = root / "lambda"
    packages = root / "packages"
    for path in (source / "stats.py", source / "stats_test.py", packages / "idna" / "core.py"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
        path.chmod(mode)
    with patch.object(build_lambda, "get_uv_venv_site_packages", return_value=packages):
        build_lambda.build_lambda_package(source, root / "package.zip")
    return (root / "package.zip").read_bytes()


def test_package_does_not_depend_on_the_machine(tmp_path):
    messy = tmp_path / "messy"
    stray = messy / "lambda" / ".venv" / "lib" / "stray.py"
    stray.parent.mkdir(parents=True)
    stray.write_text("x = 1\n")
    (messy / "packages").mkdir()
    (messy / "packages" / "_virtualenv.py").write_text("x = 1\n")

    package = _build(tmp_path / "clean", 0o644)

    assert _build(messy, 0o775) == package
    with zipfile.ZipFile(messy / "package.zip") as zipped:
        assert zipped.namelist() == ["idna/core.py", "stats.py"]
