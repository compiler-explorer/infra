import logging
from unittest.mock import patch

from lib.binary_info import BinaryInfo
from lib.library_platform import LibraryPlatform

# RISC-V assemblers name many labels ".L0 ", with a space at the end.
READELF_SYMBOLS = "\n".join([
    "Symbol table '.symtab' contains 7 entries:",
    "   Num:    Value          Size Type    Bind   Vis      Ndx Name",
    "     0: 0000000000000000     0 NOTYPE  LOCAL  DEFAULT  UND ",
    "     1: 0000000000000000     0 FILE    LOCAL  DEFAULT  ABS foo.cpp",
    "     2: 0000000000000014     0 NOTYPE  LOCAL  DEFAULT  706 .L0 ",
    "     3: 0000000000000000     0 NOTYPE  LOCAL  DEFAULT    1 $xrv64i2p1_m2p0",
    "     4: 0000000000000000    98 FUNC    WEAK   DEFAULT  913 _Z3fooB5cxx11v",
    "     5: 0000000000000000     0 NOTYPE  GLOBAL DEFAULT  UND __gxx_personality_v0",
    "     6: 0000000000000000     0 NOTYPE  GLOBAL DEFAULT  UND _Unwind_Resume",
    "",
])


def test_reads_symbols_from_readelf(tmp_path):
    lib = tmp_path / "libfoo.a"
    lib.touch()
    with patch("lib.binary_info.subprocess.check_output", side_effect=[b"", READELF_SYMBOLS.encode()]):
        info = BinaryInfo(logging.getLogger(), str(tmp_path), str(lib), LibraryPlatform.Linux)

    assert info.implemented_symbols == {"foo.cpp", "_Z3fooB5cxx11v"}
    assert info.required_symbols == {"__gxx_personality_v0", "_Unwind_Resume"}
    assert info.cxx_info_from_binary()["has_maybecxx11abi"]
