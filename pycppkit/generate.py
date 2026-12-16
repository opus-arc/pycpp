"""Validate the actual C++ interface with Apple libclang before accepting litgen output."""
import ast
import json
import keyword
from pathlib import Path
import sys

import litgen
from clang.cindex import Config, CursorKind as K, Index
from .runtime import inputs


def fail(loc, reason):
    raise ValueError(f'{loc.file}:{loc.line}:{loc.column}: {reason}. '
                     'Use a global function with named scalar parameters and literal defaults. '
                     'Keep complex types and templates behind it in a private header or .cpp.')


def pytype(t, loc):
    s = t.spelling
    if s.startswith('const ') and s.endswith(' &'):
        s = s[6:-2]
    elif s.startswith('const '):
        s = s[6:]
    if s.startswith('std::vector<') and s.endswith('>'):
        elem = s[len('std::vector<'):-1]
        if elem in ('double', 'float', 'int', 'bool', 'std::string'):
            return 'List[' + types[elem] + ']'
    if s not in types:
        fail(loc, f'unsupported public type {t.spelling!r}')
    return types[s]


types = {'void':'None', 'bool':'bool', 'float':'float', 'double':'float', 'std::string':'str',
         **dict.fromkeys(('int', 'unsigned int', 'short', 'long', 'unsigned long', 'long long',
                          'unsigned long long', 'unsigned short'), 'int')}


def generate(pkg):
    cfg = json.loads((pkg / 'tools/pycpp.json').read_text())
    Config.set_library_file(cfg['libclang'])
    args = ['-x', 'c++-header', '-std=c++' + cfg['std'], '-isysroot', cfg['sdk'],
            '-resource-dir', cfg['resource'], '-I' + str(pkg)]
    headers = [pkg / 'api.hpp', *sorted(pkg.glob('api_*.hpp'))]
    if not headers[0].is_file():
        raise ValueError(f'{headers[0]}:1:1: missing public header (keep an empty api.hpp for zero exports)')
    files = {str(h): h.read_text() for h in headers}
    # Parse all public headers as the binding translation unit sees them.
    includes = '\n'.join('#include "' + h.name + '"' for h in headers)
    src = str(pkg / 'tools/cache/interface.cpp')
    index = Index.create()
    def parse(path):
        return index.parse(path, args=args, unsaved_files=[(src, includes), *files.items()])
    unit = parse(str(headers[0]) if len(headers) == 1 else src)
    errors = [d for d in unit.diagnostics if d.severity >= 3]
    if errors:
        # EOF errors in a nested include sometimes refer to the synthetic include line.
        if any(str(d.location.file) == src for d in errors):
            direct = [str(d) for h in files for d in parse(h).diagnostics if d.severity >= 3]
            if direct:
                raise ValueError('\n'.join(direct))
        raise ValueError('\n'.join(map(str, errors)))
    deps = set()
    for inc in unit.get_includes():
        f = Path(inc.include.name).resolve()
        if f.is_relative_to(pkg) and str(f) not in files:
            deps.add(str(f.relative_to(pkg)))
    snapshot = inputs(pkg, deps)
    expected = {}
    for c in unit.cursor.get_children():
        if not c.location.file or str(c.location.file) not in files:
            continue
        if c.kind != K.FUNCTION_DECL or c.is_definition() or c.type.is_function_variadic():
            fail(c.location, f'unsupported declaration {c.displayname!r} ({c.kind.name})')
        if c.spelling in expected:
            fail(c.location, f'overload or duplicate {c.spelling!r}, use distinct names')
        params = []
        for p in c.get_arguments():
            if not p.spelling or keyword.iskeyword(p.spelling):
                fail(p.location, f'invalid Python argument name {p.spelling!r}')
            params.append((p.spelling, pytype(p.type, p.location),
                           any(t.spelling == '=' for t in p.get_tokens())))
        if c.spelling.startswith('_') or keyword.iskeyword(c.spelling):
            fail(c.location, f'invalid public Python name {c.spelling!r}')
        expected[c.spelling] = (params, pytype(c.result_type, c.location), c.location)
    o = litgen.LitgenOptions()
    o.python_convert_to_snake_case = False
    code = litgen.generate_code(o, '\n'.join(files.values()))
    body = ast.parse(code.stub_code).body
    names = set()
    for f in body:
        if not isinstance(f, ast.FunctionDef) or f.name not in expected or f.name in names:
            raise ValueError(f'{headers[0]}:1:1: litgen emitted an unexpected declaration. '
                             'Move helpers, preprocessor branches or overloads to a private header.')
        params, ret, loc = expected[f.name]
        names.add(f.name)
        args, defaults = f.args.args, f.args.defaults
        actual = [(p.arg, ast.unparse(p.annotation), i >= len(args) - len(defaults))
                  for i, p in enumerate(args)]
        if (params != actual or ast.unparse(f.returns) != ret or
                f'm.def("{f.name}",' not in code.pydef_code):
            fail(loc, f'litgen changed signature of {f.name}')
        for default in defaults:
            try:
                v = ast.literal_eval(default)
                if type(v) not in (int, float, bool, str):
                    raise ValueError
            except (ValueError, SyntaxError):
                fail(loc, f'non-literal default in {f.name}')
    for n in expected.keys() - names:
        fail(expected[n][2], f'litgen skipped {n}')
    stub = '# Generated by pycpp. Edit api.hpp instead.\n'
    if 'List[' in code.stub_code:
        stub += 'from typing import List\n'
    stub += code.stub_code.rstrip() + '\n'
    ast.parse(stub)
    cpp = (includes + '\n#include <pybind11/pybind11.h>\n#include <pybind11/stl.h>\n'
           'namespace py = pybind11;\n' + code.glue_code +
           '\nPYBIND11_MODULE(_native, m) {\n' + code.pydef_code + '\n}\n')
    return dict(stub=stub, cpp=cpp, inputs=snapshot, deps=sorted(deps))


if __name__ == '__main__':
    try:
        print(json.dumps(generate(Path(sys.argv[1]))))
    except Exception as exc:
        sys.exit(str(exc))
