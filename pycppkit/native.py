"""Generate CPython functions, type slots and stubs from Clang cursors."""
from dataclasses import dataclass
import ast
import json
import keyword
import math
from pathlib import Path

from clang.cindex import AccessSpecifier as Access, CursorKind as K, RefQualifierKind, TokenKind, TypeKind

INTEGERS = {'char', 'int', 'long', 'long long', 'short', 'unsigned int', 'unsigned long',
            'unsigned long long', 'unsigned short', 'signed char', 'unsigned char'}
SCALARS = {**dict.fromkeys(INTEGERS, 'int'), 'void': 'None', 'float': 'float',
           'double': 'float', 'long double': 'float', 'bool': 'bool', 'std::string': 'str', 'pycpp::Int': 'int'}
OPERATORS = {'operator[]': '__getitem__', 'operator+': '__add__',
             'operator==': '__eq__', 'operator<': '__lt__'}


def reject(c, msg):
    p = c.location
    raise ValueError(f'{p.file}:{p.line}:{p.column}: {msg} ({c.displayname})')


def identifier(c):
    n = c.spelling
    if not n.isascii() or not n.isidentifier() or keyword.iskeyword(n) or n.startswith('_'):
        reject(c, 'expected a public Python name')
    return n


def value_type(t, c, *, key=False, nested=False):
    """Validate the full C++ value tree before generating a Python signature."""
    t = t.get_canonical()
    name = t.spelling.removeprefix('const ')
    if name in SCALARS and (name != 'void' or not nested):
        return name, SCALARS[name]
    tag = name.partition('<')[0]
    if key and tag in ('std::vector', 'std::deque', 'std::list', 'std::map', 'std::unordered_map',
                       'std::set', 'std::unordered_set'):
        reject(c, f'{name} would produce an unhashable Python key')

    def part(i, hashable=key):
        return value_type(t.get_template_argument_type(i), c, key=hashable, nested=True)[1]

    if tag in ('std::vector', 'std::deque', 'std::list'):
        return name, f'list[{part(0)}]'
    if tag in ('std::map', 'std::unordered_map'):
        return name, f'dict[{part(0, True)}, {part(1)}]'
    if tag in ('std::set', 'std::unordered_set'):
        return name, f'set[{part(0, True)}]'
    if tag in ('std::pair', 'std::tuple'):
        parts = ', '.join(part(i) for i in range(t.get_num_template_arguments()))
        return name, f'tuple[{parts or "()"}]'
    if tag == 'std::array':
        return name, f'tuple[{part(0)}, ...]'
    if tag == 'std::optional':
        return name, f'{part(0)} | None'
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


@dataclass
class Method:
    source: object
    name: str
    args: list
    result: str | Lookup | Member
    hint: str

    def stub(self, name=None):
        params = ''.join(f', {n}: {hint}' for n, _, hint in self.args)
        return f'    def {name or self.name}(self{params}, /) -> {self.hint}: ...'

    def unpack(self, items):
        # Avoid an out-of-line forwarding call on scalar indices in Apple Clang.
        return ', '.join(argument(kind, item) for (_, kind, _), item in zip(self.args, items))

    def wrapper(self):
        count = len(self.args)
        flag = ('METH_NOARGS', 'METH_O', 'METH_FASTCALL')[min(count, 2)]
        check = ''
        sig = 'PyObject* arg'
        items = ['arg'] if count else []
        if count > 1:
            sig = 'PyObject* const* args, Py_ssize_t n'
            check = f'if (n != {count}) detail::type_error("{self.name} expects {count} arguments");'
            items = [f'args[{i}]' for i in range(count)]
        if isinstance(self.result, Lookup) and self.name == self.result.name:
            body = f'return {self.result.cpp}::make(self, arg);'
        else:
            if any(isinstance(kind, Lookup) for _, kind, _ in self.args):
                # Finish every potentially re-entrant Python conversion before
                # looking up a pointer. __index__ could remove the target.
                args = []
                for i, ((_, kind, _), item) in enumerate(zip(self.args, items)):
                    if isinstance(kind, Lookup):
                        args.append(f'{kind.cpp}::resolve(self, {item})')
                    else:
                        check += f' auto v{i} = {argument(kind, item)};'
                        args.append(f'std::move(v{i})')
                params = ', '.join(args)
            else:
                params = self.unpack(items)
            expr = f'B::get(self).{self.source.spelling}({params})'
            if isinstance(self.result, Lookup):
                body = f'return {self.result.cpp}::from_pointer(self, {expr});'
            elif isinstance(self.result, Member):
                body = f'return detail::member_{self.result.index}(self, {expr});'
            else:
                body = expr + '; Py_RETURN_NONE;' if self.result == 'void' else output(self.source.result_type, expr)
        key = '(n ? args[0] : nullptr)' if count > 1 else ('arg' if count else '')
        fn = f'call_{self.name}'
        code = f"""static PyObject* {fn}(PyObject* self, {sig}) {{
    try {{ {check} {body} }}
    catch (...) {{ return detail::translate({key}); }}
}}"""
        entry = f'{{"{self.name}", reinterpret_cast<PyCFunction>({fn}), {flag}, nullptr}}'
        return code, entry


def describe(c, offset, members):
    name = identifier(c)
    if not c.is_definition():
        reject(c, 'expected a complete class')
    methods = {}
    ctors = {}
    lookups = lookup_types(c, offset)
    iterators = {}
    declared_ctor = False
    for m in c.get_children():
        if m.kind == K.CXX_BASE_SPECIFIER:
            reject(m, 'inheritance is unsupported')
        if m.kind == K.CONSTRUCTOR:
            declared_ctor = True
        if m.kind == K.DESTRUCTOR and (m.access_specifier != Access.PUBLIC or m.is_deleted_method()):
            reject(m, 'destructor must be public and usable')
        if m.kind in (K.CXX_ACCESS_SPEC_DECL, K.TYPE_ALIAS_DECL, K.TYPEDEF_DECL) or m.access_specifier != Access.PUBLIC:
            continue
        if m.kind == K.DESTRUCTOR:
            continue
        if m.kind == K.FIELD_DECL:
            reject(m, f'cannot export public data member {name}::{m.spelling} to Python. '
                      'Use private storage with public methods, or move the helper type to a '
                      'separate header included only by the public header')
        if m.kind not in (K.CXX_METHOD, K.CONSTRUCTOR):
            reject(m, 'expected an ordinary public method')
        if (m.is_deleted_method() or m.type.is_function_variadic() or
                (m.kind == K.CXX_METHOD and (m.is_static_method() or m.is_virtual_method()))):
            reject(m, 'expected a concrete non-variadic instance method')
        if m.type.get_ref_qualifier() == RefQualifierKind.RVALUE:
            reject(m, 'a Python instance cannot call an rvalue-only method')
        if m.spelling in ('begin', 'end'):
            if list(m.get_arguments()) or m.spelling in iterators:
                reject(m, 'expected a single pair of zero-argument begin/end methods')
            iterators[m.spelling] = m
            continue
        if m.kind == K.CONSTRUCTOR:
            n = '__init__'
        else:
            n = OPERATORS.get(m.spelling) or identifier(m)
        if n in methods:
            reject(m, 'overloads are unsupported')
        args = []
        for p in m.get_arguments():
            if any(t.spelling == '=' for t in p.get_tokens()):
                reject(p, 'class arguments cannot have defaults')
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
            elif n in ('__eq__', '__lt__', '__add__') and p.type.spelling in (name, 'const '+name+' &'):
                args.append((arg, name, 'object' if n == '__eq__' else repr(name)))
            else:
                args.append((arg, *convert(p.type, p)))
        ref = result_lookup(m, lookups, members)
        if ref or any(isinstance(t, Lookup) for _, t, _ in args):
            if n.startswith('_') or n in ('set', 'erase', 'size', 'str', 'repr', 'keys', 'values'):
                reject(m, 'references are only supported on ordinary instance methods')
        if n == '__init__':
            count = len(args)
            if count in ctors:
                reject(m, f'constructor overloads must have different argument counts '
                       f'({count} already declared on line {ctors[count].source.location.line})')
            ctors[count] = Method(m, n, args, 'void', 'None')
            continue
        if ref:
            result, hint = ref, ref.alias
        else:
            result, hint = ((name, repr(name)) if n == '__add__' and m.result_type.spelling == name
                            else convert(m.result_type, m))
        methods[n] = Method(m, n, args, result, hint)
    if declared_ctor and not ctors:
        reject(c, 'no accessible constructor. Put the constructor under public:')
    if iterators and (len(iterators) != 2 or
                      iterators['begin'].result_type != iterators['end'].result_type):
        reject(c, 'begin and end must return the same iterator type')
    if not ctors:
        ctors[0] = Method(c, '__init__', [], 'void', 'None')
    return name, ctors, methods, iterators, lookups


def constructor_body(name, ctors):
    def make(count):
        args = ctors[count].unpack([f'args[{i}]' for i in range(count)])
        return f"return B::make(type{', ' if args else ''}{args});"

    if len(ctors) == 1:
        count = next(iter(ctors))
        return f"""if (argc != {count} || keywords)
            detail::type_error("{name} expects {count} positional arguments");
        {make(count)}"""
    # Choose the signature before conversion. An iterable may be single-use.
    counts = sorted(ctors)
    cases = '\n'.join(f'        case {n}: {make(n)}' for n in counts)
    allowed = ', '.join(map(str, counts[:-1])) + ' or ' + str(counts[-1])
    return f"""if (keywords)
            detail::type_error("{name} accepts positional arguments only");
        switch (argc) {{
{cases}
        default: detail::type_error("{name} expects {allowed} positional arguments");
        }}"""


def render(c, names, refs, members):
    name, ctors, methods, iterators, lookups = describe(c, len(refs), members)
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
    for count in sorted(ctors):
        if len(ctors) > 1:
            stub.append('    @_overload')
        stub.append(ctors[count].stub())
    code = [f"""namespace {ns} {{
namespace detail = ::pycpp_detail;
using B = detail::Box<::{name}>;
static PyObject* construct(PyTypeObject* type, PyObject* const* args, Py_ssize_t argc, bool keywords) {{
    try {{
        {constructor_body(name, ctors)}
    }} catch (...) {{ return detail::translate(); }}
}}
static PyObject* create(PyTypeObject* type, PyObject* args, PyObject* kw) {{
    return construct(type, PySequence_Fast_ITEMS(args), PyTuple_GET_SIZE(args), kw && PyDict_Size(kw));
}}"""]
    table = []
    slots = {'Py_tp_new':'create', 'Py_tp_dealloc':'B::drop', 'Py_tp_methods':'methods'}
    special = {'__add__', '__eq__', '__lt__'}
    for n, method in methods.items():
        stub.append(method.stub())
        if n in special:
            exp = name if n == '__add__' else 'bool'
            if method.result != exp or [t for _, t, _ in method.args] != [name]:
                reject(method.source, 'operator requires a matching class operand and result')
            continue
        fn, entry = method.wrapper()
        code.append(fn)
        if n != '__getitem__':
            table.append(entry)
        if n in ('str', 'repr'):
            if method.args or method.hint != 'str':
                reject(method.source, f'{n}() must return std::string')
            slots['Py_tp_'+n] = 'slot_'+n
            stub.append(method.stub(f'__{n}__'))
            code.append(f'static PyObject* slot_{n}(PyObject* o) {{ return call_{n}(o, nullptr); }}')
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
        slots['Py_mp_subscript'] = 'call_'+get.name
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
        if (value) {{ {store} }} else {{ {delete} }}
        return 0;
    }} catch (...) {{ detail::translate(key); return -1; }}
}}""")
    elif '__getitem__' in methods:
        reject(get.source, 'operator[] needs a single argument and a return value')

    if '__add__' in methods:
        slots['Py_nb_add'] = 'add'
        code.append("""static PyObject* add(PyObject* a, PyObject* b) {
    if (Py_TYPE(a) != Py_TYPE(b)) Py_RETURN_NOTIMPLEMENTED;
    try { return B::make(Py_TYPE(a), B::get(a) + B::get(b)); }
    catch (...) { return detail::translate(); }
}""")
    if '__eq__' in methods or '__lt__' in methods:
        slots['Py_tp_richcompare'] = 'compare'
        code.append("""static PyObject* compare(PyObject* a, PyObject* b, int op) {
    if (Py_TYPE(a) != Py_TYPE(b)) Py_RETURN_NOTIMPLEMENTED;
    try {
        auto& x = B::get(a);
        auto& y = B::get(b);""")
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
        auto& data = B::get(self);
        auto first = data.begin();
        using V = typename std::iterator_traits<decltype(first)>::value_type;
        return detail::iterator(detail::to(std::vector<V>(first, data.end())));
    } catch (...) { return detail::translate(); }
}""")
    elif values and not values.args and values.result.startswith('std::vector<'):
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
    attach = lookups or any(isinstance(m.result, Member) for m in methods.values())
    publish = 'publish<true>' if attach else 'publish'
    installs.append(f'{ns}::B::{publish}(m, "{name}", {ns}::slots, {ns}::B::fast_new<{ns}::construct>)')
    types = [kind for method in (*ctors.values(), *methods.values())
             for kind in (method.result, *(arg[1] for arg in method.args)) if isinstance(kind, str)]
    return '\n'.join(stub)+'\n', '\n'.join(code)+'\n', installs, types


def literal(p):
    """Use Clang tokens for the C++ spelling and a literal-only Python signature."""
    tokens = [t.spelling for t in p.get_tokens() if t.kind != TokenKind.COMMENT]
    if '=' not in tokens:
        return None
    parts = tokens[tokens.index('=')+1:]
    spelling = ''.join(parts)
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


def function(c):
    """Build both the signature and a vectorcall wrapper from one public cursor."""
    name = identifier(c)
    params = list(c.get_arguments())
    count = len(params)
    names, hints, signature, values = [], [], [], []
    required = count
    types = []
    for i, p in enumerate(params):
        key = p.spelling
        if not key.isascii() or not key.isidentifier() or keyword.iskeyword(key):
            reject(p, 'expected a Python argument name')
        kind, hint = free_type(p.type, p)
        types.append(kind)
        names.append(key)
        default = literal(p)
        value = argument(kind, f'args[{i}]')
        if default:
            required = min(required, i)
            cpp, py = default
            value = f'(n > {i} && args[{i}] ? {value} : static_cast<{kind}>({cpp}))'
        hints.append(f'{key}: {hint}' + (f' = {py}' if default else ''))
        signature.append(key + (f'={py}' if default else ''))
        values.append(value)
    result, hint = free_type(c.result_type, c)
    stub = f"def {name}({', '.join(hints)}) -> {hint}: ..."
    doc = json.dumps(name + '($module, /' + ''.join(', ' + s for s in signature) + ')\n--\n\n')
    fn = 'pycpp_free_' + name
    expr = f"(::{name})({', '.join(values)})"
    body = expr + '; Py_RETURN_NONE;' if result == 'void' else output(c.result_type, expr)
    flags = 'METH_NOARGS'
    args = 'PyObject*'
    setup = ''
    if count:
        flags = 'METH_FASTCALL | METH_KEYWORDS'
        args = 'PyObject* const* args, Py_ssize_t n, PyObject* kw'
        check = f'n != {count}' if required == count else f'n < {required} || n > {count}'
        keys = ', '.join(map(json.dumps, names))
        setup = f"""
        PyObject* ordered[{count}];
        if (kw) {{
            static constexpr const char* keys[] = {{{keys}}};
            detail::keywords("{name}", args, n, kw, keys, {count}, {required}, ordered);
            args = ordered;
            n = {count};
        }} else if ({check}) {{
            detail::type_error("{name}() received the wrong number of arguments");
        }}"""
    code = f"""static PyObject* {fn}(PyObject*, {args}) {{
    namespace detail = ::pycpp_detail;
    try {{{setup}
        {body}
    }} catch (...) {{ return detail::translate(); }}
}}
"""
    entry = f'{{"{name}", reinterpret_cast<PyCFunction>({fn}), {flags}, {doc}}}'
    return stub, code, entry, [*types, result]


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
    if any('std::vector<' in t for t in used):
        support += Path(__file__).with_name('bulk.hpp').read_text()
    extra = ('map', 'unordered_map', 'set', 'unordered_set', 'tuple', 'array',
             'optional', 'complex', 'list', 'deque')
    if any(f'std::{tag}<' in t for t in used for tag in extra):
        support += Path(__file__).with_name('containers.hpp').read_text()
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
