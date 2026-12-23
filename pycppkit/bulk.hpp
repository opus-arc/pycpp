// Shared buffer validation for std::array, std::vector and std::span.
#include <array>
#include <cstring>

namespace pycpp_detail {
// Recognize the actual built-in extension types without importing their packages.
// Subclasses and other buffer exporters may override iteration.
inline bool loaded_type(PyObject* obj, const char* module, const char* name) {
    auto* mod = PyDict_GetItemString(PyImport_GetModuleDict(), module);
    return mod && PyModule_Check(mod) && PyDict_GetItemString(PyModule_GetDict(mod), name)
           == reinterpret_cast<PyObject*>(Py_TYPE(obj));
}

// Acquire metadata once, and release even if allocation or validation throws.
struct InputBuffer {
    Py_buffer view{};
    InputBuffer() = default;
    InputBuffer(const InputBuffer&) = delete;
    InputBuffer& operator=(const InputBuffer&) = delete;
    ~InputBuffer() { close(); }
    void close() { if (view.obj) PyBuffer_Release(&view); }

    static constexpr int flat = -1;
    bool open(PyObject* obj, int ndim, bool numpy_strides = false, bool writable = false) {
        if (!PyObject_CheckBuffer(obj)) return false;
        if (ndim != flat && !PyMemoryView_Check(obj) && !PyBytes_CheckExact(obj) && !PyByteArray_CheckExact(obj)
            && !loaded_type(obj, "array", "array") && !loaded_type(obj, "numpy", "ndarray"))
            return false;
        if (PyObject_GetBuffer(obj, &view, writable ? PyBUF_FULL : PyBUF_FULL_RO) < 0) {
            if (writable) throw PythonError{};
            PyErr_Clear();
            return false;
        }
        if ((ndim != flat && view.ndim != ndim) || view.ndim < 0 || view.ndim > PyBUF_MAX_NDIM ||
            (view.ndim && (!view.shape || (ndim != flat && !view.strides))) || !view.format || view.suboffsets ||
            (writable && view.readonly) ||
            view.itemsize <= 0 || view.len < 0 || (view.len && !view.buf))
            return false;
        // Non-contiguous memoryviews and custom exporters can have different
        // iteration semantics. Only bypass Python iteration for real ndarrays.
        if (!PyBuffer_IsContiguous(&view, 'C') &&
            !(numpy_strides && loaded_type(obj, "numpy", "ndarray"))) return false;
        Py_ssize_t bytes = view.itemsize;
        Py_ssize_t span = bytes;
        for (int i = 0; i < view.ndim; ++i) {
            auto n = view.shape[i];
            if (n < 0 || (n && bytes > PY_SSIZE_T_MAX / n)) return false;
            bytes *= n;
            // ctypes can omit strides for dense C storage. Only a flat
            // borrow may omit them, since row copies index the stride array.
            if (n > 1 && view.strides) {
                auto step = view.strides[i];
                if (step == PY_SSIZE_T_MIN) return false;
                if (step < 0) step = -step;
                if (step > (PY_SSIZE_T_MAX - span) / (n - 1)) return false;
                span += step * (n - 1);
            }
        }
        return bytes == view.len;
    }
    const char* format() const { return view.format + (view.format[0] == '@'); }
};

template<class T> constexpr const char* buffer_format = nullptr;
template<> inline constexpr const char* buffer_format<char> = "c";
template<> inline constexpr const char* buffer_format<std::byte> = "B";
template<> inline constexpr const char* buffer_format<_Float16> = "e";
template<> inline constexpr const char* buffer_format<signed char> = "b";
template<> inline constexpr const char* buffer_format<unsigned char> = "B";
template<> inline constexpr const char* buffer_format<short> = "h";
template<> inline constexpr const char* buffer_format<unsigned short> = "H";
template<> inline constexpr const char* buffer_format<int> = "i";
template<> inline constexpr const char* buffer_format<unsigned int> = "I";
template<> inline constexpr const char* buffer_format<long> = "l";
template<> inline constexpr const char* buffer_format<unsigned long> = "L";
template<> inline constexpr const char* buffer_format<long long> = "q";
template<> inline constexpr const char* buffer_format<unsigned long long> = "Q";
template<> inline constexpr const char* buffer_format<float> = "f";
template<> inline constexpr const char* buffer_format<double> = "d";

template<class T> bool exact_format(const Py_buffer& view) {
    const char* fmt = view.format;
    // Apple Silicon is little endian. ctypes prefixes even native scalars.
    if (*fmt == '@' || *fmt == '=' || *fmt == '<') ++fmt;
    if (view.itemsize != sizeof(T)) return false;
    // On LP64, NumPy reports int64 as long while Apple int64_t is long long.
    if constexpr (sizeof(T) == 8 && std::is_integral_v<T> && std::is_signed_v<T>)
        return (*fmt == 'l' || *fmt == 'q') && !fmt[1];
    if constexpr (sizeof(T) == 8 && std::is_integral_v<T> && std::is_unsigned_v<T>)
        return (*fmt == 'L' || *fmt == 'Q') && !fmt[1];
    return buffer_format<T> && !std::strcmp(fmt, buffer_format<T>);
}

template<class Row> struct MatrixRow { static constexpr bool supported = false; };
template<class T, size_t N> struct MatrixRow<std::array<T, N>> {
    static constexpr bool supported = buffer_format<T> != nullptr;
    using Scalar = T;
};
template<class T> struct MatrixRow<std::vector<T>> : MatrixRow<std::array<T, 0>> {};

// Copy a typed row once. Use byte loads for misaligned or strided sources.
template<class T>
void copy_row(T* out, const unsigned char* src, size_t n, Py_ssize_t step) {
    if (step == sizeof(T)) std::memcpy(out, src, n * sizeof(T));
    else for (Py_ssize_t i = 0; i < static_cast<Py_ssize_t>(n); ++i)
        std::memcpy(out + i, src + i * step, sizeof(T));
}
template<class T>
void copy_row(std::vector<T>& out, const unsigned char* src, size_t n, Py_ssize_t step) {
    if (step == sizeof(T) && reinterpret_cast<std::uintptr_t>(src) % alignof(T) == 0) {
        auto first = reinterpret_cast<const T*>(src);
        out.assign(first, first + n);
    } else {
        out.resize(n);
        copy_row(out.data(), src, n, step);
    }
}

template<class T, size_t N> bool array_buffer(PyObject* obj, std::array<T, N>& values) {
    if constexpr (buffer_format<T> != nullptr) {
        InputBuffer buffer;
        const auto& v = buffer.view;
        if (!buffer.open(obj, 1, true) || !exact_format<T>(v)) return false;
        if (v.shape[0] != length(N)) type_error("wrong length for std::array");
        if (N) copy_row(values.data(), static_cast<const unsigned char*>(v.buf), N, v.strides[0]);
        return true;
    }
    return false;
}

template<class Row> bool matrix_buffer(PyObject* obj, std::vector<Row>& values) {
    using T = typename MatrixRow<Row>::Scalar;
    InputBuffer buffer;
    const auto& v = buffer.view;
    if (!buffer.open(obj, 2, true) || !exact_format<T>(v)) return false;
    auto rows = static_cast<size_t>(v.shape[0]);
    auto cols = static_cast<size_t>(v.shape[1]);
    if constexpr (!is_vector<Row>::value) {
        if (cols != std::tuple_size_v<Row>) type_error("wrong length for std::array");
        if (cols && sizeof(Row) != cols * sizeof(T)) return false;
        if (PyBuffer_IsContiguous(&v, 'C')) {
            values.resize(rows);
            if (v.len) std::memcpy(values.data(), v.buf, v.len);
            return true;
        }
    }
    values.resize(rows);
    auto* data = static_cast<const unsigned char*>(v.buf);
    if (cols) for (Py_ssize_t i = 0; i < v.shape[0]; ++i) {
        auto* row = data + i * v.strides[0];
        if constexpr (is_vector<Row>::value) copy_row(values[i], row, cols, v.strides[1]);
        else copy_row(values[i].data(), row, cols, v.strides[1]);
    }
    return true;
}

template<class T, class S>
bool copy_numbers(std::vector<T>& values, const Py_buffer& view) {
    if (view.itemsize != sizeof(S) || view.len < 0 || view.len % sizeof(S)) return false;
    auto n = static_cast<size_t>(view.len) / sizeof(S);
    if (!n) return true;
    auto* src = static_cast<const unsigned char*>(view.buf);
    if constexpr (std::is_same_v<T, S> ||
                  (std::is_integral_v<T> && std::is_integral_v<S> &&
                   sizeof(T) == sizeof(S) && std::is_signed_v<T> == std::is_signed_v<S>)) {
        copy_row(values, src, n, view.strides[0]);
    } else {
        values.resize(n);
        for (Py_ssize_t i = 0; i < view.shape[0]; ++i) {
            S value;
            // A contiguous buffer need not be aligned or contain live C++ objects.
            std::memcpy(&value, src + i * view.strides[0], sizeof(S));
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
    InputBuffer buffer;
    if (!buffer.open(obj, 1, true)) return false;
    // Exact unsigned arrays already have the destination range. Keep the
    // original scalar conversion rules for other NumPy dtypes.
    if constexpr (std::is_unsigned_v<T>)
        if (loaded_type(obj, "numpy", "ndarray") && !exact_format<T>(buffer.view)) return false;
    const auto& view = buffer.view;
    const char* fmt = buffer.format();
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
    if constexpr (std::is_same_v<V, std::vector<T>> && MatrixRow<T>::supported) {
        V values;
        if (matrix_buffer(obj, values)) return values;
    } else if constexpr (!std::is_arithmetic_v<T> && buffer_format<T> != nullptr &&
                         std::is_same_v<V, std::vector<T>>) {
        InputBuffer buffer;
        if (buffer.open(obj, 1, true) && exact_format<T>(buffer.view)) {
            V values;
            if (buffer.view.len)
                copy_row(values, static_cast<const unsigned char*>(buffer.view.buf),
                         buffer.view.shape[0], buffer.view.strides[0]);
            return values;
        }
    }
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
