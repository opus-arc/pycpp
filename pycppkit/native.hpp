// Embedded in bindings.cpp for functions and classes.
#include "tools/pycpp.hpp"
#include <iterator>
#include <limits>
#include <climits>
#include <new>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

namespace pycpp_detail {
struct PythonError {};

inline PyObject* translate(PyObject* key = nullptr) noexcept {
    try { throw; }
    catch (const PythonError&) { /* keep the original Python exception */ }
    catch (const pycpp::KeyError&) { PyErr_SetObject(PyExc_KeyError, key ? key : Py_None); }
    catch (const std::bad_alloc&) { return PyErr_NoMemory(); }
    catch (const std::out_of_range& e) { PyErr_SetString(PyExc_IndexError, e.what()); }
    catch (const std::invalid_argument& e) { PyErr_SetString(PyExc_ValueError, e.what()); }
    catch (const std::overflow_error& e) { PyErr_SetString(PyExc_OverflowError, e.what()); }
    catch (const std::exception& e) { PyErr_SetString(PyExc_RuntimeError, e.what()); }
    catch (...) { PyErr_SetString(PyExc_RuntimeError, "unhandled C++ exception"); }
    return nullptr;
}

[[noreturn]] inline void type_error(const char* msg) {
    PyErr_SetString(PyExc_TypeError, msg);
    throw PythonError{};
}

// Keyword values follow the positional values in the vectorcall argument array.
// Keep the common positional path allocation-free, with no name lookup.
[[gnu::noinline]] inline void keywords(const char* name, PyObject* const* args,
        Py_ssize_t n, PyObject* kw, const char* const* keys, Py_ssize_t count,
        Py_ssize_t required, PyObject** out) {
    if (n > count) {
        PyErr_Format(PyExc_TypeError, "%s() takes at most %zd arguments", name, count);
        throw PythonError{};
    }
    for (Py_ssize_t i = 0; i < count; ++i) out[i] = i < n ? args[i] : nullptr;
    for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(kw); ++j) {
        PyObject* key = PyTuple_GET_ITEM(kw, j);
        Py_ssize_t i = 0;
        for (; i < count; ++i) {
            if (PyUnicode_CompareWithASCIIString(key, keys[i]) == 0) break;
            if (PyErr_Occurred()) throw PythonError{};
        }
        if (i == count || out[i]) {
            PyErr_Format(PyExc_TypeError, "%s() got %s argument '%U'", name,
                         i == count ? "an unexpected" : "multiple values for", key);
            throw PythonError{};
        }
        out[i] = args[n + j];
    }
    for (Py_ssize_t i = 0; i < required; ++i) {
        if (!out[i]) {
            PyErr_Format(PyExc_TypeError, "%s() missing argument '%s'", name, keys[i]);
            throw PythonError{};
        }
    }
}


template<class T> [[gnu::always_inline]] inline T integer(PyObject* obj) {
    static_assert(std::is_integral_v<T> && sizeof(T) <= sizeof(long long));
#if defined(PyUnstable_Long_IsCompact) && defined(PyUnstable_Long_CompactValue) && !defined(PYCPP_PORTABLE_LONG)
    // CPython 3.12+. Use the published inline helpers only where available.
    auto* n = reinterpret_cast<PyLongObject*>(obj);
    if (__builtin_expect(PyLong_CheckExact(obj) && PyUnstable_Long_IsCompact(n), 1)) {
        auto x = PyUnstable_Long_CompactValue(n);
        if constexpr (std::is_signed_v<T>) {
            if (x >= std::numeric_limits<T>::min() && x <= std::numeric_limits<T>::max())
                return static_cast<T>(x);
        } else if (x >= 0 && static_cast<unsigned long long>(x) <= std::numeric_limits<T>::max()) {
            return static_cast<T>(x);
        }
    }
#elif PY_MAJOR_VERSION == 3 && PY_MINOR_VERSION == 11 && defined(PyLong_SHIFT) && !defined(PYCPP_PORTABLE_LONG)
    // Never read the digit of zero. A full digit fits these destinations.
    if constexpr (std::numeric_limits<T>::digits >= PyLong_SHIFT) {
        if (PyLong_CheckExact(obj)) {
            auto size = Py_SIZE(obj);
            auto* n = reinterpret_cast<PyLongObject*>(obj);
            if (__builtin_expect(size == 1, 1)) return static_cast<T>(n->ob_digit[0]);
            if (size == 0) return 0;
            if constexpr (std::is_signed_v<T>) {
                if (size == -1) return -static_cast<T>(n->ob_digit[0]);
            }
        }
    }
#endif
    if constexpr (std::is_signed_v<T>) {
        auto x = PyLong_AsLongLong(obj);
        if (x == -1 && PyErr_Occurred()) throw PythonError{};
        if (x >= std::numeric_limits<T>::min() && x <= std::numeric_limits<T>::max())
            return static_cast<T>(x);
    } else {
        auto x = PyLong_AsUnsignedLongLong(obj);
        if (x == ULLONG_MAX && PyErr_Occurred()) throw PythonError{};
        if (x <= std::numeric_limits<T>::max()) return static_cast<T>(x);
    }
    throw std::overflow_error("integer out of range for C++ argument");
}

template<class T> struct is_pair : std::false_type {};
template<class A, class B> struct is_pair<std::pair<A, B>> : std::true_type {};
template<class T> struct is_vector : std::false_type {};
template<class T, class A> struct is_vector<std::vector<T, A>> : std::true_type {};
template<class T> struct Container;
template<class V> V read_vector(PyObject* obj);

template<class T> T from(PyObject* obj) {
    if constexpr (std::is_same_v<T, pycpp::Int>) {
        if (__builtin_expect(!PyLong_CheckExact(obj), 0)) type_error("expected an exact int");
        return pycpp::Int::borrow(obj);
    } else if constexpr (std::is_same_v<T, std::string>) {
        Py_ssize_t n;
        auto* s = PyUnicode_AsUTF8AndSize(obj, &n);
        if (!s) throw PythonError{};
        return std::string(s, n);
    } else if constexpr (std::is_same_v<T, bool>) {
        if (!PyBool_Check(obj)) type_error("expected bool");
        return obj == Py_True;
    } else if constexpr (std::is_floating_point_v<T>) {
        if (PyFloat_CheckExact(obj)) return static_cast<T>(PyFloat_AS_DOUBLE(obj));
        double x = PyFloat_AsDouble(obj);
        if (x == -1 && PyErr_Occurred()) throw PythonError{};
        return static_cast<T>(x);
    } else if constexpr (std::is_integral_v<T>) {
        return integer<T>(obj);
    } else if constexpr (is_pair<T>::value) {
        if (!PyTuple_Check(obj) || PyTuple_GET_SIZE(obj) != 2)
            type_error("expected a two-element tuple for std::pair");
        return {from<typename T::first_type>(PyTuple_GET_ITEM(obj, 0)),
                from<typename T::second_type>(PyTuple_GET_ITEM(obj, 1))};
    } else if constexpr (is_vector<T>::value) {
        return read_vector<T>(obj);
    } else return Container<T>::read(obj);
}

template<class I> Py_ssize_t length(I n) {
    if ((std::is_signed_v<I> && n < 0) || static_cast<unsigned long long>(n) > PY_SSIZE_T_MAX)
        throw std::overflow_error("invalid container length");
    return static_cast<Py_ssize_t>(n);
}

inline PyObject* to(pycpp::Int v) {
    if (!v) throw std::invalid_argument("empty pycpp::Int");
    return v.release();
}
inline PyObject* to(const std::string& s) {
    return PyUnicode_DecodeUTF8(s.data(), length(s.size()), "strict");
}
template<class T, std::enable_if_t<std::is_arithmetic_v<T>, int> = 0>
PyObject* to(T value) {
    if constexpr (std::is_same_v<T, bool>) return PyBool_FromLong(value);
    else if constexpr (std::is_floating_point_v<T>) return PyFloat_FromDouble(value);
    else if constexpr (std::numeric_limits<T>::digits <= std::numeric_limits<long>::digits)
        return PyLong_FromLong(static_cast<long>(value));
    else if constexpr (std::is_signed_v<T>) return PyLong_FromLongLong(value);
    else return PyLong_FromUnsignedLongLong(value);
}
template<class T> auto to(const T& value) -> decltype(Container<T>::write(value)) {
    return Container<T>::write(value);
}
template<class T, class A> PyObject* to(const std::vector<T, A>& values);
template<class T, class A> PyObject* to(std::vector<T, A>&& values);
template<class A, class B> PyObject* to(const std::pair<A, B>& value) {
    PyObject* result = PyTuple_New(2);
    if (!result) return nullptr;
    try {
        auto* first = to(value.first);
        if (!first) throw PythonError{};
        PyTuple_SET_ITEM(result, 0, first);
        auto* second = to(value.second);
        if (!second) throw PythonError{};
        PyTuple_SET_ITEM(result, 1, second);
    } catch (...) { Py_DECREF(result); throw; }
    return result;
}
// Cache borrowed references to the CPython small ints already in this list.
// Stop at the first larger value so general integer output keeps a tight loop.
template<class T> [[gnu::noinline]] Py_ssize_t small_ints(PyObject* list, const T* values, Py_ssize_t n) {
    PyObject* small[257]{};
    Py_ssize_t i = 0;
    for (; i < n; ++i) {
        auto x = static_cast<unsigned long long>(values[i]);
        if (x > 256) break;
        auto*& item = small[x];
        if (item) Py_INCREF(item);
        else {
            item = PyLong_FromLong(static_cast<long>(x));
            if (!item) throw PythonError{};
        }
        PyList_SET_ITEM(list, i, item);
    }
    return i;
}

template<class V> PyObject* vector_result(V& values) {
    using T = typename V::value_type;
    auto n = length(values.size());
    PyObject* list = PyList_New(n);
    if (!list) return nullptr;
    try {
        Py_ssize_t i = 0;
        if constexpr (std::is_integral_v<T> && !std::is_same_v<T, bool>) {
            if (n >= 1024) i = small_ints(list, values.data(), n);
        }
        for (; i < n; ++i) {
            // Transfer owned pycpp::Int handles. A live vector stays untouched.
            PyObject* v;
            if constexpr (std::is_const_v<V> || std::is_same_v<T, bool>)
                v = to(static_cast<const T&>(values[i]));
            else v = to(std::move(values[i]));
            if (!v) throw PythonError{};
            PyList_SET_ITEM(list, i, v);
        }
    } catch (...) { Py_DECREF(list); throw; }
    return list;
}

template<class T, class A> PyObject* to(const std::vector<T, A>& values) { return vector_result(values); }
template<class T, class A> PyObject* to(std::vector<T, A>&& values) { return vector_result(values); }

template<class T> PyObject* snapshot(T value) { return to(std::move(value)); }

inline PyObject* iterator(PyObject* snapshot) {
    if (!snapshot) return nullptr;
    auto* it = PyObject_GetIter(snapshot);
    Py_DECREF(snapshot);
    return it;
}

// Store the native object inside its final Python type. No second allocation.
template<class T> inline constexpr int member_slot = -1;
template<class T> inline constexpr bool has_children = false;
template<class T> struct Box {
    PyObject_HEAD
    static_assert(alignof(T) <= alignof(void*), "over-aligned class: store it behind a pointer");
    static_assert(std::is_nothrow_destructible_v<T>, "a destructor cannot raise");
    struct Local { alignas(T) unsigned char data[sizeof(T)]; };
    // The hot path always follows target. A standalone instance points to
    // its inline value. A view uses that storage to keep its parent alive.
    struct Shared {
        union { alignas(T) unsigned char data[sizeof(T)]; PyObject* owner; };
        T* target;
    };
    static constexpr bool shareable = member_slot<T> >= 0;
    using Storage = std::conditional_t<shareable, Shared, Local>;
    // Only owners need a slot table. Their type holds the module alive.
    // Keep the table, never a pointer to a removable child.
    struct Plain { Storage value; };
    struct Parent { Storage value; PyObject** types; };
    std::conditional_t<has_children<T>, Parent, Plain> storage;
    static PyObject** types(PyObject* obj) noexcept {
        return reinterpret_cast<Box*>(obj)->storage.types;
    }

    static PyObject* allocate(PyTypeObject* type, PyObject** types = nullptr) {
        // Generated types are final and fixed-size. Both view and value
        // constructors initialize their active storage. Skip tp_alloc's
        // redundant zero-fill for non-GC types.
        if constexpr (has_children<T>) {
            if (!types) types = static_cast<PyObject**>(PyType_GetModuleState(type));
            if (!types) throw std::runtime_error("owner type unavailable");
        }
        auto* obj = PyType_HasFeature(type, Py_TPFLAGS_HAVE_GC)
            ? type->tp_alloc(type, 0) : reinterpret_cast<PyObject*>(PyObject_New(Box, type));
        if constexpr (has_children<T>) {
            if (obj) reinterpret_cast<Box*>(obj)->storage.types = types;
        }
        return obj;
    }

    static T& get(PyObject* self) noexcept {
        auto& s = reinterpret_cast<Box*>(self)->storage.value;
        if constexpr (shareable) return *s.target;
        else return *std::launder(reinterpret_cast<T*>(s.data));
    }
    template<class... Args> static PyObject* make(PyTypeObject* type, Args&&... args) {
        auto* obj = allocate(type);
        if (!obj) return nullptr;
        try {
            auto& s = reinterpret_cast<Box*>(obj)->storage.value;
            auto* value = ::new (s.data) T(std::forward<Args>(args)...);
            if constexpr (shareable) s.target = value;
        } catch (...) {
            type->tp_free(obj);
            Py_DECREF(type);
            throw;
        }
        return obj;
    }
    static void drop(PyObject* self) noexcept {
        auto* type = Py_TYPE(self);
        if constexpr (shareable) {
            auto& s = reinterpret_cast<Box*>(self)->storage.value;
            if (static_cast<void*>(s.target) == static_cast<void*>(&s)) s.target->~T();
            else Py_DECREF(s.owner);
        } else get(self).~T();
        type->tp_free(self);
        Py_DECREF(type);
    }
    template<auto Construct>
    static PyObject* fast_new(PyObject* cls, PyObject* const* args, size_t nargs, PyObject* names) {
        if (Py_EnterRecursiveCall(" while calling a Python object")) return nullptr;
        auto* obj = Construct(reinterpret_cast<PyTypeObject*>(cls), args, PyVectorcall_NARGS(nargs),
                              names && PyTuple_GET_SIZE(names));
        Py_LeaveRecursiveCall();
        return obj;
    }
    template<bool AttachModule = false>
    static int publish(PyObject* module, const char* name, PyType_Slot* slots, vectorcallfunc construct) {
        static_assert(!has_children<T> || AttachModule);
        const char* base = PyModule_GetName(module);
        if (!base) return -1;
        auto path = std::string(base) + "." + name;
        unsigned flags = Py_TPFLAGS_DEFAULT;
#ifdef Py_TPFLAGS_IMMUTABLETYPE
        flags |= Py_TPFLAGS_IMMUTABLETYPE;
#endif
        PyType_Spec spec{path.c_str(), sizeof(Box), 0, flags, slots};
        auto* cls = AttachModule ? PyType_FromModuleAndSpec(module, &spec, nullptr)
                                 : PyType_FromSpec(&spec);
        if (!cls) return -1;
#ifdef Py_TPFLAGS_IMMUTABLETYPE
        // Our final immutable types have a fixed tp_new and no custom tp_init.
        reinterpret_cast<PyTypeObject*>(cls)->tp_vectorcall = construct;
#endif
        if constexpr (shareable) {
            auto** types = static_cast<PyObject**>(PyModule_GetState(module));
            Py_INCREF(cls);
            Py_XSETREF(types[member_slot<T>], cls);
        }
        if (PyModule_AddObject(module, name, cls) < 0) { Py_DECREF(cls); return -1; }
        return 0;
    }
};
} // namespace pycpp_detail
