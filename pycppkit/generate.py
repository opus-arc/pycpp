"""Generate stubs and bindings from the same validated Apple libclang interface."""
import ast
import ctypes
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sys

from clang.cindex import AvailabilityKind, Config, Cursor, CursorKind as K, File, Index, TranslationUnit, conf
from .runtime import BRIDGE_HEADER, inputs, tools_dir, write
from . import native


def fail(loc, reason):
    raise ValueError(f'{loc.file}:{loc.line}:{loc.column}: {reason}. '
                     'Use a global function with named scalar parameters and literal defaults. '
                     'Keep complex types and templates behind it in a private header or .cpp.')


def bridge_exports(children, pkg, tools, header, public):
    # Clang includes active directives even when a prior transitive include and
    # pragma once prevent the header from being entered twice.
    pending = {BRIDGE_HEADER}
    for node in children:
        if node.kind != K.INCLUSION_DIRECTIVE or not node.location.file:
            continue
        source = Path(node.location.file.name)
        if not source.is_relative_to(pkg) or not source.resolve().is_relative_to(pkg):
            continue
        try:
            path = Path(node.get_included_file().name).resolve()
        except (AssertionError, AttributeError):
            # A missing include has a spelling but no Clang file yet.
            for base in (source.parent, pkg):
                missing = (base/node.spelling).resolve()
                if missing.is_relative_to(pkg) and not missing.is_relative_to(tools):
                    pending.add(str(missing.relative_to(pkg)))
            continue
        if not path.is_relative_to(pkg) or path.is_relative_to(tools):
            continue
        pending.add(str(path.relative_to(pkg)))
        if source.resolve() == header:
            if path.suffix in ('.cc', '.cpp', '.cxx'):
                fail(node.location, 'include the header here, C++ sources compile automatically')
            public.add(str(path))
    # A failed parse must still notice a subsequently created header.
    write(tools / 'cache/watch.txt', '\n'.join(sorted(pending)) + '\n')


def parsed_digest(unit, file):
    # A newly selected header can change while Clang parses it. Compare the
    # snapshot Clang actually used with the disk in runtime.sync before publishing.
    contents = conf.lib.clang_getFileContents
    contents.argtypes = [TranslationUnit, File, ctypes.POINTER(ctypes.c_size_t)]
    contents.restype = ctypes.c_void_p
    size = ctypes.c_size_t()
    ptr = contents(unit, file, ctypes.byref(size))
    if not ptr:
        raise ValueError(f'{file.name}:1:1: cannot read the parsed header')
    return hashlib.sha256(ctypes.string_at(ptr, size.value)).hexdigest()


def generate(pkg):
    tools = tools_dir(pkg)
    bridge = tools.name == '_pycpp'
    cfg = json.loads((tools / 'pycpp.json').read_text())
    Config.set_library_file(cfg['libclang'])
    args = ['-DPYCPP_INTERFACE_ONLY=1', '-x', 'c++-header', '-std=c++' + cfg['std'], '-isysroot', cfg['sdk'],
            '-resource-dir', cfg['resource'], '-I' + str(pkg)]
    headers = [pkg / 'api.hpp', *sorted(pkg.glob('api_*.hpp'))]
    if bridge:
        header = pkg / BRIDGE_HEADER
        if header.is_symlink() or (header.exists() and not header.is_file()):
            raise ValueError(f'{header}:1:1: expected a regular bridge header')
        headers = [header] if header.exists() else []
    elif not headers[0].is_file():
        raise ValueError(f'{headers[0]}:1:1: missing public header (keep an empty api.hpp for zero exports)')
    files = {str(h): h.read_text() for h in headers}
    # Parse all public headers as the binding translation unit sees them.
    includes = '\n'.join('#include "' + h.name + '"' for h in headers)
    src = str(tools / 'cache/interface.cpp')
    index = Index.create()
    def parse(path):
        return index.parse(path, args=args, unsaved_files=[(src, includes), *files.items()],
                           options=TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD if bridge else 0)
    unit = parse(str(headers[0]) if len(headers) == 1 else src)
    public = set(files)
    deps = {}
    children = list(unit.cursor.get_children())
    if bridge:
        bridge_exports(children, pkg, tools, header, public)
    errors = [d for d in unit.diagnostics if d.severity >= 3]
    if errors:
        # EOF errors in a nested include sometimes refer to the synthetic include line.
        if any(str(d.location.file) == src for d in errors):
            direct = [str(d) for h in files for d in parse(h).diagnostics if d.severity >= 3]
            if direct:
                raise ValueError('\n'.join(direct))
        raise ValueError('\n'.join(map(str, errors)))
    for inc in unit.get_includes():
        path = Path(inc.include.name)
        if not path.is_relative_to(pkg):
            continue
        f = path.resolve()
        if f.is_relative_to(pkg) and str(f) not in files:
            deps[str(f.relative_to(pkg))] = inc.include
    snapshot = inputs(pkg, deps)
    if bridge:
        snapshot.update((name, parsed_digest(unit, file)) for name, file in deps.items())
    classes, functions, names, refs = [], [], set(), []
    # The Python clang package does not expose this libclang predicate.
    inlined = conf.lib.clang_Cursor_isFunctionInlined
    inlined.argtypes = [Cursor]
    inlined.restype = ctypes.c_uint

    @lru_cache(None)
    def exported(name):
        return name in public or (Path(name).is_relative_to(pkg) and str(Path(name).resolve()) in public)
    declarations = [c for c in children if not c.kind.is_preprocessing() and c.location.file
                    and exported(c.location.file.name)]
    members = native.member_results(declarations, refs)
    native.discover_values(declarations, refs)
    overloads, friends = {}, {}
    for c in declarations:
        # Clang already resolves aliases in every parameter and result type.
        if c.kind in (K.TYPE_ALIAS_DECL, K.TYPE_ALIAS_TEMPLATE_DECL, K.TYPEDEF_DECL,
                      K.USING_DECLARATION, K.USING_DIRECTIVE, K.NAMESPACE_ALIAS):
            continue
        if c.spelling in names and not (c.kind == K.FUNCTION_DECL and c.spelling in overloads):
            fail(c.location, f'overload or duplicate {c.spelling!r}, use distinct names')
        names.add(c.spelling)
        if c.kind in (K.CLASS_DECL, K.STRUCT_DECL):
            classes.append(native.render(c, names, refs, members, friends))
        elif c.kind == K.ENUM_DECL:
            classes.append(native.enumeration(c))
        elif c.kind == K.FUNCTION_DECL and not c.type.is_function_variadic():
            if c.availability == AvailabilityKind.NOT_AVAILABLE:
                fail(c.location, 'cannot export a deleted or unavailable function')
            if c.is_definition() and not inlined(c):
                fail(c.location, 'add inline to a header definition or put the body in a .cpp file')
            for token in c.get_tokens():
                if token.spelling == '{':
                    break
                if token.spelling == 'consteval':
                    fail(c.location, 'expected a runtime-callable function')
            overloads.setdefault(c.spelling,[]).append(c)
        else:
            fail(c.location, f'unsupported declaration {c.displayname!r} ({c.kind.name})')
    for record in native.SCOPED.values():
        classes.append(native.render(record, names, refs, members, friends))
    # Inline friends are free functions but Clang lists them inside the
    # defining class. Avoid duplicating an explicit namespace declaration.
    for c in friends.values():
        if c.spelling in names and c.spelling not in overloads:
            fail(c.location, f'duplicate {c.spelling!r}, use distinct names')
        group = overloads.setdefault(c.spelling, [])
        if not any(f.get_usr() == c.get_usr() for f in group):
            group.append(c)
    functions.extend(native.function(group) for group in overloads.values())
    stub, binding = native.emit(classes, functions, refs, members)
    source = BRIDGE_HEADER if bridge else 'api.hpp'
    stub = f'# Generated by pycpp. Edit {source} instead.\n' + stub.rstrip() + '\n'
    ast.parse(stub)
    # An existing 1.2 development package may run the upgraded tool before
    # its first init. It has no local copy of the interface support header.
    if bridge:
        binding = binding.replace('#include "tools/pycpp.hpp"', '#include "_pycpp/pycpp.hpp"', 1)
    elif not (pkg / 'tools/pycpp.hpp').exists():
        support = Path(__file__).with_name('pycpp.hpp').read_text()
        binding = binding.replace('#include "tools/pycpp.hpp"', support, 1)
    cpp = '#include <Python.h>\n' + includes + '\n' + binding
    return dict(stub=stub, cpp=cpp, inputs=snapshot, deps=sorted(deps))


if __name__ == '__main__':
    try:
        print(json.dumps(generate(Path(sys.argv[1]))))
    except Exception as exc:
        sys.exit(str(exc))
