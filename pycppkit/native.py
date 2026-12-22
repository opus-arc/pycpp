"""Generate CPython functions, type slots and stubs from Clang cursors."""
from dataclasses import dataclass
import ast
import json
import keyword
import math
import re
from pathlib import Path

from clang.cindex import AccessSpecifier as Access, CursorKind as K, RefQualifierKind, TokenKind, TypeKind

INTEGERS = {'char', 'int', 'long', 'long long', 'short', 'unsigned int', 'unsigned long',
            'unsigned long long', 'unsigned short', 'signed char', 'unsigned char'}
SCALARS = {**dict.fromkeys(INTEGERS, 'int'), 'void': 'None', 'float': 'float',
           'double': 'float', 'long double': 'float', 'bool': 'bool', 'std::string': 'str', 'pycpp::Int': 'int'}
OPERATORS = {'operator()': '__call__', 'operator[]': '__getitem__', 'operator+': '__add__',
             'operator==': '__eq__', 'operator<': '__lt__', 'operator-': '__sub__',
             'operator*':'__mul__', 'operator/':'__truediv__', 'operator<=':'__le__',
             'operator>=':'__ge__', 'operator>':'__gt__', 'operator!=':'__ne__'}
ARITHMETIC = {'__add__':('add','+'), '__sub__':('subtract','-'),
              '__mul__':('multiply','*'), '__truediv__':('true_divide','/')}
BINARY = set(OPERATORS.values()) - {'__getitem__','__call__'}


def reject(c, msg):
    p = c.location
    raise ValueError(f'{p.file}:{p.line}:{p.column}: {msg} ({c.displayname})')


def identifier(c):
    n = c.spelling
    if not n.isascii() or not n.isidentifier() or keyword.iskeyword(n) or n.startswith('_'):
        reject(c, 'expected a public Python name')
    return n


# Keep the Python shape and key restrictions together. The same classification
# also decides whether the optional container conversions must be emitted.
WIDE_STRINGS = {'wstring', 'u8string', 'u16string', 'u32string'}
FLOATS = {'float', 'double', 'long double'}
EXTRA_SEQUENCES = {'forward_list', 'queue', 'priority_queue', 'stack', 'valarray',
                   'multiset', 'unordered_multiset'}
SEQUENCES = {'vector', 'list', 'deque'} | EXTRA_SEQUENCES
MAPS = {'map', 'unordered_map'}
MULTIMAPS = {'multimap', 'unordered_multimap'}
SETS = {'set', 'unordered_set'}
MUTABLE = SEQUENCES | MAPS | MULTIMAPS | SETS
ADAPTORS = EXTRA_SEQUENCES | MULTIMAPS | {'bitset', 'variant', 'monostate', 'byte'}
EXTENDED = (MUTABLE - {'vector'}) | {'tuple', 'array', 'optional', 'complex'}


def value_type(t, c, *, key=False, nested=False):
    """Validate the full C++ value tree before generating a Python signature."""
    t = t.get_canonical()
    name = t.spelling.removeprefix('const ')
    if name in SCALARS and (name != 'void' or not nested):
        return name, SCALARS[name]
    if name in VALUES and t.kind in (TypeKind.RECORD, TypeKind.ENUM):
        if key and not VALUES[name][1]:
            reject(c, f'{name} is not an immutable Python key. Use a tuple of its fields')
        return name,name
    tag = name.partition('<')[0]
    family = tag.removeprefix('std::') if tag.startswith('std::') else ''
    if key and family in MUTABLE:
        reject(c, f'{name} would produce an unhashable Python key')

    if family in ('unordered_map', 'unordered_multimap', 'unordered_set', 'unordered_multiset'):
        key_type = t.get_template_argument_type(0).get_canonical().spelling
        hasher = t.get_template_argument_type(2 if family in MAPS | MULTIMAPS else 1).get_canonical().spelling
        if (key_type.partition('<')[0] in ('std::pair','std::array','std::tuple')
                and hasher==f'std::hash<{key_type}>'):
            reject(c, f'no portable default hash for {key_type}. Include the package pycpp.hpp '
                      f'and use pycpp::{family} or supply a hasher')

    def part(i, hashable=key):
        return value_type(t.get_template_argument_type(i), c, key=hashable, nested=True)[1]

    if family in WIDE_STRINGS or name == 'std::filesystem::path':
        return name, 'str'
    if tag == 'std::chrono::duration':
        rep = t.get_template_argument_type(0).get_canonical().spelling
        if rep not in INTEGERS | FLOATS:
            reject(c, 'use a numeric duration representation')
        return name, SCALARS[rep]
    if tag == 'std::chrono::time_point':
        return name, part(1)
    if tag in ('pycpp::TensorView', 'pycpp::Tensor'):
        view = tag == 'pycpp::TensorView'
        elem = t.get_template_argument_type(0).get_canonical()
        base = elem.spelling.removeprefix('const ')
        rank = re.search(r', (\d+)>$', name)
        if rank and int(rank[1]) > 64:
            reject(c, 'tensor rank exceeds the Python buffer limit of 64 dimensions')
        if key:
            reject(c, 'a tensor cannot be a Python dictionary key')
        if view and (nested or c.kind != K.PARM_DECL or c.semantic_parent.kind == K.CONSTRUCTOR):
            reject(c, 'TensorView is a borrowed function input. Use Tensor for owned values')
        if not view and elem.is_const_qualified():
            reject(c, 'use mutable elements for Tensor storage')
        supported = (INTEGERS - {'char'}) | {'float', 'double', '_Float16',
                                             'std::complex<float>', 'std::complex<double>'}
        if view:
            supported.add('__bf16')
            if elem.is_const_qualified():
                supported.add('bool')
        if base not in supported:
            reject(c, f'unsupported tensor element {elem.spelling!r}. Use a numeric dtype or uint8_t for masks')
        if c.kind == K.PARM_DECL:
            return name, '_TensorInput'
        return name, 'memoryview'
    if family == 'span':
        value = t.get_template_argument_type(0)
        base = value.get_canonical().spelling.removeprefix('const ')
        if (nested or c.kind != K.PARM_DECL or c.semantic_parent.kind == K.CONSTRUCTOR
                or not value.is_const_qualified() or base not in INTEGERS | {'float', 'double'}):
            reject(c, 'use std::span<const T> for a numeric function input or std::vector<T> for owned data')
        return name, f'list[{SCALARS[base]}] | memoryview'
    if name == 'std::monostate':
        return name, 'None'
    if family == 'variant':
        hints = tuple(part(i) for i in range(t.get_num_template_arguments()))
        if any(t.get_template_argument_type(i).is_const_qualified() for i in range(len(hints))):
            reject(c, 'use mutable value types inside std::variant')
        shapes = [branch.partition('[')[0] for hint in hints for branch in alternatives(hint)]
        if len(set(shapes)) != len(shapes):
            reject(c, 'ambiguous std::variant alternatives share a Python type. Use distinct shapes or an explicit tag')
        VARIANTS[name] = hints
        return name, ' | '.join(hints)
    if family == 'valarray' and t.get_template_argument_type(0).get_canonical().spelling not in (
            INTEGERS | {'float', 'double', 'long double', 'bool', 'std::complex<float>',
                        'std::complex<double>', 'std::complex<long double>'}):
        reject(c, 'use a numeric std::valarray or a std::vector')
    if family in SEQUENCES:
        return name, f'list[{part(0)}]'
    if family in MULTIMAPS:
        return name, f'list[tuple[{part(0)}, {part(1)}]]'
    if family == 'bitset' or name == 'std::byte':
        return name, 'int'
    if family in MAPS:
        return name, f'dict[{part(0, True)}, {part(1)}]'
    if family in SETS:
        return name, f'set[{part(0, True)}]'
    if tag in ('std::pair', 'std::tuple'):
        parts = ', '.join(part(i) for i in range(t.get_num_template_arguments()))
        return name, f'tuple[{parts or "()"}]'
    if tag == 'std::array':
        return name, f'tuple[{part(0)}, ...]'
    if tag == 'std::optional':
        hint = part(0)
        if 'None' in alternatives(hint):
            reject(c, 'nested optional would collapse two distinct null values')
        return name, f'{hint} | None'
    if tag == 'std::complex' and part(0) == 'float':
        return name, 'complex'
    reject(c, f'unsupported type {t.spelling!r}')


def convert(t, c):
    if t.kind == TypeKind.LVALUEREFERENCE:
        t = t.get_pointee()
        if not t.is_const_qualified():
            reject(c, 'only const references are supported')
    return value_type(t, c)


def output(t, expr):
    # Copy native references before allocating Python containers: GC callbacks
    # can mutate a live owner during a recursive conversion.
    if t.kind == TypeKind.LVALUEREFERENCE and t.get_pointee().get_canonical().kind == TypeKind.RECORD:
        return f'return detail::snapshot({expr});'
    return f'return detail::to({expr});'


def argument(kind, item):
    if kind.startswith('pycpp::TensorView<'):
        return f'detail::TensorInput<{kind}>({item}).get()'
    if kind.startswith('std::span<'):
        return f'detail::SpanInput<{kind}>({item}).get()'
    convert = 'integer' if kind in INTEGERS else 'from'
    return f'detail::{convert}<{kind}>({item})'


@dataclass(frozen=True)
class Lookup:
    owner: str
    name: str
    alias: str
    cpp: str


def pointer_target(t):
    t = t.get_canonical()
    if t.kind != TypeKind.POINTER:
        return None
    record = t.get_pointee()
    if record.kind != TypeKind.RECORD or record.is_volatile_qualified():
        return None
    decl = record.get_declaration()
    if decl.kind in (K.STRUCT_DECL, K.CLASS_DECL) and decl.spelling and decl.get_usr():
        return decl


def is_lookup(m):
    return any(a.kind == K.ANNOTATE_ATTR and a.spelling == 'pycpp:lookup' for a in m.get_children())


def lookup_types(owner, offset):
    lookups = {}
    for m in owner.get_children():
        if m.kind != K.CXX_METHOD or m.access_specifier != Access.PUBLIC:
            continue
        if not is_lookup(m):
            continue
        decl = pointer_target(m.result_type)
        if (not decl or m.result_type.get_canonical().get_pointee().is_const_qualified()
                or [p.type.spelling for p in m.get_arguments()] != ['int']):
            reject(m, 'pycpp:lookup requires T* method(int key) with a non-const class T')
        name = identifier(m)
        alias = owner.spelling + identifier(decl) + 'Ref'
        if decl.get_usr() in lookups or any(r.alias == alias for r in lookups.values()):
            reject(m, 'duplicate reference type or lookup')
        cpp = f'detail::KeyRef<::{owner.spelling}, &::{owner.spelling}::{name}, {offset + len(lookups)}>'
        lookups[decl.get_usr()] = Lookup(owner.spelling, name, alias, cpp)
    return lookups


@dataclass(frozen=True)
class Member:
    owner: str
    child: str
    fields: tuple[str, ...]
    slot: int
    index: int

    @property
    def alias(self):
        return f'{self.child} | None'


def member_results(declarations, slots):
    """Only direct, mutable subobjects of another exported type can be views."""
    classes = {c.get_usr(): c for c in declarations if c.kind in (K.CLASS_DECL, K.STRUCT_DECL)}
    result, targets = {}, {}
    for owner_id, owner in classes.items():
        fields, returns, explicit = {}, set(), set()
        for m in owner.get_children():
            if m.kind == K.FIELD_DECL:
                t = m.type.get_canonical()
                if t.kind != TypeKind.RECORD or t.is_const_qualified() or t.is_volatile_qualified():
                    continue
                target = t.get_declaration().get_usr()
                if target in classes and m.spelling:
                    fields.setdefault(target, []).append(m.spelling)
            elif m.kind == K.CXX_METHOD and m.access_specifier == Access.PUBLIC:
                child = pointer_target(m.result_type)
                if child is not None:
                    returns.add(child.get_usr())
                    if is_lookup(m):
                        explicit.add(child.get_usr())
        for target, names in fields.items():
            if target not in returns or target in explicit:
                continue
            if target not in targets:
                targets[target] = len(slots)
                slots.append(classes[target].spelling)
            result[owner_id, target] = Member(owner.spelling, classes[target].spelling,
                                              tuple(names), targets[target], len(result))
    return result


def member_code(members):
    # Explicitly instantiate a typed pointer-to-member for each field. The
    # compiler checks layout, even for private fields and non-standard-layout types.
    code = ['namespace pycpp_detail {']
    registered = set()
    for view in members.values():
        if view.slot not in registered:
            registered.add(view.slot)
            code.append(f'template<> inline constexpr int member_slot<::{view.child}> = {view.slot};')
    for view in members.values():
        tags = []
        for i, field in enumerate(view.fields):
            tag = f'Field_{view.index}_{i}'
            code.append(f'struct {tag} {{ friend constexpr auto field({tag}) noexcept; }};')
            code.append(f'template struct MemberField<{tag}, &::{view.owner}::{field}>;')
            tags.append(f'field({tag}{{}})')
        code.append(f'static PyObject* member_{view.index}(PyObject* self, ::{view.child}* value) {{')
        code.append(f'    return view_of<::{view.owner}>(self, value, {", ".join(tags)});')
        code.append('}')
    code.append('} // namespace pycpp_detail\n')
    return '\n'.join(code)


def result_lookup(m, lookups, members):
    """Only a registered owner can turn a returned child into a reference."""
    if m.kind != K.CXX_METHOD:
        return None
    child = pointer_target(m.result_type)
    if child is None:
        return None
    ref = lookups.get(child.get_usr())
    if not ref:
        member = members.get((m.semantic_parent.get_usr(), child.get_usr()))
        if member:
            if m.result_type.get_canonical().get_pointee().is_const_qualified():
                reject(m, 'cannot expose a const pointer as a mutable member')
            return member
        reject(m, f'unsupported type {m.result_type.spelling!r}. Returning a child requires a stable '
                  f'[[clang::annotate("pycpp:lookup")]] {child.spelling}* lookup(int key) '
                  'or a direct member of an exported class')
    if ref.name == m.spelling:
        return ref
    if m.result_type.get_canonical().get_pointee().is_const_qualified():
        reject(m, 'cannot expose a const pointer as a mutable reference')
    definition = child.get_definition() or child
    if not any(f.kind == K.FIELD_DECL and f.spelling == 'key' and
               f.access_specifier == Access.PUBLIC and f.type.get_canonical().kind == TypeKind.INT
               for f in definition.get_children()):
        reject(m, f'returning {child.spelling}* requires a public int key field on {child.spelling}')
    return ref


# The generator runs once per translation unit. Discover value names from that
# unit. Never use module attributes for native layout checks at call time.
VALUES = {}
VARIANTS = {}


def discover_values(declarations, refs):
    VALUES.clear()
    VARIANTS.clear()
    for c in declarations:
        enum = c.kind == K.ENUM_DECL and c.is_scoped_enum()
        if c.kind != K.STRUCT_DECL and not enum:
            continue
        if not c.is_definition():
            continue
        if not enum and any(m.kind == K.FIELD_DECL and (m.access_specifier != Access.PUBLIC
                or m.type.get_canonical().kind in (TypeKind.POINTER, TypeKind.LVALUEREFERENCE,
                                                  TypeKind.RVALUEREFERENCE)) for m in c.get_children()):
            continue
        VALUES[c.spelling] = (len(refs), enum)
        refs.append(c.spelling)


def value_support():
    code = ['namespace pycpp_detail {']
    for name, (slot, enum) in VALUES.items():
        base = 'EnumValue' if enum else 'RecordValue'
        code.append(f'template<> struct Container<::{name}> : {base}<::{name}, {slot}> {{}};')
    return '\n'.join(code) + '\n}\n'


def enumeration(c):
    name = identifier(c)
    if name not in VALUES:
        reject(c, 'use a complete scoped enum class')
    slot = VALUES[name][0]
    stub = [f'class {name}(_Enum):']
    fn = f'pycpp_enum_{name}'
    code = [f'static int {fn}(PyObject* m) {{', '    using namespace pycpp_detail;',
            '    Owned values(PyDict_New());']
    for item in c.get_children():
        if item.kind != K.ENUM_CONSTANT_DECL:
            continue
        key = identifier(item)
        stub.append(f'    {key} = {item.enum_value}')
        code.append(f'    {{ Owned v(to(static_cast<std::underlying_type_t<::{name}>>(::{name}::{key})));'
                    f' if (PyDict_SetItemString(values.p, "{key}", v.p) < 0) return -1; }}')
    if len(stub)==1:
        stub.append('    ...')
    code.append(f'    return publish_enum(m, "{name}", {slot}, values.p);\n}}')
    return '\n'.join(stub)+'\n', '\n'.join(code)+'\n', [fn+'(m)'], []


def scope(state):
    return f'detail::ValueScope value_scope({state}); ' if VALUES else ''


def alternatives(hint):
    """Split a union without splitting unions inside containers."""
    start = depth = 0
    for i, ch in enumerate(hint):
        if ch == '[':
            depth += 1
        elif ch == ']':
            depth -= 1
        elif ch == '|' and not depth:
            yield hint[start:i].strip()
            start = i + 1
    yield hint[start:].strip()


def matches_hint(hint, item):
    branches = list(alternatives(hint))
    if len(branches) > 1:
        return '(' + ' || '.join(matches_hint(b, item) for b in branches) + ')'
    if hint == 'None':
        return f'({item} == Py_None)'
    base = hint.split('[')[0]
    if base == '_TensorInput':
        return f'detail::tensor_input({item})'
    check = {'int':'PyLong_Check', 'str':'PyUnicode_Check', 'float':'PyFloat_Check',
             'bool':'PyBool_Check', 'list':'PyList_Check', '_List':'PyList_Check',
             'dict':'PyDict_Check', 'tuple':'PyTuple_Check', 'set':'PyAnySet_Check',
             'memoryview':'PyObject_CheckBuffer', 'complex':'PyComplex_Check'}.get(base)
    if base in VALUES:
        return f'(reinterpret_cast<PyObject*>(Py_TYPE({item})) == detail::ValueScope::type({VALUES[base][0]}))'
    if check:
        return f'({check}({item})' + (f' && !PyBool_Check({item})' if hint == 'int' else '') + ')'
    return 'true'


def variant_support():
    # Inner variants were visited first. Select by shape without trying coercions
    # or consuming an iterable multiple times.
    code = ['namespace pycpp_detail {']
    for name, hints in VARIANTS.items():
        code.extend([f'template<> struct Container<{name}> {{', f'    using V = {name};',
                     '    static V read(PyObject* obj) {',
                     '        namespace detail = ::pycpp_detail;'])
        for i, hint in enumerate(hints):
            code.append(f'        if ({matches_hint(hint, "obj")}) return V(std::in_place_index<{i}>, '
                        f'from<std::variant_alternative_t<{i}, V>>(obj));')
        code.extend(['        type_error("no matching std::variant alternative");', '    }',
                     '    static PyObject* write(const V& v) {',
                     '        return std::visit([](const auto& x) { return to(x); }, v);',
                     '    }', '};'])
    return '\n'.join(code) + '\n}\n'


def signature(name, m, receiver):
    tokens = list(receiver)
    tokens.extend(arg + ('=' + d[1] if d else '') for (arg, _, _), d in zip(m.args, m.defaults))
    return json.dumps(name + '(' + ', '.join(tokens) + ')\n--\n\n')


def invocation(m, items, owner, constructor):
    params, prefix = [], []
    borrowed = any(isinstance(kind, Lookup) for _, kind, _ in m.args)
    for i, ((_, kind, _), d, item) in enumerate(zip(m.args, m.defaults, items)):
        if isinstance(kind, Lookup):
            params.append(f'{kind.cpp}::resolve(self, {item})')
            continue
        if kind.startswith(('std::span<', 'pycpp::TensorView<')):
            # Keep the buffer export (or converted storage) through the call,
            # including all conversions before checking borrowed node keys.
            if d:
                reject(m.source, 'borrowed inputs require an explicit argument')
            guard = 'SpanInput' if kind.startswith('std::span<') else 'TensorInput'
            prefix.append(f'detail::{guard}<{kind}> input{i}({item});')
            params.append(f'input{i}.get()')
            continue
        value = argument(kind, item)
        if d:
            value = f'({item} ? {value} : static_cast<{kind}>({d[0]}))'
        if borrowed:
            prefix.append(f'auto v{i} = {value};')
            value = f'std::move(v{i})'
        params.append(value)
    if constructor:
        if m.aggregate:
            params = [f'::{owner}{{{", ".join(params)}}}']
        return 'return B::make(type' + ''.join(', '+v for v in params) + ');'
    if isinstance(m.result, Lookup) and m.name == m.result.name:
        return f'return {m.result.cpp}::make(self, {items[0]});'
    target = '::' if not owner else f'::{owner}::' if m.static else 'B::get(self).'
    expr = f'{target}{m.source.spelling}({", ".join(params)})'
    if isinstance(m.result, Lookup):
        body = f'return {m.result.cpp}::from_pointer(self, {expr});'
    elif isinstance(m.result, Member):
        body = f'return detail::member_{m.result.index}(self, {expr});'
    else:
        body = expr+'; Py_RETURN_NONE;' if m.result == 'void' else output(m.source.result_type, expr)
    return ' '.join([*prefix, body])


def dispatch(group, owner=None, constructor=False, call_slot=False):
    """Select once by argument names, arity and Python shape. Never trial-convert."""
    first = group[0]
    label = owner if constructor else first.name
    if constructor or call_slot:
        start = ['Py_ssize_t n = PyTuple_GET_SIZE(tuple);',
                 'PyObject* const* args = n ? &PyTuple_GET_ITEM(tuple, 0) : nullptr;']
        state = 'PyType_GetModuleState(type)' if constructor else 'PyType_GetModuleState(Py_TYPE(self))'
    else:
        start = []
        state = ('PyModule_GetState(self)' if not owner else
                 'PyType_GetModuleState(reinterpret_cast<PyTypeObject*>(self))' if first.static else
                 'PyType_GetModuleState(Py_TYPE(self))')
    kw_dict = 'kw_dict' if constructor else str(call_slot).lower()
    if constructor:
        start = []
    if VALUES:
        start.append(scope(state))
    if len(group) == 1:
        count = len(first.args)
        keys = ', '.join(json.dumps(a[0]) for a in first.args) or 'nullptr'
        required = sum(d is None for d in first.defaults)
        call = invocation(first, [f'ordered[{i}]' for i in range(count)], owner, constructor)
        if not count:
            if constructor or call_slot:
                start.append(f'if (n || (kw && ({kw_dict} ? PyDict_Size(kw) : PyTuple_GET_SIZE(kw)))) detail::type_error("{label} expects no arguments");')
            start.append(call)
        else:
            start.append(f'''PyObject* values[{count}];
        PyObject* const* ordered = args;
        if (__builtin_expect(kw || n != {count}, 0)) {{
            static constexpr const char* keys[] = {{{keys}}};
            if (!detail::bind(args, n, kw, {kw_dict}, keys, {count}, {required}, values))
                detail::type_error("{label}() missing, duplicate or unexpected arguments");
            ordered = values;
        }}
        {call}''')
        return '\n        '.join(start)
    # Disjoint arities need no keyword lookup or shape dispatch in the
    # positional case. Never consume an iterable before selecting the callee.
    counts = [len(m.args) for m in group]
    if len(set(counts)) == len(group) and not any(any(m.defaults) for m in group):
        start.append('if (!kw) switch (n) {')
        for m in group:
            items = [f'args[{i}]' for i in range(len(m.args))]
            start.append(f'case {len(items)}: {{ {invocation(m,items,owner,constructor)} }}')
        start.append('}')
    start.append('int chosen = -1;')
    cases = []
    for i, m in enumerate(group):
        count = len(m.args)
        required = sum(d is None for d in m.defaults)
        items = [f'a{i}[{j}]' for j in range(count)]
        keys = ', '.join(json.dumps(a[0]) for a in m.args) or 'nullptr'
        guard = ' && '.join(f'(!{item} || {matches_hint(hint,item)})'
                           for item, (_, _, hint) in zip(items, m.args)) or 'true'
        start.append(f'''PyObject* a{i}[{max(1,count)}];
        static constexpr const char* keys{i}[] = {{{keys}}};
        if (detail::bind(args,n,kw,{kw_dict},keys{i},{count},{required},a{i})) {{
            ++matches; only = {i};
            if ({guard}) chosen = chosen == -1 ? {i} : -2;
        }}''')
        cases.append(f'case {i}: {{ {invocation(m,items,owner,constructor)} }}')
    start.insert(0, 'int matches = 0, only = -1;')
    start.extend(['switch (matches == 1 ? only : chosen) {', *cases,
                  f'default: detail::type_error("{label}() ambiguous or no matching overload");', '}'])
    return '\n        '.join(start)


def wrapper(owner, group):
    first = group[0]
    n = first.name
    fn = ('call_' if owner else 'pycpp_free_') + n
    flag = 'METH_FASTCALL | METH_KEYWORDS'
    params = 'PyObject* const* args, Py_ssize_t n, PyObject* kw'
    receiver = ['$module','/'] if not owner else ['$self','/']
    if first.static:
        flag += ' | METH_CLASS' if VALUES else ' | METH_STATIC'
        receiver = ['$type','/'] if VALUES else []
    if len(group)==1 and first.handle_call():
        # pycpp::Int is the explicit object-preserving ABI. Retain its
        # one-handle calling convention on CPython's specialized hot path.
        doc = signature(n, first, ['$self'])
        doc = doc.replace(')\\n', ', /)\\n')
        call = invocation(first, ['arg'], owner, False)
        code = f'''static PyObject* {fn}(PyObject* self, PyObject* arg) {{
    try {{ {scope('PyType_GetModuleState(Py_TYPE(self))')}{call} }}
    catch (...) {{ return detail::translate(arg); }}
}}'''
        return code, f'{{"{n}", reinterpret_cast<PyCFunction>({fn}), METH_O, {doc}}}'
    key = 'n ? args[0] : nullptr'
    if len(group)==1 and not first.args:
        flag = flag.replace('METH_FASTCALL | METH_KEYWORDS','METH_NOARGS')
        params = 'PyObject*'
        key = ''
    doc = signature(n,first,receiver) if len(group)==1 else 'nullptr'
    code = f'''static PyObject* {fn}(PyObject* self, {params}) {{
    namespace detail = ::pycpp_detail;
    try {{
        {dispatch(group,owner)}
    }} catch (...) {{ return detail::translate({key}); }}
}}'''
    return code, f'{{"{n}", reinterpret_cast<PyCFunction>({fn}), {flag}, {doc}}}'


@dataclass
class Method:
    source: object
    name: str
    args: list
    result: str | Lookup | Member
    hint: str
    static: bool = False
    aggregate: bool = False

    @property
    def defaults(self):
        if self.aggregate or self.source.kind not in (K.CONSTRUCTOR, K.FUNCTION_DECL, K.CXX_METHOD):
            return [None]*len(self.args)
        return [literal(p) for p in self.source.get_arguments()]

    def handle_call(self):
        return (self.source.kind==K.CXX_METHOD and not self.static and len(self.args)==1
                and self.args[0][1]=='pycpp::Int' and not any(self.defaults))

    def stub(self, name=None, free=False):
        receiver = [] if free or self.static else ['self']
        params = [n+': '+hint + (' = '+default[1] if default else '')
                  for (n, _, hint), default in zip(self.args, self.defaults)]
        special = self.handle_call() or ((name or self.name).startswith('__') and (name or self.name) not in ('__init__','__call__'))
        args = (receiver + params + ['/'] if special else receiver + (['/'] if receiver else []) + params)
        return ('' if free else '    ') + f'def {name or self.name}({", ".join(args)}) -> {self.hint}: ...'

    def unpack(self, items):
        return ', '.join(argument(kind, item) for (_, kind, _), item in zip(self.args, items))


def describe(c, offset, members):
    name = identifier(c)
    if not c.is_definition():
        reject(c, 'expected a complete class')
    methods, ctors, fields = {}, [], []
    lookups = lookup_types(c, offset)
    iterators = {}
    declared_ctor = False
    aggregate = c.kind == K.STRUCT_DECL
    for m in c.get_children():
        if m.kind == K.CXX_BASE_SPECIFIER:
            reject(m, 'inheritance is unsupported')
        if m.kind == K.CONSTRUCTOR:
            declared_ctor = True
        if m.kind == K.FIELD_DECL and m.access_specifier != Access.PUBLIC:
            aggregate = False
        if m.kind == K.DESTRUCTOR and (m.access_specifier != Access.PUBLIC or m.is_deleted_method()):
            reject(m, 'destructor must be public and usable')
        if m.kind in (K.CXX_ACCESS_SPEC_DECL, K.TYPE_ALIAS_DECL, K.TYPEDEF_DECL) or m.access_specifier != Access.PUBLIC:
            continue
        if m.kind == K.DESTRUCTOR:
            continue
        if m.kind in (K.FIELD_DECL,K.VAR_DECL):
            field = identifier(m)
            t = m.type.get_canonical()
            if t.kind in (TypeKind.POINTER,TypeKind.LVALUEREFERENCE,TypeKind.RVALUEREFERENCE) or t.is_volatile_qualified():
                reject(m, f'cannot expose public data member {name}::{field} with borrowed or volatile storage. '
                          'Use private storage or a separate header')
            fields.append((m,field,*convert(m.type,m)))
            continue
        if m.kind not in (K.CXX_METHOD, K.CONSTRUCTOR):
            reject(m, 'expected an ordinary public method or value field')
        if (m.is_deleted_method() or m.type.is_function_variadic() or
                (m.kind == K.CXX_METHOD and m.is_virtual_method())):
            reject(m, 'expected a concrete non-variadic method')
        if m.type.get_ref_qualifier() == RefQualifierKind.RVALUE:
            reject(m, 'a Python instance cannot call an rvalue-only method')
        static = m.kind == K.CXX_METHOD and m.is_static_method()
        if m.spelling in ('begin', 'end') and not static:
            if list(m.get_arguments()) or m.spelling in iterators:
                reject(m, 'expected a single pair of zero-argument begin/end methods')
            iterators[m.spelling] = m
            continue
        n = '__init__' if m.kind == K.CONSTRUCTOR else OPERATORS.get(m.spelling) or identifier(m)
        args = []
        for p in m.get_arguments():
            arg = identifier(p)
            if arg == 'self':
                reject(p, 'self is reserved')
            decl = pointer_target(p.type)
            if decl:
                if decl.get_usr() not in lookups:
                    reject(p, f'unsupported type {p.type.spelling!r}. Keep this method private or '
                           f'declare a stable [[clang::annotate("pycpp:lookup")]] '
                           f'{decl.spelling}* lookup(int key) on {name}')
                ref = lookups[decl.get_usr()]
                args.append((arg, ref, ref.alias))
            elif n in BINARY and p.type.spelling in (name, 'const '+name+' &'):
                args.append((arg, name, 'object' if n == '__eq__' else repr(name)))
            else:
                args.append((arg, *convert(p.type, p)))
        ref = result_lookup(m, lookups, members)
        if ref or any(isinstance(t, Lookup) for _, t, _ in args):
            if static or n.startswith('_') or n in ('set','erase','size','str','repr','keys','values'):
                reject(m, 'references are only supported on ordinary instance methods')
        if n == '__init__':
            ctors.append(Method(m, n, args, 'void', 'None'))
            continue
        if ref:
            result, hint = ref, ref.alias
        else:
            result, hint = ((name, repr(name)) if n in ARITHMETIC and m.result_type.spelling == name
                            else convert(m.result_type, m))
        method = Method(m, n, args, result, hint, static)
        if n in methods and (n.startswith('_') or methods[n][0].static != static or ref or
                              isinstance(methods[n][0].result,(Member,Lookup))):
            reject(m,'cannot overload a protocol, borrowed result or mixed static/instance method')
        methods.setdefault(n, []).append(method)
    if declared_ctor and not ctors:
        reject(c, 'no accessible constructor. Put the constructor under public:')
    if iterators and (len(iterators) != 2 or
                      iterators['begin'].result_type != iterators['end'].result_type):
        reject(c, 'begin and end must return the same iterator type')
    if not ctors:
        ctors.append(Method(c, '__init__', [], 'void', 'None'))
        args = [(n,t,h) for m,n,t,h in fields if m.kind==K.FIELD_DECL]
        if aggregate and args:
            ctors.append(Method(c, '__init__', args, 'void', 'None', aggregate=True))
    return name, ctors, methods, iterators, lookups, fields


def properties(name, fields, methods, ns, code, stub, slots, table, installs):
    descriptions = []
    for m, field, kind, hint in fields:
        static = m.kind == K.VAR_DECL
        writable = not m.type.get_canonical().is_const_qualified()
        getter, setter = 'read_'+field, 'write_'+field
        target = f'::{name}::{field}' if static else f'B::get(self).{field}'
        state = 'PyType_GetModuleState(reinterpret_cast<PyTypeObject*>(self))' if static else 'PyType_GetModuleState(Py_TYPE(self))'
        code.append(f'''static PyObject* {getter}(PyObject* self, void*) {{
    try {{ {scope(state)}return detail::snapshot({target}); }}
    catch (...) {{ return detail::translate(); }}
}}''')
        if static:
            stub.append(f'    {field}: _ClassVar[{hint}]')
            installs.append(f'pycpp_detail::StaticField::publish(m,"{name}","{field}",{ns}::{getter})')
            if writable:
                if 'set_'+field in methods:
                    reject(m,'static setter name conflicts with a public method')
                stub += ['    @staticmethod',f'    def set_{field}(value: {hint}, /) -> None: ...']
                code.append(f'''static PyObject* {setter}(PyObject* self, PyObject* value) {{
    try {{ {scope(state)}{target} = {argument(kind,"value")}; Py_RETURN_NONE; }}
    catch (...) {{ return detail::translate(); }}
}}''')
                table.append(f'{{"set_{field}", reinterpret_cast<PyCFunction>({setter}), METH_CLASS | METH_O, nullptr}}')
            continue
        if writable:
            stub.append(f'    {field}: {hint}')
            code.append(f'''static int {setter}(PyObject* self, PyObject* value, void*) {{
    try {{
        if (!value) detail::type_error("cannot delete {name}.{field}");
        {scope(state)}{target} = {argument(kind,"value")};
        return 0;
    }} catch (...) {{ detail::translate(); return -1; }}
}}''')
        else:
            stub += ['    @property',f'    def {field}(self) -> {hint}: ...']
        descriptions.append(f'{{"{field}", {getter}, {setter if writable else "nullptr"}, nullptr, nullptr}}')
    if descriptions:
        descriptions.append('{nullptr,nullptr,nullptr,nullptr,nullptr}')
        code.append('static PyGetSetDef attributes[] = {\n    '+',\n    '.join(descriptions)+'\n};')
        slots['Py_tp_getset']='attributes'


def render(c, names, refs, members):
    name, ctors, groups, iterators, lookups, fields = describe(c, len(refs), members)
    ns = 'pycpp_bind_' + name
    stub, installs = [], []
    for ref in lookups.values():
        if ref.alias in names:
            reject(c, f'reference name collision: {ref.alias}')
        names.add(ref.alias)
        refs.append(ref)
        stub.extend([f'class {ref.alias}:', '    @property', '    def key(self) -> int: ...', ''])
        installs.append(f'{ns}::{ref.cpp}::publish(m, "{ref.alias}")')
    stub.append(f'class {name}:')
    for method in ctors:
        if len(ctors)>1:
            stub.append('    @_overload')
        stub.append(method.stub())
    code = [f"""namespace {ns} {{
namespace detail = ::pycpp_detail;
using B = detail::Box<::{name}>;
static PyObject* construct(PyTypeObject* type, PyObject* const* args, Py_ssize_t n, PyObject* kw, bool kw_dict) {{
    try {{
        {dispatch(ctors, name, True)}
    }} catch (...) {{ return detail::translate(); }}
}}
static PyObject* create(PyTypeObject* type, PyObject* tuple, PyObject* kw) {{
    return construct(type, PySequence_Fast_ITEMS(tuple), PyTuple_GET_SIZE(tuple), kw, true);
}}"""]
    table = []
    slots = {'Py_tp_new':'create', 'Py_tp_dealloc':'B::drop', 'Py_tp_methods':'methods'}
    if len(ctors)==1:
        code.append('static char doc[] = '+signature(name,ctors[0],[])+';')
        slots['Py_tp_doc']='doc'
    field_installs = []
    properties(name, fields, groups, ns, code, stub, slots, table, field_installs)
    methods = {key: group[0] for key, group in groups.items() if len(group)==1 and not group[0].static}
    for n, group in groups.items():
        method = group[0]
        for item in group:
            if len(group)>1:
                stub.append('    @_overload')
            if item.static:
                stub.append('    @staticmethod')
            stub.append(item.stub())
        if n in BINARY:
            exp = name if n in ARITHMETIC else 'bool'
            if method.result != exp or [t for _, t, _ in method.args] != [name]:
                reject(method.source, 'operator requires a matching class operand and result')
            continue
        if n == '__call__':
            slots['Py_tp_call']='invoke'
            code.append(f'''static PyObject* invoke(PyObject* self, PyObject* tuple, PyObject* kw) {{
    try {{ {dispatch(group,name,call_slot=True)} }}
    catch (...) {{ return detail::translate(); }}
}}''')
            continue
        if n != '__getitem__':
            fn, entry = wrapper(name,group)
            code.append(fn)
            table.append(entry)
        if n not in methods:
            continue
        if n in ('str','repr'):
            if method.args or method.hint != 'str':
                reject(method.source, f'{n}() must return std::string')
            slots['Py_tp_'+n] = 'slot_'+n
            stub.append(method.stub(f'__{n}__'))
            code.append(f'static PyObject* slot_{n}(PyObject* o) {{ return call_{n}(o,nullptr); }}')
        if n == 'size':
            if method.args or method.result not in INTEGERS:
                reject(method.source, 'size() must return a native integer')
            slots['Py_mp_length'] = 'size_slot'
            stub.append(method.stub('__len__'))
            code.append("""static Py_ssize_t size_slot(PyObject* self) {
    try { return detail::length(B::get(self).size()); }
    catch (...) { detail::translate(); return -1; }
}""")

    get = methods.get('__getitem__') or methods.get('get')
    if get and len(get.args) == 1 and get.result != 'void':
        slots['Py_mp_subscript'] = 'subscript'
        state = scope('PyType_GetModuleState(Py_TYPE(self))')
        code.append(f'''static PyObject* subscript(PyObject* self, PyObject* key) {{
    try {{ {state}{invocation(get,["key"],name,False)} }}
    catch (...) {{ return detail::translate(key); }}
}}''')
        if get.name == 'get':
            stub.append(get.stub('__getitem__'))
        write = methods.get('set')
        erase = methods.get('erase')
        if write and len(write.args) == 2 and write.result == 'void':
            stub.append(write.stub('__setitem__'))
        else:
            write = None
        if erase and len(erase.args) == 1 and erase.result == 'void':
            stub.append(erase.stub('__delitem__'))
        else:
            erase = None
        if write or erase:
            slots['Py_mp_ass_subscript'] = 'assign'
            store = 'detail::type_error("assignment unsupported");'
            delete = 'detail::type_error("deletion unsupported");'
            if write:
                store = f'B::get(self).set({write.unpack(["key","value"])});'
            if erase:
                delete = f'B::get(self).erase({erase.unpack(["key"])});'
            code.append(f"""static int assign(PyObject* self, PyObject* key, PyObject* value) {{
    try {{
        {state}if (value) {{ {store} }} else {{ {delete} }}
        return 0;
    }} catch (...) {{ detail::translate(key); return -1; }}
}}""")
    elif '__getitem__' in methods:
        reject(get.source, 'operator[] needs a single argument and a return value')

    for op, (slot,symbol) in ARITHMETIC.items():
        if op not in methods:
            continue
        slots['Py_nb_'+slot] = slot
        code.append(f"""static PyObject* {slot}(PyObject* a, PyObject* b) {{
    if (Py_TYPE(a) != Py_TYPE(b)) Py_RETURN_NOTIMPLEMENTED;
    try {{ return B::make(Py_TYPE(a), B::get(a) {symbol} B::get(b)); }}
    catch (...) {{ return detail::translate(); }}
}}""")
    if (BINARY - ARITHMETIC.keys()).intersection(methods):
        slots['Py_tp_richcompare'] = 'compare'
        code.append("""static PyObject* compare(PyObject* a, PyObject* b, int op) {
    if (Py_TYPE(a) != Py_TYPE(b)) Py_RETURN_NOTIMPLEMENTED;
    try {
        auto& x = B::get(a);
        auto& y = B::get(b);""")
        for key, symbol in (('ne','!='),('le','<='),('ge','>='),('gt','>')):
            if f'__{key}__' in methods:
                code.append(f'        if (op == Py_{key.upper()}) return detail::to(x {symbol} y);')
        if '__eq__' in methods:
            slots['Py_tp_hash'] = 'PyObject_HashNotImplemented'
            code.append('        if (op == Py_EQ || op == Py_NE) return detail::to((x == y) == (op == Py_EQ));')
        if '__lt__' in methods:
            code.append('        if (op == Py_LT) return detail::to(x < y);\n        if (op == Py_GT) return detail::to(y < x);')
        code.append('        Py_RETURN_NOTIMPLEMENTED;\n    } catch (...) { return detail::translate(); }\n}')
    values = methods.get('keys') or methods.get('values')
    if iterators:
        slots['Py_tp_iter'] = 'iterate'
        stub.append('    def __iter__(self, /) -> _Iterator[_Any]: ...')
        code.append("""static PyObject* iterate(PyObject* self) {
    try {
        SCOPEauto& data = B::get(self);
        auto first = data.begin();
        using V = typename std::iterator_traits<decltype(first)>::value_type;
        return detail::iterator(detail::to(std::vector<V>(first, data.end())));
    } catch (...) { return detail::translate(); }
}""".replace('SCOPE',scope('PyType_GetModuleState(Py_TYPE(self))')))
    elif values and not values.args and isinstance(values.result,str) and values.hint.startswith('list['):
        slots['Py_tp_iter'] = 'iterate'
        stub.append(f"    def __iter__(self, /) -> _Iterator[{values.hint[5:-1]}]: ...")
        code.append(f"""static PyObject* iterate(PyObject* self) {{
    return detail::iterator(call_{values.name}(self, nullptr));
}}""")
    table.append('{nullptr, nullptr, 0, nullptr}')
    code.append('static PyMethodDef methods[] = {\n    ' + ',\n    '.join(table) + '\n};')
    entries = [f'{{{k}, reinterpret_cast<void*>({v})}}' for k,v in slots.items()]
    entries.append('{0, nullptr}')
    code.append('static PyType_Slot slots[] = {\n    ' + ',\n    '.join(entries) + '\n};')
    code.append(f'}} // namespace {ns}')
    attach = VALUES or lookups or any(view.owner == name for view in members.values())
    publish = 'publish<true>' if attach else 'publish'
    installs.append(f'{ns}::B::{publish}(m, "{name}", {ns}::slots, {ns}::B::fast_new<{ns}::construct>)')
    if name in VALUES:
        installs.append(f'pycpp_detail::remember_type(m,"{name}",{VALUES[name][0]})')
    installs.extend(field_installs)
    types = [kind for method in (*ctors, *(m for group in groups.values() for m in group))
             for kind in (method.result, *(arg[1] for arg in method.args)) if isinstance(kind, str)]
    types.extend(t for _,_,t,_ in fields)
    return '\n'.join(stub)+'\n', '\n'.join(code)+'\n', installs, types


def literal(p):
    """Use Clang tokens for the C++ spelling and a literal-only Python signature."""
    tokens = [t.spelling for t in p.get_tokens() if t.kind != TokenKind.COMMENT]
    if '=' not in tokens:
        return None
    parts = tokens[tokens.index('=')+1:]
    spelling = ''.join(parts)
    if spelling == 'std::nullopt':
        return spelling, 'None'
    if spelling in ('true', 'false'):
        return spelling, spelling.title()
    if len(parts) == 1 and spelling.startswith('"'):
        # Clang escapes non-ASCII UTF-8 bytes as octal in the literal cursor.
        for node in p.walk_preorder():
            if node.kind == K.STRING_LITERAL:
                value = ast.literal_eval('b' + node.spelling).split(b'\0')[0]
                return spelling, ascii(value.decode('utf-8'))
    if len(parts) == 1 or (len(parts) == 2 and parts[0] in ('+', '-')):
        kinds = {child.kind for child in p.walk_preorder()}
        number = spelling.replace("'", "")
        try:
            if K.INTEGER_LITERAL in kinds:
                number = number.rstrip('ulUL')
                return spelling, str(int(number, 0))
            if K.FLOATING_LITERAL in kinds:
                value = float(number.rstrip('fFlL'))
                if math.isfinite(value):
                    return spelling, repr(value)
        except ValueError:
            pass
    reject(p, 'use a simple literal default')


def free_type(t, c):
    kind, hint = convert(t, c)
    if hint.startswith('list['):
        hint = '_List' + hint[4:]
    return kind, hint


def function(cursors):
    group, types, stubs = [], [], []
    for c in cursors:
        args = [(identifier(p), *free_type(p.type,p)) for p in c.get_arguments()]
        result, hint = free_type(c.result_type,c)
        item = Method(c,identifier(c),args,result,hint)
        group.append(item)
        if len(cursors)>1:
            stubs.append('@_overload')
        stubs.append(item.stub(free=True))
        types.extend(t for _,t,_ in args)
        types.append(result)
    fn, entry = wrapper(None,group)
    return '\n'.join(stubs), fn, entry, types


def emit(classes, functions, refs, members):
    ref_count = len(refs)
    stubs, code, installs, methods = [], [], [], []
    used = []
    for hint, wrapper, calls, types in classes:
        used.extend(types)
        stubs.append(hint)
        code.append(wrapper)
        installs.extend(f'        if ({call} < 0) return -1;' for call in calls)
    for hint, wrapper, entry, types in functions:
        used.extend(types)
        stubs.append(hint)
        code.append(wrapper)
        methods.append(entry)
    stub = '\n'.join(stubs)
    if '_TensorInput' in stub:
        stub = '''from array import array as _Array
from typing import Protocol as _Protocol, Sequence as _Sequence

class _Shaped(_Protocol):
    @property
    def shape(self) -> _Sequence[int]: ...

_TensorInput = memoryview | _Array | bytes | bytearray | _Shaped

''' + stub
    if '_ClassVar[' in stub:
        stub = 'from typing import ClassVar as _ClassVar\n' + stub
    if '(_Enum)' in stub:
        stub = 'from enum import Enum as _Enum\n' + stub
    if '@_overload' in stub:
        stub = 'from typing import overload as _overload\n' + stub
    if '_List[' in stub:
        stub = 'from typing import List as _List\n' + stub
    if '_Any]' in stub:
        stub = 'from typing import Any as _Any\n' + stub
    if '_Iterator[' in stub:
        stub = 'from typing import Iterator as _Iterator\n\n' + stub
    methods.append('{nullptr, nullptr, 0, nullptr}')
    support = Path(__file__).with_suffix('.hpp').read_text()
    signatures = ' '.join(used)
    families = set(re.findall(r'\bstd::(\w+)', signatures))
    tensors = 'pycpp::Tensor<' in signatures or 'pycpp::TensorView<' in signatures
    if tensors or families & {'vector', 'span'}:
        support += Path(__file__).with_name('bulk.hpp').read_text()
    if tensors or VALUES or families & (EXTENDED | ADAPTORS | WIDE_STRINGS | {'filesystem'}):
        support += Path(__file__).with_name('containers.hpp').read_text()
    if 'complex' in families and ('vector' in families or tensors):
        support += '''
namespace pycpp_detail {
template<> inline constexpr const char* buffer_format<std::complex<float>> = "Zf";
template<> inline constexpr const char* buffer_format<std::complex<double>> = "Zd";
}
'''
    if 'span' in families:
        support += Path(__file__).with_name('span.hpp').read_text()
    if tensors:
        support += Path(__file__).with_name('tensor.hpp').read_text()
    if 'chrono' in families:
        support += Path(__file__).with_name('science.hpp').read_text()
    if families & (WIDE_STRINGS | {'filesystem'}):
        support += Path(__file__).with_name('text.hpp').read_text()
    if families & ADAPTORS:
        support += Path(__file__).with_name('adaptors.hpp').read_text()
    size, hooks = '0', ''
    if ref_count:
        owners = {r.owner for r in refs if isinstance(r, Lookup)} | {m.owner for m in members.values()}
        for owner in sorted(owners):
            support += f'template<> inline constexpr bool pycpp_detail::has_children<::{owner}> = true;\n'
        support += Path(__file__).with_name('references.hpp').read_text()
        if members:
            support += Path(__file__).with_name('members.hpp').read_text() + member_code(members)
        size = f'{ref_count} * sizeof(PyObject*)'
        hooks = (', pycpp_detail::ReferenceTypes::traverse, pycpp_detail::ReferenceTypes::clear, '
                 'pycpp_detail::ReferenceTypes::free')
    if VALUES:
        support += Path(__file__).with_name('values.hpp').read_text() + value_support()
    if VARIANTS:
        support += variant_support()
    cpp = support + '\n'.join(code) + """
static PyMethodDef pycpp_functions[] = {
    """ + ',\n    '.join(methods) + """
};
static int pycpp_register(PyObject* m) {
    try {
""" + '\n'.join(installs) + """
        return 0;
    } catch (...) { pycpp_detail::translate(); return -1; }
}
"""
    return stub, cpp + MODULE % (size, hooks)


MODULE = """
static PyModuleDef_Slot pycpp_exec[] = {
    {Py_mod_exec, reinterpret_cast<void*>(pycpp_register)},
    {0, nullptr}
};
static PyModuleDef pycpp_module = {
    PyModuleDef_HEAD_INIT, "_native", nullptr, %s, pycpp_functions, pycpp_exec%s
};
PyMODINIT_FUNC PyInit__native() { return PyModuleDef_Init(&pycpp_module); }
"""
