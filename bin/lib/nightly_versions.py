from __future__ import annotations

from collections import defaultdict
from typing import Any

from lib.amazon import dynamodb_client
from lib.amazon_properties import PropertiesNotFound, get_properties_compilers_and_libraries
from lib.library_platform import LibraryPlatform


def compilers_and_libraries_or_empty(language, logger, platform: LibraryPlatform, filter_binary_support: bool):
    # Infra changes usually merge before the CE side, so a language can be listed here before its properties exist.
    try:
        return get_properties_compilers_and_libraries(language, logger, platform, filter_binary_support)
    except PropertiesNotFound as e:
        logger.warning("Skipping %s for nightly version tracking: %s", language, e)
        return [defaultdict(lambda: {}), defaultdict(lambda: {})]


class NightlyVersions:
    version_table_name: str = "nightly-version"
    exe_table_name: str = "nightly-exe"
    props_loaded: bool = False

    ada: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    algol68: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    analysis: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    android_java: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    android_kotlin: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    assembly: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    c: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    c3: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    carbon: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    circle: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    circt: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    clean: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    clojure: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cmakescript: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    co2: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cobol: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cpp2_cppfront: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cpp_for_opencl: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cpp: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cppx: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cppx_blue: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cppx_gold: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    crystal: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    csharp: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cuda: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    cutedsl: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    d: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    dart: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    erlang: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    fortran: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    fsharp: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    gimple: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    glsl: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    go: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    haskell: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    hlsl: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    hook: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    hylo: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    il: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    ispc: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    java: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    javascript: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    julia: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    kotlin: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    lapila: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    lean: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    llvm: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    llvm_mir: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    lua: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    mach: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    mielia: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    mlir: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    modula2: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    mojo: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    nim: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    nix: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    numba: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    objc: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    objcpp: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    ocaml: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    odin: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    openclc: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    pascal: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    perl: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    pony: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    ptx: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    python: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    racket: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    raku: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    revare: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    roc: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    ruby: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    rust: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    sail: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    scala: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    sfpi: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    slang: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    snowball: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    solidity: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    spice: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    spirv: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    sway: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    swift: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    tablegen: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    triton: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    typescript: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    v: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    vala: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    vb: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    vyper: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    wasm: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    ylc: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    yul: dict[str, dict[str, Any]] = defaultdict(lambda: {})
    zig: dict[str, dict[str, Any]] = defaultdict(lambda: {})

    def __init__(self, logger):
        self.logger = logger

    def load_ce_properties(self):
        platform = LibraryPlatform.Linux
        if not self.props_loaded:
            [self.ada, _] = compilers_and_libraries_or_empty("ada", self.logger, platform, False)
            [self.algol68, _] = compilers_and_libraries_or_empty("algol68", self.logger, platform, False)
            [self.analysis, _] = compilers_and_libraries_or_empty("analysis", self.logger, platform, False)
            [self.android_java, _] = compilers_and_libraries_or_empty("android-java", self.logger, platform, False)
            [self.android_kotlin, _] = compilers_and_libraries_or_empty("android-kotlin", self.logger, platform, False)
            [self.assembly, _] = compilers_and_libraries_or_empty("assembly", self.logger, platform, False)
            [self.c, _] = compilers_and_libraries_or_empty("c", self.logger, platform, False)
            [self.c3, _] = compilers_and_libraries_or_empty("c3", self.logger, platform, False)
            [self.carbon, _] = compilers_and_libraries_or_empty("carbon", self.logger, platform, False)
            [self.circle, _] = compilers_and_libraries_or_empty("circle", self.logger, platform, False)
            [self.circt, _] = compilers_and_libraries_or_empty("circt", self.logger, platform, False)
            [self.clean, _] = compilers_and_libraries_or_empty("clean", self.logger, platform, False)
            [self.clojure, _] = compilers_and_libraries_or_empty("clojure", self.logger, platform, False)
            [self.cmakescript, _] = compilers_and_libraries_or_empty("cmakescript", self.logger, platform, False)
            [self.co2, _] = compilers_and_libraries_or_empty("co2", self.logger, platform, False)
            [self.cobol, _] = compilers_and_libraries_or_empty("cobol", self.logger, platform, False)
            [self.cpp2_cppfront, _] = compilers_and_libraries_or_empty("cpp2_cppfront", self.logger, platform, False)
            [self.cpp_for_opencl, _] = compilers_and_libraries_or_empty("cpp_for_opencl", self.logger, platform, False)
            [self.cpp, _] = compilers_and_libraries_or_empty("c++", self.logger, platform, False)
            [self.cppx, _] = compilers_and_libraries_or_empty("cppx", self.logger, platform, False)
            [self.cppx_blue, _] = compilers_and_libraries_or_empty("cppx_blue", self.logger, platform, False)
            [self.cppx_gold, _] = compilers_and_libraries_or_empty("cppx_gold", self.logger, platform, False)
            [self.crystal, _] = compilers_and_libraries_or_empty("crystal", self.logger, platform, False)
            [self.csharp, _] = compilers_and_libraries_or_empty("csharp", self.logger, platform, False)
            [self.cuda, _] = compilers_and_libraries_or_empty("cuda", self.logger, platform, False)
            [self.cutedsl, _] = compilers_and_libraries_or_empty("cutedsl", self.logger, platform, False)
            [self.d, _] = compilers_and_libraries_or_empty("d", self.logger, platform, False)
            [self.dart, _] = compilers_and_libraries_or_empty("dart", self.logger, platform, False)
            [self.erlang, _] = compilers_and_libraries_or_empty("erlang", self.logger, platform, False)
            [self.fortran, _] = compilers_and_libraries_or_empty("fortran", self.logger, platform, False)
            [self.fsharp, _] = compilers_and_libraries_or_empty("fsharp", self.logger, platform, False)
            [self.gimple, _] = compilers_and_libraries_or_empty("gimple", self.logger, platform, False)
            [self.glsl, _] = compilers_and_libraries_or_empty("glsl", self.logger, platform, False)
            [self.go, _] = compilers_and_libraries_or_empty("go", self.logger, platform, False)
            [self.haskell, _] = compilers_and_libraries_or_empty("haskell", self.logger, platform, False)
            [self.hlsl, _] = compilers_and_libraries_or_empty("hlsl", self.logger, platform, False)
            [self.hook, _] = compilers_and_libraries_or_empty("hook", self.logger, platform, False)
            [self.hylo, _] = compilers_and_libraries_or_empty("hylo", self.logger, platform, False)
            [self.il, _] = compilers_and_libraries_or_empty("il", self.logger, platform, False)
            [self.ispc, _] = compilers_and_libraries_or_empty("ispc", self.logger, platform, False)
            [self.java, _] = compilers_and_libraries_or_empty("java", self.logger, platform, False)
            [self.javascript, _] = compilers_and_libraries_or_empty("javascript", self.logger, platform, False)
            [self.julia, _] = compilers_and_libraries_or_empty("julia", self.logger, platform, False)
            [self.kotlin, _] = compilers_and_libraries_or_empty("kotlin", self.logger, platform, False)
            [self.lapila, _] = compilers_and_libraries_or_empty("lapila", self.logger, platform, False)
            [self.lean, _] = compilers_and_libraries_or_empty("lean", self.logger, platform, False)
            [self.llvm, _] = compilers_and_libraries_or_empty("llvm", self.logger, platform, False)
            [self.llvm_mir, _] = compilers_and_libraries_or_empty("llvm_mir", self.logger, platform, False)
            [self.lua, _] = compilers_and_libraries_or_empty("lua", self.logger, platform, False)
            [self.mach, _] = compilers_and_libraries_or_empty("mach", self.logger, platform, False)
            [self.mielia, _] = compilers_and_libraries_or_empty("mielia", self.logger, platform, False)
            [self.mlir, _] = compilers_and_libraries_or_empty("mlir", self.logger, platform, False)
            [self.modula2, _] = compilers_and_libraries_or_empty("modula2", self.logger, platform, False)
            [self.mojo, _] = compilers_and_libraries_or_empty("mojo", self.logger, platform, False)
            [self.nim, _] = compilers_and_libraries_or_empty("nim", self.logger, platform, False)
            [self.nix, _] = compilers_and_libraries_or_empty("nix", self.logger, platform, False)
            [self.numba, _] = compilers_and_libraries_or_empty("numba", self.logger, platform, False)
            [self.objc, _] = compilers_and_libraries_or_empty("objc", self.logger, platform, False)
            [self.objcpp, _] = compilers_and_libraries_or_empty("objc++", self.logger, platform, False)
            [self.ocaml, _] = compilers_and_libraries_or_empty("ocaml", self.logger, platform, False)
            [self.odin, _] = compilers_and_libraries_or_empty("odin", self.logger, platform, False)
            [self.openclc, _] = compilers_and_libraries_or_empty("openclc", self.logger, platform, False)
            [self.pascal, _] = compilers_and_libraries_or_empty("pascal", self.logger, platform, False)
            [self.perl, _] = compilers_and_libraries_or_empty("perl", self.logger, platform, False)
            [self.pony, _] = compilers_and_libraries_or_empty("pony", self.logger, platform, False)
            [self.ptx, _] = compilers_and_libraries_or_empty("ptx", self.logger, platform, False)
            [self.python, _] = compilers_and_libraries_or_empty("python", self.logger, platform, False)
            [self.racket, _] = compilers_and_libraries_or_empty("racket", self.logger, platform, False)
            [self.raku, _] = compilers_and_libraries_or_empty("raku", self.logger, platform, False)
            [self.revare, _] = compilers_and_libraries_or_empty("revare", self.logger, platform, False)
            [self.roc, _] = compilers_and_libraries_or_empty("roc", self.logger, platform, False)
            [self.ruby, _] = compilers_and_libraries_or_empty("ruby", self.logger, platform, False)
            [self.rust, _] = compilers_and_libraries_or_empty("rust", self.logger, platform, False)
            [self.sail, _] = compilers_and_libraries_or_empty("sail", self.logger, platform, False)
            [self.scala, _] = compilers_and_libraries_or_empty("scala", self.logger, platform, False)
            [self.sfpi, _] = compilers_and_libraries_or_empty("sfpi", self.logger, platform, False)
            [self.slang, _] = compilers_and_libraries_or_empty("slang", self.logger, platform, False)
            [self.snowball, _] = compilers_and_libraries_or_empty("snowball", self.logger, platform, False)
            [self.solidity, _] = compilers_and_libraries_or_empty("solidity", self.logger, platform, False)
            [self.spice, _] = compilers_and_libraries_or_empty("spice", self.logger, platform, False)
            [self.spirv, _] = compilers_and_libraries_or_empty("spirv", self.logger, platform, False)
            [self.sway, _] = compilers_and_libraries_or_empty("sway", self.logger, platform, False)
            [self.swift, _] = compilers_and_libraries_or_empty("swift", self.logger, platform, False)
            [self.tablegen, _] = compilers_and_libraries_or_empty("tablegen", self.logger, platform, False)
            [self.triton, _] = compilers_and_libraries_or_empty("triton", self.logger, platform, False)
            [self.typescript, _] = compilers_and_libraries_or_empty("typescript", self.logger, platform, False)
            [self.v, _] = compilers_and_libraries_or_empty("v", self.logger, platform, False)
            [self.vala, _] = compilers_and_libraries_or_empty("vala", self.logger, platform, False)
            [self.vb, _] = compilers_and_libraries_or_empty("vb", self.logger, platform, False)
            [self.vyper, _] = compilers_and_libraries_or_empty("vyper", self.logger, platform, False)
            [self.wasm, _] = compilers_and_libraries_or_empty("wasm", self.logger, platform, False)
            [self.ylc, _] = compilers_and_libraries_or_empty("ylc", self.logger, platform, False)
            [self.yul, _] = compilers_and_libraries_or_empty("yul", self.logger, platform, False)
            [self.zig, _] = compilers_and_libraries_or_empty("zig", self.logger, platform, False)

            self.props_loaded = True

    def as_assembly_compiler(self, exe: str):
        if exe.endswith("/g++"):
            return exe[:-3] + "as"
        if exe.endswith("/clang++"):
            return exe[:-7] + "llvm-mc"
        return exe

    def as_ada_compiler(self, exe: str):
        if exe.endswith("/g++"):
            return exe[:-3] + "gnat"
        return exe

    def as_c_compiler(self, exe: str):
        if exe.endswith("/g++"):
            return exe[:-3] + "gcc"
        if exe.endswith("/clang++"):
            return exe[:-2]
        return exe

    def as_fortran_compiler(self, exe: str):
        if exe.endswith("/g++"):
            return exe[:-3] + "gfortran"
        return exe

    def collect_compiler_ids_for(self, ids: set, exe: str, compilers: dict[str, dict[str, Any]]):
        for compiler_id, compiler in compilers.items():
            if "exe" in compiler and exe == compiler["exe"]:
                ids.add(compiler_id)

    def get_compiler_ids(self, exe: str):
        self.load_ce_properties()

        ids: set = set()

        ada_exe = self.as_ada_compiler(exe)
        c_exe = self.as_c_compiler(exe)
        fortran_exe = self.as_fortran_compiler(exe)
        assembly_exe = self.as_assembly_compiler(exe)

        self.collect_compiler_ids_for(ids, ada_exe, self.ada)
        self.collect_compiler_ids_for(ids, exe, self.algol68)
        self.collect_compiler_ids_for(ids, exe, self.analysis)
        self.collect_compiler_ids_for(ids, exe, self.android_java)
        self.collect_compiler_ids_for(ids, exe, self.android_kotlin)
        self.collect_compiler_ids_for(ids, assembly_exe, self.assembly)
        self.collect_compiler_ids_for(ids, c_exe, self.c)
        self.collect_compiler_ids_for(ids, exe, self.c3)
        self.collect_compiler_ids_for(ids, exe, self.carbon)
        self.collect_compiler_ids_for(ids, exe, self.circle)
        self.collect_compiler_ids_for(ids, exe, self.circt)
        self.collect_compiler_ids_for(ids, exe, self.clean)
        self.collect_compiler_ids_for(ids, exe, self.clojure)
        self.collect_compiler_ids_for(ids, exe, self.cmakescript)
        self.collect_compiler_ids_for(ids, exe, self.co2)
        self.collect_compiler_ids_for(ids, exe, self.cobol)
        self.collect_compiler_ids_for(ids, exe, self.cpp2_cppfront)
        self.collect_compiler_ids_for(ids, c_exe, self.cpp_for_opencl)
        self.collect_compiler_ids_for(ids, exe, self.cpp)
        self.collect_compiler_ids_for(ids, exe, self.cppx)
        self.collect_compiler_ids_for(ids, exe, self.cppx_blue)
        self.collect_compiler_ids_for(ids, exe, self.cppx_gold)
        self.collect_compiler_ids_for(ids, exe, self.crystal)
        self.collect_compiler_ids_for(ids, exe, self.csharp)
        self.collect_compiler_ids_for(ids, exe, self.cuda)
        self.collect_compiler_ids_for(ids, exe, self.cutedsl)
        self.collect_compiler_ids_for(ids, exe, self.d)
        self.collect_compiler_ids_for(ids, exe, self.dart)
        self.collect_compiler_ids_for(ids, exe, self.erlang)
        self.collect_compiler_ids_for(ids, fortran_exe, self.fortran)
        self.collect_compiler_ids_for(ids, exe, self.fsharp)
        self.collect_compiler_ids_for(ids, c_exe, self.gimple)
        self.collect_compiler_ids_for(ids, exe, self.glsl)
        self.collect_compiler_ids_for(ids, exe, self.go)
        self.collect_compiler_ids_for(ids, exe, self.haskell)
        self.collect_compiler_ids_for(ids, c_exe, self.hlsl)
        self.collect_compiler_ids_for(ids, exe, self.hook)
        self.collect_compiler_ids_for(ids, exe, self.hylo)
        self.collect_compiler_ids_for(ids, exe, self.il)
        self.collect_compiler_ids_for(ids, exe, self.ispc)
        self.collect_compiler_ids_for(ids, exe, self.java)
        self.collect_compiler_ids_for(ids, exe, self.javascript)
        self.collect_compiler_ids_for(ids, exe, self.julia)
        self.collect_compiler_ids_for(ids, exe, self.kotlin)
        self.collect_compiler_ids_for(ids, exe, self.lapila)
        self.collect_compiler_ids_for(ids, exe, self.lean)
        self.collect_compiler_ids_for(ids, exe, self.llvm)
        self.collect_compiler_ids_for(ids, exe, self.llvm_mir)
        self.collect_compiler_ids_for(ids, exe, self.lua)
        self.collect_compiler_ids_for(ids, exe, self.mach)
        self.collect_compiler_ids_for(ids, exe, self.mielia)
        self.collect_compiler_ids_for(ids, exe, self.mlir)
        self.collect_compiler_ids_for(ids, exe, self.modula2)
        self.collect_compiler_ids_for(ids, exe, self.mojo)
        self.collect_compiler_ids_for(ids, exe, self.nim)
        self.collect_compiler_ids_for(ids, exe, self.nix)
        self.collect_compiler_ids_for(ids, exe, self.numba)
        self.collect_compiler_ids_for(ids, c_exe, self.objc)
        self.collect_compiler_ids_for(ids, exe, self.objcpp)
        self.collect_compiler_ids_for(ids, exe, self.ocaml)
        self.collect_compiler_ids_for(ids, exe, self.odin)
        self.collect_compiler_ids_for(ids, c_exe, self.openclc)
        self.collect_compiler_ids_for(ids, exe, self.pascal)
        self.collect_compiler_ids_for(ids, exe, self.perl)
        self.collect_compiler_ids_for(ids, exe, self.pony)
        self.collect_compiler_ids_for(ids, exe, self.ptx)
        self.collect_compiler_ids_for(ids, exe, self.python)
        self.collect_compiler_ids_for(ids, exe, self.racket)
        self.collect_compiler_ids_for(ids, exe, self.raku)
        self.collect_compiler_ids_for(ids, exe, self.revare)
        self.collect_compiler_ids_for(ids, exe, self.roc)
        self.collect_compiler_ids_for(ids, exe, self.ruby)
        self.collect_compiler_ids_for(ids, exe, self.rust)
        self.collect_compiler_ids_for(ids, exe, self.sail)
        self.collect_compiler_ids_for(ids, exe, self.scala)
        self.collect_compiler_ids_for(ids, exe, self.sfpi)
        self.collect_compiler_ids_for(ids, exe, self.slang)
        self.collect_compiler_ids_for(ids, exe, self.snowball)
        self.collect_compiler_ids_for(ids, exe, self.solidity)
        self.collect_compiler_ids_for(ids, exe, self.spice)
        self.collect_compiler_ids_for(ids, exe, self.spirv)
        self.collect_compiler_ids_for(ids, exe, self.sway)
        self.collect_compiler_ids_for(ids, exe, self.swift)
        self.collect_compiler_ids_for(ids, exe, self.tablegen)
        self.collect_compiler_ids_for(ids, exe, self.triton)
        self.collect_compiler_ids_for(ids, exe, self.typescript)
        self.collect_compiler_ids_for(ids, exe, self.v)
        self.collect_compiler_ids_for(ids, exe, self.vala)
        self.collect_compiler_ids_for(ids, exe, self.vb)
        self.collect_compiler_ids_for(ids, exe, self.vyper)
        self.collect_compiler_ids_for(ids, exe, self.wasm)
        self.collect_compiler_ids_for(ids, exe, self.ylc)
        self.collect_compiler_ids_for(ids, exe, self.yul)
        self.collect_compiler_ids_for(ids, exe, self.zig)

        return ids

    def update_version(self, exe: str, modified: str, version: str, full_version: str):
        compiler_ids = self.get_compiler_ids(exe)
        if len(compiler_ids) == 0:
            self.logger.warning(f"No compiler ids found for {exe} - not saving compiler version info to AWS")
            return

        dynamodb_client.put_item(
            TableName=self.version_table_name,
            Item={
                "exe": {"S": exe},
                "modified": {"N": modified},
                "version": {"S": version},
                "full_version": {"S": full_version},
            },
        )

        for compiler_id in compiler_ids:
            dynamodb_client.put_item(
                TableName=self.exe_table_name,
                Item={
                    "id": {"S": compiler_id},
                    "exe": {"S": exe},
                },
            )

        return

    def get_version(self, exe: str):
        result = dynamodb_client.get_item(
            TableName=self.version_table_name,
            Key={"exe": {"S": exe}},
            ConsistentRead=True,
        )
        item = result.get("Item")
        if item:
            return {
                "exe": item["exe"]["S"],
                "version": item["version"]["S"],
                "full_version": item["full_version"]["S"],
                "modified": item["modified"]["N"],
            }
        else:
            return None
