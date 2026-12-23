"""Tests for go_library_builder module."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from lib import library_builder
from lib.go_library_builder import (
    BuildStatus,
    GoLibraryBuilder,
    get_build_method,
    get_compiler_type,
)
from lib.library_build_config import LibraryBuildConfig


@pytest.fixture(autouse=True)
def clear_props_cache():
    """Clear the properties cache before each test."""
    library_builder._propsandlibs.clear()
    yield
    library_builder._propsandlibs.clear()


def create_go_test_build_config():
    """Create properly configured LibraryBuildConfig for Go tests."""
    config = MagicMock(spec=LibraryBuildConfig)
    config.build_type = "gomod"
    config.lib_type = "static"
    config.module = "github.com/google/uuid"
    config.description = "Test Go library"
    config.url = "https://github.com/google/uuid"
    config.skip_compilers = []
    config.config_get = lambda key, default="": {
        "module": "github.com/google/uuid",
        "build_type": "gomod",
    }.get(key, default)
    return config


class TestCompilerTypeHelpers:
    """Tests for compiler type detection functions."""

    def test_get_compiler_type_standard_go(self):
        """Standard Go compilers should return 'golang'."""
        assert get_compiler_type("gl1238") == "golang"
        assert get_compiler_type("go1238") == "golang"
        assert get_compiler_type("go-1.21") == "golang"

    def test_get_compiler_type_gccgo(self):
        """gccgo compilers should return 'gccgo'."""
        assert get_compiler_type("gccgo-14") == "gccgo"
        assert get_compiler_type("gccgo141") == "gccgo"

    def test_get_build_method_standard_go(self):
        """Standard Go compilers should return 'gomod'."""
        assert get_build_method("gl1238") == "gomod"
        assert get_build_method("go1238") == "gomod"

    def test_get_build_method_gccgo(self):
        """gccgo compilers should return 'gccgo'."""
        assert get_build_method("gccgo-14") == "gccgo"
        assert get_build_method("gccgo141") == "gccgo"


class TestGoLibraryBuilderInit:
    """Tests for GoLibraryBuilder initialization."""

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_init_basic(self, mock_get_props):
        """Test basic initialization."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        assert builder.libname == "uuid"
        assert builder.target_name == "v1.6.0"
        assert builder.module_path == "github.com/google/uuid"
        assert builder.language == "go"

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_init_import_path_defaults_to_module_path(self, mock_get_props):
        """Test that import_path defaults to module_path when not specified."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        assert builder.import_path == builder.module_path

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_init_import_path_custom(self, mock_get_props):
        """Test that import_path can be set to a subpackage for modules with main root."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = MagicMock(spec=LibraryBuildConfig)
        buildconfig.config_get = lambda key, default="": {
            "module": "google.golang.org/protobuf",
            "import_path": "google.golang.org/protobuf/proto",
            "build_type": "gomod",
        }.get(key, default)

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="protobuf",
            target_name="v1.34.1",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        assert builder.module_path == "google.golang.org/protobuf"
        assert builder.import_path == "google.golang.org/protobuf/proto"

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_init_missing_module_raises(self, mock_get_props):
        """Test that missing module config raises error."""
        mock_get_props.return_value = ({}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = MagicMock(spec=LibraryBuildConfig)
        buildconfig.config_get = lambda key, default="": default  # Returns empty for module

        with pytest.raises(RuntimeError, match="Missing 'module' config"):
            GoLibraryBuilder(
                logger=logger,
                language="go",
                libname="test",
                target_name="v1.0.0",
                install_context=install_context,
                buildconfig=buildconfig,
            )


class TestGoLibraryBuilderHelpers:
    """Tests for helper methods."""

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_get_go_binary(self, mock_get_props):
        """Test getting Go binary path."""
        mock_get_props.return_value = (
            {"gl1238": {"exe": "/opt/compiler-explorer/golang-1.23.8/go/bin/go"}},
            {},
        )
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        binary = builder._get_go_binary("gl1238")
        assert binary == Path("/opt/compiler-explorer/golang-1.23.8/go/bin/go")

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_get_goroot(self, mock_get_props):
        """Test getting GOROOT path."""
        mock_get_props.return_value = (
            {"gl1238": {"exe": "/opt/compiler-explorer/golang-1.23.8/go/bin/go"}},
            {},
        )
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        goroot = builder._get_goroot("gl1238")
        assert goroot == Path("/opt/compiler-explorer/golang-1.23.8/go")

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_makebuildhash(self, mock_get_props):
        """Test build hash generation."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        hash1 = builder.makebuildhash("gl1238", "Linux", "Debug", "x86_64")
        hash2 = builder.makebuildhash("gl1238", "Linux", "Debug", "x86_64")
        hash3 = builder.makebuildhash("gl1239", "Linux", "Debug", "x86_64")

        # Same inputs should give same hash
        assert hash1 == hash2
        # Different compiler should give different hash
        assert hash1 != hash3
        # Hash should start with compiler name
        assert hash1.startswith("gl1238_")


class TestGoLibraryBuilderConanHelpers:
    """Tests for Conan-related helper methods."""

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_set_conan_build_parameters(self, mock_get_props):
        """Test setting Conan build parameters."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        builder.setCurrentConanBuildParameters("Linux", "Debug", "golang", "gl1238", "", "x86_64", "", "")

        assert builder.current_buildparameters_obj["os"] == "Linux"
        assert builder.current_buildparameters_obj["buildtype"] == "Debug"
        assert builder.current_buildparameters_obj["compiler"] == "golang"
        assert builder.current_buildparameters_obj["compiler_version"] == "gl1238"
        assert builder.current_buildparameters_obj["library"] == "go_uuid"
        assert builder.current_buildparameters_obj["library_version"] == "v1.6.0"

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_writeconanfile(self, mock_get_props, tmp_path):
        """Test writing Conan package file."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )

        builder.writeconanfile(tmp_path)

        conanfile = tmp_path / "conanfile.py"
        assert conanfile.exists()
        content = conanfile.read_text()
        assert "class go_uuidConan(ConanFile):" in content
        assert 'name = "go_uuid"' in content
        assert 'version = "v1.6.0"' in content

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_get_conan_hash_via_search(self, mock_get_props, requests_mock):
        """get_conan_hash should match the search response settings rather than shelling out."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        install_context.dry_run = False
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )
        builder.setCurrentConanBuildParameters("Linux", "Debug", "golang", "gl1238", "", "x86_64", "", "")

        requests_mock.get(
            "https://conan.compiler-explorer.com/v1/conans/go_uuid/v1.6.0/go_uuid/v1.6.0/search",
            json={
                "go_hash": {
                    "settings": {
                        "os": "Linux",
                        "build_type": "Debug",
                        "compiler": "golang",
                        "compiler.version": "gl1238",
                        "compiler.libcxx": "",
                        "arch": "x86_64",
                        "stdver": "",
                        "flagcollection": "",
                    }
                }
            },
        )

        assert builder.get_conan_hash(Path("/tmp/build")) == "go_hash"

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_has_failure_record_via_failedbuilds(self, mock_get_props, requests_mock):
        """has_failure_record should hit /failedbuilds/<libid>/<ver> and match in-memory."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        install_context.dry_run = False
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )
        builder.setCurrentConanBuildParameters("Linux", "Debug", "golang", "gl1238", "", "x86_64", "", "")

        # libid is go_uuid (Go always prefixes with go_); endpoint must use that, not bare libname.
        matcher = requests_mock.get(
            "https://conan.compiler-explorer.com/failedbuilds/go_uuid/v1.6.0",
            json=[
                {
                    "compiler": "golang",
                    "compiler_version": "gl1238",
                    "arch": "x86_64",
                    "libcxx": "",
                    "compiler_flags": "gomod",
                    "commithash": "ignored",
                }
            ],
        )

        assert builder.has_failure_record("gomod") is True
        assert builder.has_failure_record("gccgo") is False
        # one fetch shared across calls -- the match logic runs in-memory
        assert matcher.call_count == 1

    @patch("lib.library_builder.get_properties_compilers_and_libraries")
    def test_is_already_uploaded_uses_bulk_annotations(self, mock_get_props, requests_mock):
        """is_already_uploaded should hit /annotations/<libid>/<ver> bulk endpoint and cache it."""
        mock_get_props.return_value = ({"gl1238": {"exe": "/opt/go/bin/go"}}, {})
        logger = MagicMock()
        install_context = MagicMock()
        install_context.dry_run = False
        buildconfig = create_go_test_build_config()

        builder = GoLibraryBuilder(
            logger=logger,
            language="go",
            libname="uuid",
            target_name="v1.6.0",
            install_context=install_context,
            buildconfig=buildconfig,
        )
        builder.setCurrentConanBuildParameters("Linux", "Debug", "golang", "gl1238", "", "x86_64", "", "")

        # /search returns a matching package
        requests_mock.get(
            "https://conan.compiler-explorer.com/v1/conans/go_uuid/v1.6.0/go_uuid/v1.6.0/search",
            json={
                "ghash": {
                    "settings": {
                        "os": "Linux",
                        "build_type": "Debug",
                        "compiler": "golang",
                        "compiler.version": "gl1238",
                        "compiler.libcxx": "",
                        "arch": "x86_64",
                        "stdver": "",
                        "flagcollection": "",
                    }
                }
            },
        )
        # bulk annotations contains commithash matching target_name (Go's commithash semantics)
        matcher = requests_mock.get(
            "https://conan.compiler-explorer.com/annotations/go_uuid/v1.6.0",
            json=[{"buildhash": "ghash", "annotation": {"commithash": "v1.6.0"}, "buildinfo": {}}],
        )
        assert builder.is_already_uploaded(Path("/tmp/buildfolder1")) is True
        assert builder.is_already_uploaded(Path("/tmp/buildfolder2")) is True
        # one fetch shared across iterations
        assert matcher.call_count == 1


class TestGoLibraryBuilderFailedBuild:
    """Tests for how a failed build is recorded."""

    @staticmethod
    def build_with(tmp_path, dry_run: bool, failing_step: str):
        compilers = {name: {"exe": f"/opt/{name}/bin/go"} for name in ("gl1238", "gl1239")}
        with patch("lib.library_builder.get_properties_compilers_and_libraries", return_value=(compilers, {})):
            install_context = MagicMock()
            install_context.dry_run = dry_run
            install_context.new_staging_dir.return_value.__enter__.return_value.path = tmp_path
            builder = GoLibraryBuilder(
                logger=MagicMock(),
                language="go",
                libname="uuid",
                target_name="v1.6.0",
                install_context=install_context,
                buildconfig=create_go_test_build_config(),
            )
        steps = {"_download_module": True, "_build_module": True, failing_step: False}
        with (
            patch.multiple(builder, **{name: MagicMock(return_value=result) for name, result in steps.items()}),
            patch.object(builder, "has_failure_record", return_value=False),
            patch.object(builder, "is_already_uploaded", return_value=False),
            patch.object(builder, "conanproxy_login"),
            patch.object(builder, "_get_stdlib_cache", return_value=tmp_path / "no_cache"),
            patch.object(builder, "post_build_result") as post,
        ):
            return builder.makebuild(""), post

    @pytest.mark.parametrize("failing_step", ["_download_module", "_build_module"])
    def test_dry_run_posts_nothing(self, tmp_path, failing_step):
        counts, post = self.build_with(tmp_path, True, failing_step)
        assert counts == [0, 0, 2]
        post.assert_not_called()

    @pytest.mark.parametrize("failing_step", ["_download_module", "_build_module"])
    def test_real_run_posts_each_failure(self, tmp_path, failing_step):
        counts, post = self.build_with(tmp_path, False, failing_step)
        assert counts == [0, 0, 2]
        assert [call.args[0] for call in post.call_args_list] == [BuildStatus.Failed] * 2


class TestGoLibraryBuilderBuildStatus:
    """Tests for BuildStatus enum."""

    def test_build_status_values(self):
        """Test BuildStatus enum values."""
        assert BuildStatus.Ok.value == 0
        assert BuildStatus.Failed.value == 1
        assert BuildStatus.Skipped.value == 2
        assert BuildStatus.TimedOut.value == 3
