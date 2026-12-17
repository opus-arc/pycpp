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
    // CPython 3.11 has no compact helpers. Read only positive single-digit
    // values that fit the destination. The digit of zero may be uninitialized.
    if constexpr (std::numeric_limits<T>::digits >= PyLong_SHIFT) {
        if (__builtin_expect(PyLong_CheckExact(obj) && Py_SIZE(obj) == 1, 1))
            return static_cast<T>(reinterpret_cast<PyLongObject*>(obj)->ob_digit[0]);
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
        // Take a stable snapshot before a conversion can call back into Python.
        PyObject* seq = PySequence_Tuple(obj);
        if (!seq) throw PythonError{};
        T result;
        try {
            auto n = PyTuple_GET_SIZE(seq);
            result.reserve(n);
            for (Py_ssize_t i = 0; i < n; ++i)
                result.push_back(from<typename T::value_type>(PyTuple_GET_ITEM(seq, i)));
        } catch (...) { Py_DECREF(seq); throw; }
        Py_DECREF(seq);
        return result;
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
inline PyObject* to(std::string s) {
    return PyUnicode_DecodeUTF8(s.data(), length(s.size()), "strict");
}
template<class T, std::enable_if_t<std::is_arithmetic_v<T>, int> = 0>
PyObject* to(T value) {
    if constexpr (std::is_same_v<T, bool>) return PyBool_FromLong(value);
    else if constexpr (std::is_floating_point_v<T>) return PyFloat_FromDouble(value);
    else if constexpr (std::is_signed_v<T>) return PyLong_FromLongLong(value);
    else return PyLong_FromUnsignedLongLong(value);
}
template<class T> auto to(const T& value) -> decltype(Container<T>::write(value)) {
    return Container<T>::write(value);
}
template<class T, class A> PyObject* to(const std::vector<T, A>& values);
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
template<class T, class A> PyObject* to(const std::vector<T, A>& values) {
    auto n = length(values.size());
    PyObject* list = PyList_New(n);
    if (!list) return nullptr;
    try {
        for (Py_ssize_t i = 0; i < n; ++i) {
            auto* v = to(static_cast<const T&>(values[i]));
            if (!v) throw PythonError{};
            PyList_SET_ITEM(list, i, v);
        }
    } catch (...) { Py_DECREF(list); throw; }
    return list;
}

template<class T> PyObject* snapshot(T value) { return to(value); }

inline PyObject* iterator(PyObject* snapshot) {
    if (!snapshot) return nullptr;
    auto* it = PyObject_GetIter(snapshot);
    Py_DECREF(snapshot);
    return it;
}

// Store the native object inside its final Python type. No second allocation.
template<class T> inline constexpr int member_slot = -1;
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
    std::conditional_t<shareable, Shared, Local> storage;

    static PyObject* allocate(PyTypeObject* type) {
        // Generated types are final and fixed-size. Both view and value
        // constructors initialize their active storage, so a view needn't
        // zero-fill space for a potentially large C++ object.
        if constexpr (shareable) {
            if (!PyType_HasFeature(type, Py_TPFLAGS_HAVE_GC))
                return reinterpret_cast<PyObject*>(PyObject_New(Box, type));
        }
        return type->tp_alloc(type, 0);
    }

    static T& get(PyObject* self) noexcept {
        auto& s = reinterpret_cast<Box*>(self)->storage;
        if constexpr (shareable) return *s.target;
        else return *std::launder(reinterpret_cast<T*>(s.data));
    }
    template<class... Args> static PyObject* make(PyTypeObject* type, Args&&... args) {
        auto* obj = allocate(type);
        if (!obj) return nullptr;
        try {
            auto& s = reinterpret_cast<Box*>(obj)->storage;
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
            auto& s = reinterpret_cast<Box*>(self)->storage;
            if (static_cast<void*>(s.target) == static_cast<void*>(&s)) s.target->~T();
            else Py_DECREF(s.owner);
        } else get(self).~T();
        type->tp_free(self);
        Py_DECREF(type);
    }
    template<bool AttachModule = false>
    static int publish(PyObject* module, const char* name, PyType_Slot* slots) {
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
