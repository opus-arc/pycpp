"""Generate CPython functions, type slots and stubs from Clang cursors."""
from dataclasses import dataclass
from functools import cached_property
import ast
import json
import keyword
import math
import re
from pathlib import Path

from clang.cindex import (AccessSpecifier as Access, BinaryOperator, Cursor, CursorKind as K, ExceptionSpecificationKind,
                          RefQualifierKind, TokenKind, TypeKind, conf)

INTEGERS = {'char', 'int', 'long', 'long long', 'short', 'unsigned int', 'unsigned long',
            'unsigned long long', 'unsigned short', 'signed char', 'unsigned char'}
SCALARS = {**dict.fromkeys(INTEGERS, 'int'), 'void': 'None', 'float': 'float',
           'double': 'float', 'long double': 'float', '_Float16': 'float',
           'bool': 'bool', 'std::string': 'str', 'pycpp::Int': 'int'}
OPERATORS = {'operator()': '__call__', 'operator[]': '__getitem__', 'operator+': '__add__',
             'operator==': '__eq__', 'operator<': '__lt__', 'operator-': '__sub__',
             'operator*':'__mul__', 'operator/':'__truediv__', 'operator<=':'__le__',
             'operator>=':'__ge__', 'operator>':'__gt__', 'operator!=':'__ne__'}
ARITHMETIC = {'__add__':('add','+'), '__sub__':('subtract','-'),
              '__mul__':('multiply','*'), '__truediv__':('true_divide','/')}
BINARY = set(OPERATORS.values()) - {'__getitem__','__call__'}
INPLACE = {'__i'+op[2:]: ('inplace_'+slot, symbol+'=')
           for op, (slot, symbol) in ARITHMETIC.items()}
OPERATORS.update({'operator'+symbol: op for op, (_, symbol) in INPLACE.items()})
UNARY = {'__neg__': ('negative', '-'), '__pos__': ('positive', '+')}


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
BUFFER_ELEMENTS = INTEGERS | {'float', 'double', '_Float16', 'std::byte',
                              'std::complex<float>', 'std::complex<double>'}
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
        return name, python_name(name)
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
    if family == 'span':
        value = t.get_template_argument_type(0)
        base = value.get_canonical().spelling.removeprefix('const ')
        if (nested or c.kind != K.PARM_DECL or c.semantic_parent.kind == K.CONSTRUCTOR
                or base not in BUFFER_ELEMENTS | {'__bf16'}):
            reject(c, 'use std::span<const T> or std::span<T> for numeric inputs and std::vector<T> for owned data')
        if value.is_const_qualified() and base in SCALARS and base != '_Float16':
            return name, f'list[{SCALARS[base]}] | _Buffer'
        return name, '_Buffer'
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


def callback_signature(p, result, parameters, *, write_last=False):
    if p.semantic_parent.type.get_canonical().get_exception_specification_kind() != ExceptionSpecificationKind.NONE:
        reject(p, 'Python callback errors cannot propagate through noexcept')
    if result and result.kind in (TypeKind.LVALUEREFERENCE, TypeKind.RVALUEREFERENCE):
        reject(p, 'callbacks must return a value or void')
    if result is None or result.kind == TypeKind.VOID:
        ret, hint = 'void', 'None'
    else:
        ret, hint = value_type(result, p, nested=True)
    args, hints = [], []
    for t, ref in parameters:
        kind, annotation = value_type(t, p, nested=True)
        args.append(f'const {kind} &' if ref else kind)
        hints.append(annotation)
    if write_last:
        args[-1] = args[-1].removeprefix('const ')
    kind = f'{ret} (*)({", ".join(args)})'
    CALLBACKS[kind] = f'{ret} ({", ".join(args)})'
    CALLBACK_HINTS[kind] = (hints, hint)
    return kind, f'_Callable[[{", ".join(hints)}], {hint}]'


def numeric_vector(t):
    t = t.get_canonical()
    return (t.spelling.removeprefix('const ').partition('<')[0] == 'std::vector'
            and t.get_template_argument_type(0).get_canonical().spelling in FLOATS | INTEGERS)


def callback_type(fn, p):
    parent = p.semantic_parent
    if parent.kind not in (K.FUNCTION_DECL, K.CXX_METHOD, K.FUNCTION_TEMPLATE) or fn.is_function_variadic():
        reject(p, 'callbacks require a synchronous function or method and a non-variadic signature')
    if fn.get_exception_specification_kind() != ExceptionSpecificationKind.NONE:
        reject(p, 'Python callback errors cannot propagate through noexcept')
    parameters = []
    write_last = False
    types = list(fn.argument_types())
    for i, t in enumerate(types):
        ref = t.kind == TypeKind.LVALUEREFERENCE
        if ref:
            t = t.get_pointee()
            if not t.is_const_qualified():
                if (i+1 != len(types) or fn.get_result().kind != TypeKind.VOID
                        or t.is_volatile_qualified() or not numeric_vector(t)):
                    reject(p, 'only void callbacks may end in a writable numeric vector reference')
                write_last = True
        if t.kind == TypeKind.RVALUEREFERENCE:
            reject(p, 'callback parameters must be values or const references')
        parameters.append((t, ref))
    return callback_signature(p, fn.get_result(), parameters, write_last=write_last)


def call_target(call):
    callee = next(call.get_children(), None)
    return callee.referenced if callee else None


def call_sites(node, local=None):
    """Keep expression parents. libclang's semantic parent omits assignments."""
    for child in node.get_children():
        if child.kind == K.CALL_EXPR:
            yield child, node, local
        if child.kind == K.LAMBDA_EXPR:
            yield from call_sites(child, node if node.kind == K.VAR_DECL else child)
        else:
            yield from call_sites(child, local)


def projected_result(call, member):
    # Clang leaves f(xs).field dependent. Only accept a field declared on
    # one unambiguous exported record among the argument element types.
    tokens = [t.spelling for t in member.get_tokens() if t.kind != TokenKind.COMMENT]
    if len(tokens) < 2 or tokens[-2] != '.':
        return None
    candidates = {}
    for arg in call.get_arguments():
        t = arg.type.get_canonical()
        if t.spelling.removeprefix('const ').startswith('std::vector<'):
            t = t.get_template_argument_type(0).get_canonical()
        name = t.spelling.removeprefix('const ')
        if name in VALUES and any(field.kind == K.FIELD_DECL and field.spelling == tokens[-1]
                                  for field in t.get_declaration().get_children()):
            candidates[name] = t.get_declaration().type
    if len(candidates) == 1:
        return next(iter(candidates.values()))


def callback_calls(p, seen, method=None):
    """Follow forwarding between templates and calls returned by a local lambda."""
    if p in seen:
        return
    seen.add(p)
    method = method or p.semantic_parent
    for call, parent, local in call_sites(method):
        if call.referenced == p:
            if parent.kind in (K.TYPE_ALIAS_DECL, K.TYPEDEF_DECL):
                continue  # unevaluated decltype
            result = None
            if parent.kind == K.VAR_DECL:
                result = parent.type
            elif parent.kind == K.BINARY_OPERATOR and parent.binary_operator == BinaryOperator.Assign:
                lhs, rhs = parent.get_children()
                if rhs == call:
                    result = lhs.type
            elif parent.kind == K.MEMBER_REF_EXPR:
                result = projected_result(call, parent)
            elif parent.kind == K.RETURN_STMT and local is None:
                result = method.result_type
            elif parent.kind == K.RETURN_STMT and local.kind == K.VAR_DECL:
                # A generic lambda returning f(x) forwards both the argument
                # and the result type from each concrete use of the lambda.
                params = [a for a in local.walk_preorder() if a.kind == K.PARM_DECL]
                args = list(call.get_arguments())
                if (params and any('type-parameter-' in shape(a.type) for a in args)
                        and [a.referenced for a in args] == params):
                    yield from callback_calls(local, seen, method)
                    continue
                # Only the result flows through the lambda. Its own arguments
                # need not be the arguments passed on to the callback.
                for _, known, _ in callback_calls(local, seen, method):
                    if known:
                        yield call, known, False
            standalone = parent.kind == K.COMPOUND_STMT or (
                parent.kind == K.IF_STMT and list(parent.get_children())[-1] == call)
            yield call, result, standalone
            continue
        # Clang represents a dependent call like apply<mode>(f, x) by an
        # overload set. Resolve the declaration, never a spelling alone.
        ref = call_target(call)
        if not ref or ref.kind != K.OVERLOADED_DECL_REF:
            continue
        # The raw libclang accessor omits the cursor's translation unit.
        # Follow the actual declaration even when it belongs to another class.
        count = conf.lib.clang_getNumOverloadedDecls(ref)
        if count == 1:
            target = Cursor.from_result(conf.lib.clang_getOverloadedDecl(ref, 0), ref)
        else:
            # Resolve a forwarding overload by its explicit enum arguments.
            keys = [a.type.get_canonical() for a in next(call.get_children()).get_children()
                    if a.kind == K.DECL_REF_EXPR and a.type.get_canonical().kind == TypeKind.ENUM]
            if not keys or ref.location.is_in_system_header:
                continue
            targets = [Cursor.from_result(conf.lib.clang_getOverloadedDecl(ref, i), ref)
                       for i in range(count)]
            candidates = [t for t in targets if t and t.kind == K.FUNCTION_TEMPLATE and
                          [a.type.get_canonical() for a in t.get_children()
                           if a.kind == K.TEMPLATE_NON_TYPE_PARAMETER] == keys]
            if len(candidates) != 1:
                continue
            target = candidates[0]
        if not target or target.kind != K.FUNCTION_TEMPLATE or target.location.is_in_system_header:
            continue
        params = (q for q in target.get_children() if q.kind == K.PARM_DECL)
        for arg, param in zip(call.get_arguments(), params):
            if param.type.kind != TypeKind.RVALUEREFERENCE:
                continue
            if arg.kind == K.CALL_EXPR:
                wrapper = call_target(arg)
                if not wrapper or wrapper.spelling not in ('forward', 'move'):
                    continue
                arg = next(iter(arg.get_arguments()), None)
            if arg and arg.referenced == p:
                yield from callback_calls(param, seen)


def shape(t):
    if t.kind == TypeKind.LVALUEREFERENCE:
        t = t.get_pointee()
    return t.get_canonical().spelling.removeprefix('const ')


def forwarded_callback(p):
    """Collect independent instantiations of a single generic callable."""
    groups = {}
    for site in CALL_SITES[p] if p in CALL_SITES else callback_calls(p, set()):
        args = tuple(shape(a.type) for a in site[0].get_arguments())
        groups.setdefault(args, []).append(site)
    if not groups:
        reject(p, 'expected a call signature for the forwarded callback')
    signatures = [infer_callback(p, args, sites) for args, sites in groups.items()]
    if len(signatures) == 1:
        return signatures[0]
    kinds = tuple(kind for kind, _ in signatures)
    key = ', '.join(kinds)
    if key not in CALLBACK_SETS:
        CALLBACK_SETS[key] = (f'_Callback{len(CALLBACK_SETS)}', kinds)
    return key, repr(CALLBACK_SETS[key][0])


def infer_callback(p, args, sites):
    method = p.semantic_parent
    calls = [call for call, _, _ in sites]
    results = {shape(t): t.get_canonical() for _, t, _ in sites if t and shape(t) not in ('auto','<dependent type>')}
    # Prefer an explicit function pointer alias whose parameters match all uses.
    aliases = {}
    for child in method.semantic_parent.get_children():
        if child.kind not in (K.TYPE_ALIAS_DECL, K.TYPEDEF_DECL):
            continue
        t = child.type.get_canonical()
        if t.kind != TypeKind.POINTER:
            continue
        fn = t.get_pointee()
        if (fn.kind == TypeKind.FUNCTIONPROTO and tuple(map(shape, fn.argument_types())) == args
                and (not results or set(results) == {shape(fn.get_result())})):
            aliases[fn.spelling] = fn
    if len(aliases) == 1:
        return callback_type(next(iter(aliases.values())), p)
    # A standalone fn(const vector&, vector&) is an output callback. Do not
    # infer mutability from a non-const argument to a value-producing call.
    optional = (len(results) == 1 and next(iter(results)).startswith('std::optional<')
                and any(standalone for _, _, standalone in sites))
    if not aliases and len(args)==2 and (optional or all(standalone for _, _, standalone in sites)):
        for call in calls:
            src, dst = call.get_arguments()
            if (not numeric_vector(src.type) or not src.type.is_const_qualified()
                    or not numeric_vector(dst.type) or dst.type.is_const_qualified()
                    or dst.type.is_volatile_qualified() or dst.kind != K.DECL_REF_EXPR):
                break
        else:
            result = next(iter(results.values())) if optional else None
            return callback_signature(p, result, [(src.type, True), (dst.type, True)], write_last=True)
    # No implicit guess from a method's name or a template parameter's spelling.
    if aliases or len(results) != 1 or next(iter(results)) not in FLOATS | INTEGERS | {'bool'} | VALUES.keys():
        reject(p, 'cannot infer callback result. Declare a matching function pointer alias in the class')
    parameters = [(a.type.get_canonical(), a.type.get_canonical().kind == TypeKind.RECORD)
                  for a in calls[0].get_arguments()]
    return callback_signature(p, next(iter(results.values())), parameters)


def convert(t, c):
    if c.kind == K.PARM_DECL:
        canonical = t.get_canonical()
        if canonical.kind == TypeKind.POINTER and canonical.get_pointee().kind == TypeKind.FUNCTIONPROTO:
            return callback_type(canonical.get_pointee(), c)
    if c.kind in (K.FUNCTION_DECL, K.CXX_METHOD, K.FUNCTION_TEMPLATE) and any(
            a.kind == K.ANNOTATE_ATTR and a.spelling == 'pycpp:buffer' for a in c.get_children()):
        result = t.get_canonical()
        name = result.spelling
        elem = result.get_template_argument_type(0).spelling
        if elem not in BUFFER_ELEMENTS or name.replace('> >', '>>') != f'std::vector<{elem}>':
            reject(c, 'pycpp:buffer requires a numeric std::vector<T> returned by value')
        return name, 'memoryview'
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


def argument(kind, item, index=0):
    if kind in CALLBACK_SETS:
        return f'detail::CallbackSet<{index}, {kind}>({item})'
    if kind in CALLBACKS:
        return f'detail::Callback<{kind}, {index}>({item}).get()'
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
SCOPED = {}
CALL_SITES = {}


def python_name(name):
    return f'_CallbackValue{VALUES[name][0]}' if name in SCOPED else name.replace('::', '.')


VARIANTS = {}
CALLBACKS = {}
CALLBACK_HINTS = {}
CALLBACK_SETS = {}
NATIVE_TARGETS = []


def discover_values(declarations, refs):
    VALUES.clear()
    SCOPED.clear()
    CALL_SITES.clear()
    VARIANTS.clear()
    CALLBACKS.clear()
    CALLBACK_HINTS.clear()
    CALLBACK_SETS.clear()
    NATIVE_TARGETS.clear()
    def register(c):
        if not c.is_definition():
            return
        if c.kind in (K.CLASS_DECL, K.STRUCT_DECL):
            for e in c.get_children():
                if e.kind in (K.ENUM_DECL, K.STRUCT_DECL) and e.access_specifier == Access.PUBLIC:
                    register(e)
        enum = c.kind == K.ENUM_DECL and c.is_scoped_enum()
        if c.kind != K.STRUCT_DECL and not enum:
            return
        if not enum and any(m.kind == K.FIELD_DECL and (m.access_specifier != Access.PUBLIC
                or m.type.get_canonical().kind in (TypeKind.POINTER, TypeKind.LVALUEREFERENCE,
                                                  TypeKind.RVALUEREFERENCE)) for m in c.get_children()):
            return
        name = c.type.get_canonical().spelling
        VALUES[name] = (len(refs), enum)
        refs.append(name)

    for c in declarations:
        if c.kind in (K.CLASS_DECL, K.STRUCT_DECL, K.ENUM_DECL):
            register(c)
    # A non-exported handle used as both vector element and callback result
    # borrows storage from the caller. Never expose its constructor or owner.
    for c in declarations:
        if c.kind not in (K.CLASS_DECL, K.STRUCT_DECL):
            continue
        for m in c.get_children():
            if m.kind != K.FUNCTION_TEMPLATE or m.access_specifier != Access.PUBLIC:
                continue
            for p in m.get_children():
                if p.kind != K.PARM_DECL or p.type.kind != TypeKind.RVALUEREFERENCE:
                    continue
                CALL_SITES[p] = list(callback_calls(p, set()))
                for call, result, _ in CALL_SITES[p]:
                    if not result or result.get_canonical().kind != TypeKind.RECORD:
                        continue
                    name = shape(result)
                    args = list(call.get_arguments())
                    if name in VALUES or len(args) != 1 or shape(args[0].type) != f'std::vector<{name}>':
                        continue
                    decl = result.get_canonical().get_declaration().get_definition()
                    if (not decl or decl.kind != K.CLASS_DECL or decl.location.is_in_system_header
                            or decl.semantic_parent.kind != K.NAMESPACE):
                        continue
                    SCOPED[name] = decl
                    VALUES[name] = (len(refs), False)
                    refs.append(name)


def value_support():
    code = ['namespace pycpp_detail {']
    for name, (slot, enum) in VALUES.items():
        base = 'EnumValue' if enum else 'RecordValue'
        if name in SCOPED:
            code.append(f'template<> struct CallbackLifetime<::{name}> : HandleScope<::{name}> {{}};')
            base = 'HandleValue'
        code.append(f'template<> struct Container<::{name}> : {base}<::{name}, {slot}> {{}};')
    return '\n'.join(code) + '\n}\n'


def enumeration(c, owner=None):
    name = identifier(c)
    qualified = c.type.get_canonical().spelling
    if qualified not in VALUES:
        reject(c, 'use a complete scoped enum class')
    slot = VALUES[qualified][0]
    stub = [f'class {name}(_Enum):']
    fn = f'pycpp_enum_{slot}'
    code = [f'static int {fn}(PyObject* m) {{', '    using namespace pycpp_detail;',
            '    Owned values(PyDict_New());']
    for item in c.get_children():
        if item.kind != K.ENUM_CONSTANT_DECL:
            continue
        key = identifier(item)
        stub.append(f'    {key} = {item.enum_value}')
        code.append(f'    {{ Owned v(to(static_cast<std::underlying_type_t<::{qualified}>>(::{qualified}::{key})));'
                    f' if (PyDict_SetItemString(values.p, "{key}", v.p) < 0) return -1; }}')
    if len(stub)==1:
        stub.append('    ...')
    parent = f', "{owner}"' if owner else ''
    code.append(f'    return publish_enum(m, "{name}", {slot}, values.p{parent});\n}}')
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
    if hint.startswith("'_Callback"):
        return f'PyCallable_Check({item})'
    check = {'int':'PyLong_Check', 'str':'PyUnicode_Check', 'float':'PyFloat_Check',
             'bool':'PyBool_Check', 'list':'PyList_Check', '_List':'PyList_Check',
             'dict':'PyDict_Check', 'tuple':'PyTuple_Check', 'set':'PyAnySet_Check',
             '_Buffer':'detail::span_input', 'complex':'PyComplex_Check',
             '_Callable':'PyCallable_Check'}.get(base)
    value = base.replace('.', '::')
    if base.startswith('_CallbackValue'):
        value = next((n for n in SCOPED if python_name(n) == base), value)
    if value in VALUES:
        return f'(reinterpret_cast<PyObject*>(Py_TYPE({item})) == detail::ValueScope::type({VALUES[value][0]}))'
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
    # An enum default has separate C++, stub and literal-only text spellings.
    tokens.extend(arg + ('=' + d[-1] if d else '') for (arg, _, _), d in zip(m.args, m.defaults))
    if m.trailing_required:
        tokens.insert(len(receiver) + m.trailing_required[0], '*')
    return json.dumps(name + '(' + ', '.join(tokens) + ')\n--\n\n')


def invocation(m, items, owner, constructor):
    params, prefix = [], []
    borrowed = any(isinstance(kind, Lookup) for _, kind, _ in m.args)
    deferred = [i for i, d in enumerate(m.defaults) if d and d[0] is None]
    if deferred and borrowed:
        reject(m.source, 'computed defaults cannot be combined with borrowed handles')
    for i, ((_, kind, _), d, item) in enumerate(zip(m.args, m.defaults, items)):
        if isinstance(kind, Lookup):
            params.append(f'{kind.cpp}::resolve(self, {item})')
            continue
        if kind.startswith('std::span<'):
            # Keep the buffer export (or converted storage) through the call,
            # including all conversions before checking borrowed node keys.
            if d:
                reject(m.source, 'span inputs require an explicit argument')
            prefix.append(f'detail::SpanInput<{kind}> input{i}({item});')
            params.append(f'input{i}.get()')
            continue
        value = argument(kind, item, i)
        if d and d[0] is not None:
            value = f'({item} ? {value} : static_cast<{kind}>({d[0]}))'
        if borrowed and kind not in CALLBACKS and kind not in CALLBACK_SETS:
            prefix.append(f'auto v{i} = {value};')
            value = f'std::move(v{i})'
        params.append(value)
    def emit_call(target, count):
        # Only C++ can evaluate a private or template-dependent default.
        # Omit the suffix inside the selected specialization, once per call.
        def invoke(end):
            args = params[:end]
            if constructor:
                if m.aggregate:
                    args = [f'::{owner}{{{", ".join(args)}}}']
                return 'return B::make(type' + ''.join(', '+v for v in args) + ');'
            return call_result(m, f'{target}({", ".join(args)})')

        for index in deferred:
            prefix.append(f'if (!{items[index]}) {{')
            later = ' || '.join(items[index+1:count])
            if later:
                arg = m.args[index][0]
                prefix.append(f'if ({later}) detail::type_error("{m.name}() pass {arg} explicitly before later arguments");')
            prefix.extend((invoke(index), '}'))
        prefix.append(invoke(count))

    if constructor:
        emit_call(None, len(params))
        return ' '.join(prefix)
    if isinstance(m.result, Lookup) and m.name == m.result.name:
        return f'return {m.result.cpp}::make(self, {items[0]});'
    target = '::' if not owner else f'::{owner}::' if m.static else 'B::get(self).'
    if not owner and hidden_friend(m.source):
        target = ''  # Unqualified call for C++ argument-dependent lookup.
    if m.source.kind == K.FUNCTION_TEMPLATE:
        # Choose a specialization once. Only the selected branch converts the
        # ordinary arguments, and Clang deduces all trailing callable types.
        selectors = m.template.choices
        count = len(params) - len(selectors)

        def specialize(selected):
            index = len(selected)
            if index == len(selectors):
                emit_call(f'{target}{m.source.spelling}<{", ".join(selected)}>', count)
                return
            prefix.append(f'switch ({params[count + index]}) {{')
            for value in selectors[index]:
                prefix.append(f'case {value}: {{')
                specialize([*selected, value])
                prefix.append('}')
            prefix.append('default: detail::type_error("invalid enum template argument"); }')

        specialize([])
        return ' '.join(prefix)
    emit_call(f'{target}{m.source.spelling}', len(params))
    return ' '.join(prefix)


def call_result(m, expr):
    if isinstance(m.result, Lookup):
        return f'return {m.result.cpp}::from_pointer(self, {expr});'
    if isinstance(m.result, Member):
        return f'return detail::member_{m.result.index}(self, {expr});'
    if m.hint == 'memoryview':
        return f'return detail::vector_buffer({expr});'
    return expr+'; Py_RETURN_NONE;' if m.result == 'void' else output(m.source.result_type, expr)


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
        required = first.required
        missing = ''.join(f' || !values[{i}]' for i in first.trailing_required)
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
            if (!detail::bind(args, n, kw, {kw_dict}, keys, {count}, {required}, values){missing})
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
    start.append('int chosen = -1, best = -1;')
    cases = []
    # Shared parameters cannot distinguish candidates. Let the selected
    # converter accept the full input domain (e.g. int for double, buffers).
    shared = {j for j, args in enumerate(zip(*(m.args for m in group)))
              if len({(n, hint) for n, _, hint in args}) == 1}
    for i, m in enumerate(group):
        count = len(m.args)
        required = m.required
        extra = ''.join(f' && a{i}[{j}]' for j in m.trailing_required)
        rank = sum(d is None for d in m.defaults[-len(m.template.choices):]) if m.template and m.template.choices else 0
        items = [f'a{i}[{j}]' for j in range(count)]
        keys = ', '.join(json.dumps(a[0]) for a in m.args) or 'nullptr'
        guard = ' && '.join(f'(!{items[j]} || {matches_hint(hint,items[j])})'
                           for j, (_, _, hint) in enumerate(m.args) if j not in shared) or 'true'
        start.append(f'''PyObject* a{i}[{max(1,count)}];
        static constexpr const char* keys{i}[] = {{{keys}}};
        if (detail::bind(args,n,kw,{kw_dict},keys{i},{count},{required},a{i}){extra}) {{
            ++matches; only = {i};
            if ({guard}) {{
                if ({rank} > best) {{ best = {rank}; chosen = {i}; }}
                else if ({rank} == best) chosen = -2;
            }}
        }}''')
        cases.append(f'case {i}: {{ {invocation(m,items,owner,constructor)} }}')
    start.insert(0, 'int matches = 0, only = -1;')
    start.extend(['switch (matches == 1 ? only : chosen) {', *cases,
                  f'default: detail::type_error("{label}() ambiguous or no matching overload");', '}'])
    return '\n        '.join(start)


def binding_namespace(name):
    return f'pycpp_nested_{VALUES[name][0]}' if '::' in name else 'pycpp_bind_' + name


def hidden_friend(c):
    return c.kind == K.FUNCTION_DECL and c.lexical_parent.kind in (K.STRUCT_DECL, K.CLASS_DECL)


def wrapper(owner, group):
    first = group[0]
    n = first.name
    fn = ('call_' if owner else 'pycpp_free_') + n
    if not owner or first.static:
        wrapper_name = f'{binding_namespace(owner)}::{fn}' if owner else fn
        target = f'::{owner}::{n}' if owner else f'::{n}'
        for item in group:
            if item.source.kind != K.FUNCTION_TEMPLATE and not hidden_friend(item.source):
                NATIVE_TARGETS.append((item.source, wrapper_name, target))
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
class MethodTemplate:
    params: list
    choices: list
    callbacks: set


@dataclass
class Method:
    source: object
    name: str
    args: list
    result: str | Lookup | Member
    hint: str
    static: bool = False
    aggregate: bool = False
    template: MethodTemplate | None = None

    @cached_property
    def defaults(self):
        if self.template:
            return [literal(p) for p in self.template.params]
        if self.aggregate or self.source.kind not in (K.CONSTRUCTOR, K.FUNCTION_DECL, K.CXX_METHOD):
            return [None]*len(self.args)
        return [literal(p) for p in self.source.get_arguments()]

    @property
    def required(self):
        return next((i for i, d in enumerate(self.defaults) if d is not None), len(self.defaults))

    @property
    def trailing_required(self):
        return [i for i, d in enumerate(self.defaults) if i >= self.required and d is None]

    def handle_call(self):
        return (self.source.kind==K.CXX_METHOD and not self.static and len(self.args)==1
                and self.args[0][1]=='pycpp::Int' and not any(self.defaults))

    def stub(self, name=None, free=False):
        receiver = [] if free or self.static else ['self']
        params = [n+': '+hint + (' = '+default[1] if default else '')
                  for (n, _, hint), default in zip(self.args, self.defaults)]
        if self.trailing_required:
            params.insert(self.trailing_required[0], '*')
        special = self.handle_call() or ((name or self.name).startswith('__') and (name or self.name) not in ('__init__','__call__'))
        args = (receiver + params + ['/'] if special else receiver + (['/'] if receiver else []) + params)
        return ('' if free else '    ') + f'def {name or self.name}({", ".join(args)}) -> {self.hint}: ...'

    def unpack(self, items):
        return ', '.join(argument(kind, item, i) for i, ((_, kind, _), item) in enumerate(zip(self.args, items)))


def template_parameters(m):
    """Expose scoped enum selectors and deduce forwarded callables."""
    children = list(m.get_children())
    params = [p for p in children if p.kind == K.PARM_DECL]
    options = [p for p in children if p.kind in (K.TEMPLATE_TYPE_PARAMETER,
               K.TEMPLATE_NON_TYPE_PARAMETER, K.TEMPLATE_TEMPLATE_PARAMETER)]
    if not m.is_static_method() or not options:
        reject(m, 'expected a static method template')
    callbacks, choices, selectors = set(), [], []
    for option in options:
        t = option.type.get_canonical()
        if option.kind == K.TEMPLATE_TYPE_PARAMETER:
            matches = [p for p in params if p.type.kind == TypeKind.RVALUEREFERENCE
                       and p.type.get_pointee().get_canonical() == t]
            if len(matches) != 1:
                reject(m, 'expected a single deducible forwarding reference for each callback')
            callbacks.add(matches[0])
            continue
        if (callbacks or option.kind != K.TEMPLATE_NON_TYPE_PARAMETER or t.kind != TypeKind.ENUM
                or t.spelling not in VALUES):
            reject(m, 'expected scoped enum selectors before callable types')
        decl = t.get_declaration().get_definition()
        keys = {e.enum_value: identifier(e) for e in decl.get_children() if e.kind == K.ENUM_CONSTANT_DECL}
        if not keys:
            reject(option, 'expected at least one enum value')
        choices.append(tuple(f'::{t.spelling}::{key}' for key in keys.values()))
        selectors.append(option)
    return MethodTemplate([*params, *selectors], choices, callbacks)


def friend_method(node, name, friends):
    fn = next((f for f in node.get_children() if f.kind == K.FUNCTION_DECL), None)
    if not fn or fn.is_deleted_method() or fn.type.is_function_variadic():
        reject(node, 'expected a concrete friend function')
    params = list(fn.get_arguments())
    operands = [p.type.get_canonical().spelling in (name, 'const '+name+' &') for p in params]
    if fn.spelling not in OPERATORS:
        if not fn.is_definition() or not any(operands):
            reject(fn, 'expected an inline friend taking its enclosing type')
        friends[fn.get_usr()] = fn
        return None
    op = OPERATORS[fn.spelling]
    if len(params)==1 and fn.spelling in ('operator-', 'operator+'):
        op = '__neg__' if fn.spelling=='operator-' else '__pos__'
    if (not all(operands) or not (op in BINARY and len(params)==2 or op in UNARY)
            or fn.result_type.get_canonical().spelling != (name if op in ARITHMETIC or op in UNARY else 'bool')):
        reject(fn, 'friend operator requires matching class operands and result')
    hint = repr(python_name(name))
    args = [] if op in UNARY else [('other', name, 'object' if op=='__eq__' else hint)]
    if op in ARITHMETIC or op in UNARY:
        return Method(fn, op, args, name, hint)
    return Method(fn, op, args, 'bool', 'bool')


def describe(c, offset, members, friends):
    identifier(c)
    name = c.type.get_canonical().spelling
    if not c.is_definition():
        reject(c, 'expected a complete class')
    methods, ctors, fields = {}, [], []
    scoped = name in SCOPED
    lookups = {} if scoped else lookup_types(c, offset)
    mixed = {}
    iterators = {}
    declared_ctor = False
    aggregate = c.kind == K.STRUCT_DECL
    for m in c.get_children():
        if scoped:
            if m.access_specifier != Access.PUBLIC:
                continue
            if m.kind == K.FRIEND_DECL:
                fn = next((f for f in m.get_children() if f.kind == K.FUNCTION_DECL), None)
                if not fn:
                    continue
                op = OPERATORS.get(fn.spelling)
                kinds = [shape(p.type) for p in fn.get_arguments()]
                if op in BINARY and len(kinds) == 2 and 'double' in kinds:
                    if name in kinds:
                        mixed.setdefault(op, set()).add(kinds.index('double'))
                    continue
                if not op and (fn.result_type.get_canonical().spelling != name
                               or not all(t in (name, 'double') for t in kinds)):
                    continue
            elif m.kind == K.CXX_METHOD and OPERATORS.get(m.spelling) in INPLACE:
                if [shape(a.type) for a in m.get_arguments()] == ['double']:
                    mixed[OPERATORS[m.spelling]] = {1}
                    continue
            elif not (m.kind == K.CXX_METHOD and m.is_const_method() and not list(m.get_arguments())
                      and m.result_type.get_canonical().spelling in FLOATS | INTEGERS | {'bool'}):
                continue
        if m.kind == K.CXX_BASE_SPECIFIER:
            reject(m, 'inheritance is unsupported')
        if m.kind == K.CONSTRUCTOR:
            declared_ctor = True
        if m.kind == K.FIELD_DECL and m.access_specifier != Access.PUBLIC:
            aggregate = False
        if m.kind == K.DESTRUCTOR and (m.access_specifier != Access.PUBLIC or m.is_deleted_method()):
            reject(m, 'destructor must be public and usable')
        if m.kind in (K.ENUM_DECL, K.STRUCT_DECL) and m.type.get_canonical().spelling in VALUES:
            continue
        if m.kind in (K.CXX_ACCESS_SPEC_DECL, K.TYPE_ALIAS_DECL, K.TYPEDEF_DECL) or m.access_specifier != Access.PUBLIC:
            continue
        if m.kind == K.DESTRUCTOR:
            continue
        if m.kind == K.FRIEND_DECL:
            friend = friend_method(m, name, friends)
            if friend:
                if friend.name in methods:
                    reject(m, 'cannot overload a protocol')
                methods[friend.name] = [friend]
            continue
        if m.kind in (K.FIELD_DECL,K.VAR_DECL):
            field = identifier(m)
            t = m.type.get_canonical()
            if t.kind in (TypeKind.POINTER,TypeKind.LVALUEREFERENCE,TypeKind.RVALUEREFERENCE) or t.is_volatile_qualified():
                reject(m, f'cannot expose public data member {name}::{field} with borrowed or volatile storage. '
                          'Use private storage or a separate header')
            fields.append((m,field,*convert(m.type,m)))
            continue
        if m.kind not in (K.CXX_METHOD, K.CONSTRUCTOR, K.FUNCTION_TEMPLATE):
            reject(m, 'expected an ordinary public method or value field')
        if (m.is_deleted_method() or m.type.is_function_variadic() or
                (m.kind == K.CXX_METHOD and m.is_virtual_method())):
            reject(m, 'expected a concrete non-variadic method')
        if m.type.get_ref_qualifier() == RefQualifierKind.RVALUE:
            reject(m, 'a Python instance cannot call an rvalue-only method')
        static = m.kind != K.CONSTRUCTOR and m.is_static_method()
        if m.spelling in ('begin', 'end') and not static:
            if list(m.get_arguments()) or m.spelling in iterators:
                reject(m, 'expected a single pair of zero-argument begin/end methods')
            iterators[m.spelling] = m
            continue
        n = '__init__' if m.kind == K.CONSTRUCTOR else OPERATORS.get(m.spelling) or identifier(m)
        if n in INPLACE:
            params = list(m.get_arguments())
            if (n in methods or m.kind != K.CXX_METHOD or static or len(params) != 1
                    or params[0].type.get_canonical().spelling not in (name, 'const '+name+' &')
                    or m.result_type.get_canonical().spelling != name+' &'):
                reject(m, 'expected a single compound assignment taking its class and returning it by reference')
            # Only the existing Python owner escapes the in-place slot.
            hint = repr(python_name(name))
            methods[n] = [Method(m, n, [('other', name, hint)], name, hint)]
            continue
        args = []
        template = template_parameters(m) if m.kind == K.FUNCTION_TEMPLATE else None
        for p in template.params if template else m.get_arguments():
            arg = identifier(p)
            if arg == 'self':
                reject(p, 'self is reserved')
            if template and p in template.callbacks:
                args.append((arg, *forwarded_callback(p)))
                continue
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
        method = Method(m, n, args, result, hint, static, template=template)
        if n in methods and (n.startswith('_') or methods[n][0].static != static or ref or
                              isinstance(methods[n][0].result,(Member,Lookup))):
            reject(m,'cannot overload a protocol, borrowed result or mixed static/instance method')
        methods.setdefault(n, []).append(method)
    if declared_ctor and not ctors:
        reject(c, 'no accessible constructor. Put the constructor under public:')
    if iterators and (len(iterators) != 2 or
                      iterators['begin'].result_type != iterators['end'].result_type):
        reject(c, 'begin and end must return the same iterator type')
    if not ctors and not scoped:
        ctors.append(Method(c, '__init__', [], 'void', 'None'))
        args = [(n,t,h) for m,n,t,h in fields if m.kind==K.FIELD_DECL]
        if aggregate and args:
            ctors.append(Method(c, '__init__', args, 'void', 'None', aggregate=True))
    mixed_ops = {op for op, sides in mixed.items() if op in INPLACE or sides == {0, 1}}
    return name, ctors, methods, iterators, lookups, fields, mixed_ops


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
            owner = name.replace('::', '.')
            installs.append(f'pycpp_detail::StaticField::publish(m,"{owner}","{field}",{ns}::{getter})')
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


def render(c, names, refs, members, friends):
    name, ctors, groups, iterators, lookups, fields, mixed_ops = describe(c, len(refs), members, friends)
    ns = binding_namespace(name)
    qualified = python_name(name)
    parent, _, short = qualified.rpartition('.')
    stub, installs = [], []
    for ref in lookups.values():
        if ref.alias in names:
            reject(c, f'reference name collision: {ref.alias}')
        names.add(ref.alias)
        refs.append(ref)
        stub.extend([f'class {ref.alias}:', '    @property', '    def key(self) -> int: ...', ''])
        installs.append(f'{ns}::{ref.cpp}::publish(m, "{ref.alias}")')
    stub.append(f'class {short}:')
    nested_code, nested_installs, nested_types = [], [], []
    for e in c.get_children():
        if (e.kind in (K.ENUM_DECL, K.STRUCT_DECL) and e.is_definition()
                and e.type.get_canonical().spelling in VALUES):
            decl, impl, calls, types = (enumeration(e, qualified) if e.kind == K.ENUM_DECL else
                                        render(e, names, refs, members, friends))
            stub.extend('    ' + line for line in decl.splitlines())
            nested_code.append(impl)
            nested_installs.extend(calls)
            nested_types.extend(types)
    for method in ctors:
        if len(ctors)>1:
            stub.append('    @_overload')
        stub.append(method.stub())
    scoped = name in SCOPED
    construct = ('detail::type_error("callback values cannot be constructed");'
                 if scoped else dispatch(ctors, name, True))
    if scoped:
        stub.append('    ...')
    code = [*nested_code, f"""namespace {ns} {{
namespace detail = ::pycpp_detail;
using B = detail::{'HandleBox' if scoped else 'Box'}<::{name}>;
static PyObject* construct(PyTypeObject* type, PyObject* const* args, Py_ssize_t n, PyObject* kw, bool kw_dict) {{
    try {{
        {construct}
    }} catch (...) {{ return detail::translate(); }}
}}
static PyObject* create(PyTypeObject* type, PyObject* tuple, PyObject* kw) {{
    return construct(type, PySequence_Fast_ITEMS(tuple), PyTuple_GET_SIZE(tuple), kw, true);
}}"""]
    table = []
    slots = {'Py_tp_new':'create', 'Py_tp_dealloc':'B::drop', 'Py_tp_methods':'methods'}
    if len(ctors)==1:
        code.append('static char doc[] = '+signature(short,ctors[0],[])+';')
        slots['Py_tp_doc']='doc'
    field_installs = []
    properties(name, fields, groups, ns, code, stub, slots, table, field_installs)
    methods = {key: group[0] for key, group in groups.items() if len(group)==1 and not group[0].static}
    # A non-explicit numeric constructor with defaulted trailing parameters
    # also accepts Python numbers wherever the operand is the enclosing class.
    scalars = [ctor.args[0][1] for ctor in ctors if ctor.source.kind==K.CONSTRUCTOR
               and ctor.args and ctor.source.is_converting_constructor()
               and ctor.args[0][1] in FLOATS | INTEGERS and all(ctor.defaults[1:])]
    scalar = 'double' if scoped else scalars[0] if len(scalars)==1 else None
    def accepts_number(op):
        return op in mixed_ops if scoped else scalar and (op in INPLACE or hidden_friend(methods[op].source))

    def number(item):
        expr = f'detail::from<{scalar}>({item})'
        return expr if scoped else f'::{name}({expr})'

    check = '(PyFloat_Check({0}) || PyLong_Check({0}))' if scalar in FLOATS else 'PyLong_Check({0})'
    for n, group in groups.items():
        method = group[0]
        if (n in INPLACE or n in BINARY and n != '__eq__') and accepts_number(n):
            other = SCALARS[scalar]
            method.args = [('other',name,repr(qualified+' | '+other))]
            if n in ARITHMETIC:
                stub.append(f'    def __r{n[2:]}(self, other: {other}, /) -> {method.hint}: ...')
        for item in group:
            if len(group)>1:
                stub.append('    @_overload')
            if item.static:
                stub.append('    @staticmethod')
            stub.append(item.stub())
        if n in INPLACE:
            slot, symbol = INPLACE[n]
            slots['Py_nb_'+slot] = slot
            mixed = f"""
        else if ({check.format('b')}) value {symbol} {number('b')};""" if accepts_number(n) else ''
            code.append(f"""static PyObject* {slot}(PyObject* a, PyObject* b) {{
    try {{
        auto& value = B::get(a);
        if (Py_TYPE(a) == Py_TYPE(b)) value {symbol} B::get(b);{mixed}
        else Py_RETURN_NOTIMPLEMENTED;
        Py_INCREF(a);
        return a;
    }} catch (...) {{ return detail::translate(); }}
}}""")
            continue
        if n in UNARY:
            slot, symbol = UNARY[n]
            slots['Py_nb_'+slot] = slot
            code.append(f"""static PyObject* {slot}(PyObject* a) {{
    try {{ return B::make(Py_TYPE(a), {symbol}B::get(a)); }}
    catch (...) {{ return detail::translate(); }}
}}""")
            continue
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
        mixed = ''
        if accepts_number(op):
            mixed = f"""
        if ({check.format('b')}) return B::make(Py_TYPE(a), B::get(a) {symbol} {number('b')});
        if ({check.format('a')}) return B::make(Py_TYPE(b), {number('a')} {symbol} B::get(b));"""
        code.append(f"""static PyObject* {slot}(PyObject* a, PyObject* b) {{
    try {{
        if (Py_TYPE(a) == Py_TYPE(b)) return B::make(Py_TYPE(a), B::get(a) {symbol} B::get(b));{mixed}
        Py_RETURN_NOTIMPLEMENTED;
    }} catch (...) {{ return detail::translate(); }}
}}""")
    if any(fn.spelling == 'pow' and shape(fn.result_type) == name
           and [shape(p.type) for p in fn.get_arguments()] == [name, 'double']
           for fn in friends.values()):
        slots['Py_nb_power'] = 'power'
        stub.append(f'    def __pow__(self, exponent: float, /) -> {qualified!r}: ...')
        code.append("""static PyObject* power(PyObject* base, PyObject* exponent, PyObject* modulus) {
    if ((modulus && modulus != Py_None) || !(PyFloat_Check(exponent) || PyLong_Check(exponent)))
        Py_RETURN_NOTIMPLEMENTED;
    try {
        return B::make(Py_TYPE(base), pow(B::get(base), detail::from<double>(exponent)));
    } catch (...) { return detail::translate(); }
}""")
    comparisons = (BINARY - ARITHMETIC.keys()).intersection(methods)
    if comparisons:
        slots['Py_tp_richcompare'] = 'compare'
        code.append("""static PyObject* compare(PyObject* a, PyObject* b, int op) {
    try {
        auto& x = B::get(a);
        auto compare_to = [&](auto& y) -> PyObject* {""")
        for key, symbol in (('ne','!='),('le','<='),('ge','>='),('gt','>')):
            if f'__{key}__' in methods:
                code.append(f'            if (op == Py_{key.upper()}) return detail::to(x {symbol} y);')
        if '__eq__' in methods:
            slots['Py_tp_hash'] = 'PyObject_HashNotImplemented'
            code.append('            if (op == Py_EQ || op == Py_NE) return detail::to((x == y) == (op == Py_EQ));')
        if '__lt__' in methods:
            code.append('            if (op == Py_LT) return detail::to(x < y);\n            if (op == Py_GT) return detail::to(y < x);')
        code.append("""            Py_RETURN_NOTIMPLEMENTED;
        };
        if (Py_TYPE(a) == Py_TYPE(b)) return compare_to(B::get(b));""")
        mixed = {k[2:-2].upper() for k in comparisons if accepts_number(k)}
        if 'EQ' in mixed and '__ne__' not in methods:
            mixed.add('NE')
        if 'LT' in mixed and '__gt__' not in methods:
            mixed.add('GT')
        if scalar and mixed:
            condition = ' || '.join('op == Py_'+key for key in sorted(mixed))
            code.append(f"""        if (({condition}) && {check.format('b')}) {{
            auto rhs = {number('b')};
            return compare_to(rhs);
        }}""")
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
    owner = f', "{parent}"' if parent else ''
    installs.append(f'{ns}::B::{publish}(m, "{short}", {ns}::slots, {ns}::B::fast_new<{ns}::construct>{owner})')
    installs.extend(nested_installs)
    if name in VALUES:
        installs.append(f'pycpp_detail::remember_type(m,"{qualified}",{VALUES[name][0]})')
    installs.extend(field_installs)
    types = [kind for method in (*ctors, *(m for group in groups.values() for m in group))
             for kind in (method.result, *(arg[1] for arg in method.args)) if isinstance(kind, str)]
    types.extend(t for _,_,t,_ in fields)
    types.extend(nested_types)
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
    t = p.type.get_canonical()
    if t.kind == TypeKind.ENUM and t.spelling in VALUES:
        for node in p.get_children():
            if node.kind == K.DECL_REF_EXPR and node.referenced.kind == K.ENUM_CONSTANT_DECL:
                key = identifier(node.referenced)
                return t.spelling + '::' + key, t.spelling.replace('::', '.') + '.' + key, '...'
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
    if p.kind == K.PARM_DECL:
        return None, '...'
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


def native_callbacks():
    # Compare the actual CPython entry point, never a user-controlled name.
    # Only an exact, unambiguous signature can skip the Python round trip.
    code = ['namespace pycpp_detail {',
            'template<class F> F native_callback(PyObject* f) noexcept {',
            '    if (!PyCFunction_Check(f)) return nullptr;']
    signatures = {sig: kind for kind, sig in CALLBACKS.items()}
    for cursor, wrapper_name, target in NATIVE_TARGETS:
        kind = signatures.get(cursor.type.get_canonical().spelling)
        if kind:
            code.append(f'    if constexpr (std::is_same_v<F, {kind}>) {{')
            code.append(f'        if (PyCFunction_GET_FUNCTION(f) == reinterpret_cast<PyCFunction>(&::{wrapper_name}))')
            code.append(f'            return &{target};')
            code.append('    }')
    return '\n'.join(code) + '\n    return nullptr;\n}\n}\n'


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
    for name, kinds in CALLBACK_SETS.values():
        stubs.append(f'class {name}(_Protocol):')
        for kind in kinds:
            args, result = CALLBACK_HINTS[kind]
            params = ', '.join(['self', *(f'a{i}: {arg}' for i, arg in enumerate(args)), '/'])
            stubs.extend(['    @_overload', f'    def __call__({params}) -> {result}: ...'])
    stub = '\n'.join(stubs)
    if CALLBACK_SETS:
        stub = 'from typing import Protocol as _Protocol\n' + stub
    if '_Buffer' in stub:
        stub = ('import sys as _sys\n'
                'if _sys.version_info >= (3, 12):\n'
                '    from collections.abc import Buffer as _Buffer\n'
                'else:\n'
                '    from array import array as _Array\n'
                '    _Buffer = memoryview | _Array | bytes | bytearray\n' + stub)
    if '_ClassVar[' in stub:
        stub = 'from typing import ClassVar as _ClassVar\n' + stub
    if CALLBACKS:
        stub = 'from typing import Callable as _Callable\n' + stub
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
    families = set(re.findall(r'\bstd::(\w+)', ' '.join(used)))
    if families & {'vector', 'span', 'array'}:
        support += Path(__file__).with_name('bulk.hpp').read_text()
    if VALUES or families & (EXTENDED | ADAPTORS | WIDE_STRINGS | {'filesystem'}):
        support += Path(__file__).with_name('containers.hpp').read_text()
    if 'complex' in families and families & {'vector', 'span', 'array'}:
        support += '''
namespace pycpp_detail {
template<> inline constexpr const char* buffer_format<std::complex<float>> = "Zf";
template<> inline constexpr const char* buffer_format<std::complex<double>> = "Zd";
}
'''
    if 'span' in families:
        support += Path(__file__).with_name('span.hpp').read_text()
    if any('detail::vector_buffer(' in part for part in code):
        support += Path(__file__).with_name('vector_buffer.hpp').read_text()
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
    if CALLBACKS:
        support += Path(__file__).with_name('callback.hpp').read_text()
        code.append(native_callbacks())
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
