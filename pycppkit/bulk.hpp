// Numeric vector input. Only emitted when a public signature uses std::vector.
#include <cstring>

namespace pycpp_detail {
// Recognize the actual built-in extension types without importing their packages.
// Subclasses and other buffer exporters may override iteration.
inline bool loaded_type(PyObject* obj, const char* module, const char* name) {
    auto* mod = PyDict_GetItemString(PyImport_GetModuleDict(), module);
    return mod && PyModule_Check(mod) && PyDict_GetItemString(PyModule_GetDict(mod), name)
           == reinterpret_cast<PyObject*>(Py_TYPE(obj));
}

template<class T, class S>
bool copy_numbers(std::vector<T>& values, const Py_buffer& view) {
    if (view.itemsize != sizeof(S) || view.len < 0 || view.len % sizeof(S)) return false;
    auto n = static_cast<size_t>(view.len) / sizeof(S);
    if (!n) return true;
    values.resize(n);
    if constexpr (std::is_same_v<T, S>) {
        std::memcpy(values.data(), view.buf, view.len);
    } else {
        auto* src = static_cast<const unsigned char*>(view.buf);
        for (size_t i = 0; i < n; ++i) {
            S value;
            // A contiguous buffer need not be aligned or contain live C++ objects.
            std::memcpy(&value, src + i * sizeof(S), sizeof(S));
            // Defer range errors to the regular converter, including its exception type.
            if constexpr (std::is_integral_v<T>) {
                using Src = std::numeric_limits<S>;
                using Dst = std::numeric_limits<T>;
                if constexpr (Src::is_signed && (!Dst::is_signed || Src::digits > Dst::digits))
                    if (value < static_cast<S>(Dst::min())) return false;
                if constexpr (Src::digits > Dst::digits)
                    if (value > static_cast<S>(Dst::max())) return false;
            }
            values[i] = static_cast<T>(value);
        }
    }
    return true;
}

template<class T> bool numeric_buffer(PyObject* obj, std::vector<T>& values) {
    if (!PyObject_CheckBuffer(obj)) return false;
    if (!PyMemoryView_Check(obj) && !PyBytes_CheckExact(obj) && !PyByteArray_CheckExact(obj)
        && !loaded_type(obj, "array", "array")) {
        // PyLong_AsUnsignedLongLong rejects NumPy scalars, even positive ones.
        if (std::is_unsigned_v<T> || !loaded_type(obj, "numpy", "ndarray")) return false;
    }
    Py_buffer view{};
    if (PyObject_GetBuffer(obj, &view, PyBUF_FULL_RO) < 0) {
        PyErr_Clear();
        return false;
    }
    struct Release {
        Py_buffer* view;
        ~Release() { PyBuffer_Release(view); }
    } release{&view};
    if (view.ndim != 1 || !PyBuffer_IsContiguous(&view, 'C') || !view.format) return false;
    const char* fmt = view.format;
    if (*fmt == '@') ++fmt;
    if (!*fmt || fmt[1]) return false;
    if constexpr (std::is_floating_point_v<T>) {
        if (*fmt == 'f') return copy_numbers<T, float>(values, view);
        if (*fmt == 'd') return copy_numbers<T, double>(values, view);
    } else {
        switch (*fmt) {
        case 'b': return copy_numbers<T, signed char>(values, view);
        case 'h': return copy_numbers<T, short>(values, view);
        case 'i': return copy_numbers<T, int>(values, view);
        case 'l': return copy_numbers<T, long>(values, view);
        case 'q': return copy_numbers<T, long long>(values, view);
        case 'B': return copy_numbers<T, unsigned char>(values, view);
        case 'H': return copy_numbers<T, unsigned short>(values, view);
        case 'I': return copy_numbers<T, unsigned int>(values, view);
        case 'L': return copy_numbers<T, unsigned long>(values, view);
        case 'Q': return copy_numbers<T, unsigned long long>(values, view);
        }
    }
    return false;
}

template<class T> inline constexpr bool numeric_pair = false;
template<class A, class B> inline constexpr bool numeric_pair<std::pair<A, B>> =
    std::is_arithmetic_v<A> && std::is_arithmetic_v<B> &&
    std::is_move_assignable_v<std::pair<A, B>>;

template<class T> bool exact_scalar(PyObject* item) {
    if constexpr (std::is_floating_point_v<T>) return PyFloat_CheckExact(item);
    else if constexpr (std::is_same_v<T, bool>) return PyBool_Check(item);
    else return PyLong_CheckExact(item);
}

template<class V> V read_vector(PyObject* obj) {
    using T = typename V::value_type;
#ifndef Py_GIL_DISABLED
    if constexpr (std::is_same_v<V, std::vector<T>> &&
                  (std::is_arithmetic_v<T> || numeric_pair<T> || std::is_same_v<T, pycpp::Int>)) {
        if (PyList_CheckExact(obj) || PyTuple_CheckExact(obj)) {
            auto n = PySequence_Fast_GET_SIZE(obj);
            auto** items = PySequence_Fast_ITEMS(obj);
            V values(n);
            Py_ssize_t i = 0;
            // Only exact scalars here. Take a snapshot before the first
            // __index__ or __float__ can resize the list or replace an item.
            try {
                for (; i < n; ++i) {
                    auto* item = items[i];
                    if constexpr (numeric_pair<T>) {
                        if (!PyTuple_CheckExact(item) || PyTuple_GET_SIZE(item) != 2 ||
                            !exact_scalar<typename T::first_type>(PyTuple_GET_ITEM(item, 0)) ||
                            !exact_scalar<typename T::second_type>(PyTuple_GET_ITEM(item, 1))) break;
                        values[i] = from<T>(item);
                    } else if constexpr (std::is_same_v<T, pycpp::Int>) {
                        if (!PyLong_CheckExact(item)) break;
                        values[i] = pycpp::Int::borrow(item);
                    } else if constexpr (std::is_floating_point_v<T>) {
                        if (PyFloat_CheckExact(item)) values[i] = static_cast<T>(PyFloat_AS_DOUBLE(item));
                        else if (PyLong_CheckExact(item)) values[i] = from<T>(item);
                        else break;
                    } else if constexpr (std::is_same_v<T, bool>) {
                        if (!PyBool_Check(item)) break;
                        values[i] = item == Py_True;
                    } else {
                        if (!PyLong_CheckExact(item)) break;
                        values[i] = integer<T>(item);
                    }
                }
            } catch (...) { element_error("vector", i); }
            if (i == n) return values;
        } else if constexpr (std::is_arithmetic_v<T> && !std::is_same_v<T, bool>) {
            V values;
            if (numeric_buffer(obj, values)) return values;
        }
    }
#endif
    // Exact tuples are already immutable. Materialize other iterables once.
    PyObject* seq = PySequence_Tuple(obj);
    if (!seq) throw PythonError{};
    V result;
    try {
        auto n = PyTuple_GET_SIZE(seq);
        result.reserve(n);
        for (Py_ssize_t i = 0; i < n; ++i)
            result.push_back(element<T>(PyTuple_GET_ITEM(seq, i), "vector", i));
    } catch (...) { Py_DECREF(seq); throw; }
    Py_DECREF(seq);
    return result;
}
} // namespace pycpp_detail
