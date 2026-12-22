import logging
import subprocess
from multiprocessing.pool import ThreadPool
from unittest.mock import Mock

from botocore.exceptions import NoCredentialsError
from click.testing import CliRunner
from lib.ce_install import build, filter_aggregate, filter_match, install, should_install_helper


def fake(context, target_name):
    return Mock(context=context.split("/"), target_name=target_name)


def test_should_install_passes_through_result():
    installable = Mock()
    installable.should_install.return_value = False
    assert should_install_helper(False, installable) == (installable, False)


def test_should_install_force_skips_check():
    installable = Mock()
    assert should_install_helper(True, installable) == (installable, True)
    installable.should_install.assert_not_called()


def test_should_install_failed_check_assumes_needs_install():
    # A failing up-to-date check must not abort the batch; it should report True so the failure
    # surfaces per-item in the install loop rather than killing pool.map.
    installable = Mock()
    installable.should_install.side_effect = RuntimeError("git ls-remote blew up")
    assert should_install_helper(False, installable) == (installable, True)


def test_should_install_failed_git_command_assumes_needs_install():
    # A git repo that has gone away makes ls-remote exit non-zero, which raises CalledProcessError.
    installable = Mock()
    installable.should_install.side_effect = subprocess.CalledProcessError(
        128, ["git", "ls-remote", "--symref", "origin", "HEAD"]
    )
    assert should_install_helper(False, installable) == (installable, True)


def test_should_filter_exact_matches():
    assert filter_match("/compilers/c++ target", fake("compilers/c++", "target"))


def test_should_not_filter_mismatches():
    assert not filter_match("/compilers/c++ target", fake("libraries/ghidra", "classic"))


def test_should_filter_partial_path_matches():
    assert filter_match("/compilers", fake("compilers/c++", "target"))
    assert filter_match("compilers", fake("compilers/c++", "target"))
    assert filter_match("c++", fake("compilers/c++", "target"))
    assert filter_match("target", fake("compilers/c++", "target"))
    assert filter_match("compilers/c++", fake("compilers/c++", "target"))
    assert filter_match("compilers/c++ target", fake("compilers/c++", "target"))
    assert filter_match("c++ target", fake("compilers/c++", "target"))


def test_should_not_accept_partial_substrings_of_path_parts():
    assert not filter_match("targe", fake("compilers/c++", "target"))
    assert not filter_match("compilers/c", fake("compilers/c++", "target"))
    assert not filter_match("/compilers/c", fake("compilers/c++", "target"))


def test_should_match_target_and_context_when_given_both():
    assert filter_match("foo bar", fake("foo", "bar"))
    assert not filter_match("foo foo", fake("foo", "bar"))
    assert not filter_match("bar bar", fake("foo", "bar"))


def test_should_match_target_or_context_when_given_one():
    assert filter_match("badger", fake("badger", "monkey"))
    assert filter_match("monkey", fake("badger", "monkey"))
    assert not filter_match("badger/monkey", fake("badger", "monkey"))


def test_should_match_whole_name():
    assert filter_match("a/b/c", fake("a/b/c", "target"))


def test_should_match_end_of_context():
    assert filter_match("b/c", fake("a/b/c", "target"))


def test_should_honour_root_matches():
    assert filter_match("/a/b/c", fake("a/b/c", "target"))
    assert not filter_match("/b/c", fake("a/b/c", "target"))


def test_should_match_all_filters():
    assert not filter_aggregate(["a", "b"], fake("a", "target"), filter_match_all=True)
    assert not filter_aggregate(["a", "b"], fake("b", "target"), filter_match_all=True)
    assert filter_aggregate(["a", "target"], fake("a", "target"), filter_match_all=True)


def test_should_match_any_filter():
    assert filter_aggregate(["a", "b"], fake("a", "target"), filter_match_all=False)
    assert filter_aggregate(["a", "b"], fake("b", "target"), filter_match_all=False)
    assert not filter_aggregate(["a", "b"], fake("c", "target"), filter_match_all=False)


def test_all_should_match_all_filters():
    test = [
        fake("a/x", "target"),
        fake("a/y", "target"),
        fake("a/z", "target"),
        fake("a/z", "other"),
        fake("b/x", "target"),
        fake("b/y", "target"),
        fake("b/z", "target"),
        fake("b/z", "other"),
        fake("c/x", "target"),
        fake("c/y", "target"),
        fake("c/z", "target"),
        fake("c/z", "other"),
    ]

    filter1 = ["a", "b"]
    test1 = list(filter(lambda installable: filter_aggregate(filter1, installable, filter_match_all=True), test))
    test1_answer = []
    assert test1 == test1_answer

    filter2 = ["a", "target"]
    test2 = list(filter(lambda installable: filter_aggregate(filter2, installable, filter_match_all=True), test))
    test2_answer = [test[0], test[1], test[2]]
    assert test2 == test2_answer

    filter3 = ["target", "other"]
    test3 = list(filter(lambda installable: filter_aggregate(filter3, installable, filter_match_all=True), test))
    test3_answer = []
    assert test3 == test3_answer

    filter4 = ["c", "z", "other"]
    test4 = list(filter(lambda installable: filter_aggregate(filter4, installable, filter_match_all=True), test))
    test4_answer = [test[11]]
    assert test4 == test4_answer


def test_all_should_match_any_filter():
    test = [
        fake("a/x", "target"),
        fake("a/y", "target"),
        fake("a/z", "target"),
        fake("a/z", "other"),
        fake("b/x", "target"),
        fake("b/y", "target"),
        fake("b/z", "target"),
        fake("b/z", "other"),
        fake("c/x", "target"),
        fake("c/y", "target"),
        fake("c/z", "target"),
        fake("c/z", "other"),
    ]

    filter1 = ["a", "b"]
    test1 = list(filter(lambda installable: filter_aggregate(filter1, installable, filter_match_all=False), test))
    test1_answer = [test[0], test[1], test[2], test[3], test[4], test[5], test[6], test[7]]
    assert test1 == test1_answer

    filter2 = ["a", "b", "c/z"]
    test2 = list(filter(lambda installable: filter_aggregate(filter2, installable, filter_match_all=False), test))
    test2_answer = [test[0], test[1], test[2], test[3], test[4], test[5], test[6], test[7], test[10], test[11]]
    assert test2 == test2_answer

    filter3 = ["a/x target", "b/z other", "c/z other"]
    test3 = list(filter(lambda installable: filter_aggregate(filter3, installable, filter_match_all=False), test))
    test3_answer = [test[0], test[7], test[11]]
    assert test3 == test3_answer

    filter4 = ["y", "z"]
    test4 = list(filter(lambda installable: filter_aggregate(filter4, installable, filter_match_all=False), test))
    test4_answer = [test[1], test[2], test[3], test[5], test[6], test[7], test[9], test[10], test[11]]
    assert test4 == test4_answer


def test_wildcard_target_matching():
    """Test wildcard patterns in target names."""
    # Test single * wildcard
    assert filter_match("assertions-*", fake("compilers/c++/clang", "assertions-3.5.0"))
    assert filter_match("assertions-*", fake("compilers/c++/clang", "assertions-10.0.0"))
    assert not filter_match("assertions-*", fake("compilers/c++/clang", "10.0.0"))

    # Test version wildcards
    assert filter_match("14.*", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("14.*", fake("compilers/c++/gcc", "14.2.1"))
    assert not filter_match("14.*", fake("compilers/c++/gcc", "13.1.0"))

    # Test context + wildcard target
    assert filter_match("gcc 14.*", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("clang assertions-*", fake("compilers/c++/clang", "assertions-3.5.0"))
    assert not filter_match("gcc 14.*", fake("compilers/c++/clang", "14.1.0"))


def test_wildcard_context_matching():
    """Test wildcard patterns in context paths."""
    # Test wildcards in context
    assert filter_match("*/gcc", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("*/gcc", fake("cross/gcc", "14.1.0"))
    assert not filter_match("*/gcc", fake("compilers/c++/clang", "14.1.0"))

    # Test multiple wildcards
    assert filter_match("*/c++/*", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("*/c++/*", fake("libraries/c++/boost", "1.70.0"))
    assert not filter_match("*/c++/*", fake("compilers/c/gcc", "14.1.0"))


def test_negative_filter_matching():
    """Test negative filter patterns."""
    # Test negative context matching
    assert filter_match("!cross", fake("compilers/c++/gcc", "14.1.0"))
    assert not filter_match("!cross", fake("compilers/c++/cross/gcc", "14.1.0"))

    # Test negative target matching
    assert filter_match("!assertions-3.5.0", fake("compilers/c++/clang", "10.0.0"))
    assert not filter_match("!assertions-3.5.0", fake("compilers/c++/clang", "assertions-3.5.0"))

    # Test negative with wildcards
    assert filter_match("!assertions-*", fake("compilers/c++/clang", "10.0.0"))
    assert not filter_match("!assertions-*", fake("compilers/c++/clang", "assertions-3.5.0"))

    # Test context + negative target
    assert filter_match("gcc !assertions-*", fake("compilers/c++/gcc", "14.1.0"))
    assert not filter_match("gcc !assertions-*", fake("compilers/c++/gcc", "assertions-14.1.0"))


def test_version_range_matching():
    """Test semantic version range patterns."""
    # Test >= version matching
    assert filter_match(">=14.0.0", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match(">=14.0.0", fake("compilers/c++/gcc", "15.0.0"))
    assert not filter_match(">=14.0.0", fake("compilers/c++/gcc", "13.1.0"))

    # Test < version matching
    assert filter_match("<15.0.0", fake("compilers/c++/gcc", "14.1.0"))
    assert not filter_match("<15.0.0", fake("compilers/c++/gcc", "15.0.0"))

    # Test tilde range matching (~=1.70.0 matches 1.70.x)
    assert filter_match("~=1.70.0", fake("libraries/c++/boost", "1.70.0"))
    assert filter_match("~=1.70.0", fake("libraries/c++/boost", "1.70.5"))
    assert not filter_match("~=1.70.0", fake("libraries/c++/boost", "1.71.0"))

    # Test context + version range
    assert filter_match("gcc >=14.0", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("boost ~=1.70.0", fake("libraries/c++/boost", "1.70.0"))

    # Test real-world version patterns with prefixes
    assert filter_match(">=3.0", fake("compilers/c++/clang", "assertions-3.5.0"))
    assert not filter_match(">=10.0", fake("compilers/c++/gcc", "9.5.0"))

    # Test versions that can't be parsed (should not match version ranges)
    assert not filter_match(">=1.0", fake("compilers/c++/gcc", "trunk"))
    assert not filter_match(">=1.0", fake("compilers/c++/gcc", "snapshot"))
    assert not filter_match(
        ">=10.0", fake("cross/gcc", "gcc-aarch64-none-elf-10.1.morello")
    )  # Complex strings don't parse


def test_version_edge_cases():
    """Test edge cases for version parsing and specifier handling."""
    # Test invalid version specifiers - should not crash, just not match
    assert not filter_match(">=invalid-spec", fake("compilers/c++/gcc", "14.1.0"))
    assert not filter_match("~=not.a.version", fake("libraries/c++/boost", "1.70.0"))

    # Test compound version specifiers
    assert filter_match(">=14.0,<15.0", fake("compilers/c++/gcc", "14.5.0"))
    assert not filter_match(">=14.0,<15.0", fake("compilers/c++/gcc", "15.1.0"))
    assert not filter_match(">=14.0,<15.0", fake("compilers/c++/gcc", "13.9.0"))

    # Test specific == and != operators
    assert filter_match("==14.1.0", fake("compilers/c++/gcc", "14.1.0"))
    assert not filter_match("==14.1.0", fake("compilers/c++/gcc", "14.2.0"))

    assert filter_match("!=14.1.0", fake("compilers/c++/gcc", "14.2.0"))
    assert not filter_match("!=14.1.0", fake("compilers/c++/gcc", "14.1.0"))

    # Test complex version constraints
    assert filter_match(">=1.70.0,<1.80.0", fake("libraries/c++/boost", "1.75.0"))
    assert not filter_match(">=1.70.0,<1.80.0", fake("libraries/c++/boost", "1.85.0"))


def test_complex_filter_combinations():
    """Test combinations of multiple filter features."""
    # Wildcards with negative
    assert filter_match("gcc !14.*", fake("compilers/c++/gcc", "13.1.0"))
    assert not filter_match("gcc !14.*", fake("compilers/c++/gcc", "14.1.0"))

    # Multiple negatives
    test_items = [
        fake("compilers/c++/gcc", "14.1.0"),
        fake("compilers/c++/clang", "14.1.0"),
        fake("compilers/c++/icc", "14.1.0"),
        fake("cross/gcc", "14.1.0"),
    ]

    # Should match only ICC (not gcc, not clang, not cross)
    filtered = list(
        filter(lambda x: filter_aggregate(["!gcc", "!clang", "!cross"], x, filter_match_all=True), test_items)
    )
    assert len(filtered) == 1
    assert filtered[0].context == ["compilers", "c++", "icc"]


def test_backwards_compatibility():
    """Ensure existing filter behavior is preserved."""
    # All existing exact matching should still work
    assert filter_match("gcc", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("14.1.0", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("gcc 14.1.0", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("/compilers", fake("compilers/c++/gcc", "14.1.0"))
    assert filter_match("c++/gcc", fake("compilers/c++/gcc", "14.1.0"))

    # Ensure non-pattern strings don't get treated as patterns
    assert not filter_match("14.1.0", fake("compilers/c++/gcc", "14.1.1"))
    assert not filter_match("gcc", fake("compilers/c++/clang", "14.1.0"))


def test_install_fails_when_filters_match_nothing(caplog):
    context = Mock()
    context.get_installables.return_value = []
    with caplog.at_level(logging.ERROR):
        result = CliRunner().invoke(install, ["clang 14.0.6", "clang 15.0.7"], obj=context)
    assert result.exit_code == 1
    assert "filters are ANDed" in caplog.text
    context.pool.assert_not_called()


def test_install_succeeds_when_matches_are_already_installed():
    installable = Mock()
    installable.name = "compilers/c++/clang 14.0.6"
    installable.should_install.return_value = False
    context = Mock()
    context.installation_context.dry_run = False
    context.get_installables.return_value = [installable]
    context.pool.side_effect = lambda: ThreadPool(1)
    result = CliRunner().invoke(install, ["clang 14.0.6"], obj=context)
    assert result.exit_code == 0
    assert "0 packages installed OK, 1 skipped, and 0 failed installation" in result.output


def test_install_says_how_to_sign_in_and_tries_the_rest(caplog):
    needs_aws = Mock()
    needs_aws.name = "compilers/c++/edg 6.7"
    needs_aws.install.side_effect = NoCredentialsError()
    other = Mock()
    other.name = "compilers/c++/clang 14.0.6"
    context = Mock()
    context.installation_context.dry_run = False
    context.get_installables.return_value = [needs_aws, other]
    context.pool.side_effect = lambda: ThreadPool(1)
    with caplog.at_level(logging.ERROR):
        result = CliRunner().invoke(install, [], obj=context)
    assert result.exit_code == 1
    assert "aws sso login" in caplog.text
    assert "1 packages installed OK, 0 skipped, and 1 failed installation" in result.output


def test_build_totals_and_exit_code_cover_every_version():
    first = Mock()
    first.name = "libraries/c++/lib 1.0"
    first.build.return_value = [3, 1, 2]
    last = Mock()
    last.name = "libraries/c++/lib 2.0"
    last.build.return_value = [4, 0, 0]
    context = Mock()
    context.enabled = []
    context.get_installables.return_value = [first, last]
    result = CliRunner().invoke(build, ["lib"], obj=context)
    assert result.exit_code == 1
    assert "libraries/c++/lib 1.0: 3 built OK, 1 skipped, 2 failed" in result.output
    assert "7 packages built OK, 1 skipped, and 2 failed build" in result.output
