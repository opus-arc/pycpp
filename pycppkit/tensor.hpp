// Included only for modules exporting tensors. No NumPy or libtorch headers.
#include <algorithm>
#include <memory>

namespace pycpp_detail {
template<class T> inline constexpr const char* tensor_code = buffer_format<T>;
template<> inline constexpr const char* tensor_code<bool> = "?";
template<> inline constexpr const char* tensor_code<_Float16> = "e";

inline bool torch_tensor(PyObject* obj) {
    return loaded_type(obj, "torch", "Tensor") || loaded_type(obj, "torch.nn.parameter", "Parameter");
}
inline bool tensor_input(PyObject* obj) { return PyObject_CheckBuffer(obj) || torch_tensor(obj); }

// Tensor.numpy() shares CPU storage. Never force a device transfer, detach a
// gradient, or silently cast. BF16 has no PEP 3118 code, so borrow its raw bits
// only after checking the original torch dtype.
template<class T> Owned torch_array(PyObject* obj) {
    Owned grad(PyObject_GetAttrString(obj, "requires_grad"));
    if (grad.p != Py_False) type_error("expected a CPU tensor without autograd");
    if constexpr (std::is_same_v<T, __bf16>) {
        PyObject* torch = PyDict_GetItemString(PyImport_GetModuleDict(), "torch");
        if (!torch) type_error("expected a torch.bfloat16 tensor");
        Owned dtype(PyObject_GetAttrString(obj, "dtype"));
        Owned bf16(PyObject_GetAttrString(torch, "bfloat16"));
        if (dtype.p != bf16.p) type_error("expected torch.bfloat16");
        Owned u16(PyObject_GetAttrString(torch, "uint16"));
        Owned bits(PyObject_CallMethod(obj, "view", "O", u16.p));
        return Owned(PyObject_CallMethod(bits.p, "numpy", nullptr));
    }
    return Owned(PyObject_CallMethod(obj, "numpy", nullptr));
}

template<class T> bool tensor_format(const Py_buffer& v) {
    if (!v.format || v.itemsize != sizeof(T)) return false;
    const char* f = v.format;
    // The supported macOS targets are little endian.
    if (*f == '@' || *f == '=' || *f == '<') ++f;
    if constexpr (std::is_same_v<T, __bf16>) return !std::strcmp(f, "H");
    if constexpr (std::is_integral_v<T> && !std::is_same_v<T, bool>) {
        // LP64 exporters may spell the same int64 dtype as 'l' or 'q'.
        return *f && !f[1] && std::strchr(std::is_signed_v<T> ? "bhilqn" : "BHILQN", *f);
    }
    return tensor_code<T> && !std::strcmp(f, tensor_code<T>);
}

template<class View> class TensorInput {
    using E = typename View::element_type;
    using T = std::remove_const_t<E>;
    static constexpr auto N = View::rank;
    static_assert(N <= PyBUF_MAX_NDIM, "tensor rank exceeds the Python buffer limit");
    InputBuffer buffer_;
    typename View::Shape shape_{};
    typename View::Strides strides_{};

    void acquire(PyObject* obj) {
        const int flags = std::is_const_v<E> ? PyBUF_FULL_RO : PyBUF_FULL;
        if (PyObject_GetBuffer(obj, &buffer_.view, flags) < 0) throw PythonError{};
    }
public:
    explicit TensorInput(PyObject* obj) {
        if (PyObject_CheckBuffer(obj)) {
            if constexpr (std::is_same_v<T, __bf16>) type_error("expected torch.bfloat16");
            acquire(obj);
        } else if (torch_tensor(obj)) {
            auto a = torch_array<T>(obj);
            acquire(a.p);
        } else type_error("expected a typed buffer or dense CPU tensor");
        const auto& v = buffer_.view;
        if (v.ndim != N || (N && (!v.shape || !v.strides))) {
            PyErr_Format(PyExc_ValueError, "expected a rank-%d tensor, got rank %d", int(N), v.ndim);
            throw PythonError{};
        }
        if (!tensor_format<T>(v)) {
            PyErr_Format(PyExc_TypeError, "expected native tensor format '%s', got '%s'",
                         tensor_code<T> ? tensor_code<T> : "bfloat16", v.format ? v.format : "?");
            throw PythonError{};
        }
        if (!std::is_const_v<E> && v.readonly) type_error("expected a writable tensor");
        if (v.suboffsets) type_error("indirect tensor buffers are unsupported");
        for (size_t i = 0; i < N; ++i) {
            if (v.shape[i] < 0) throw std::invalid_argument("negative tensor extent");
            shape_[i] = static_cast<size_t>(v.shape[i]);
        }
        auto bytes = pycpp::detail::elements<T>(shape_) * sizeof(T);
        if (v.len < 0 || bytes != static_cast<size_t>(v.len))
            throw std::invalid_argument("tensor shape does not match buffer length");
        if (!bytes) return;
        if (!v.buf || reinterpret_cast<std::uintptr_t>(v.buf) % alignof(T))
            type_error("misaligned tensor storage");

        // Check signed offsets before indexing. For mutable views also prove
        // that each successive axis spans disjoint blocks. Reads may broadcast.
        using Axis = std::pair<Py_ssize_t, Py_ssize_t>;
        std::array<Axis, N> axes;
        size_t count = 0;
        Py_ssize_t span = sizeof(T);
        for (size_t i = 0; i < N; ++i) {
            auto step = v.strides[i];
            if (step % static_cast<Py_ssize_t>(sizeof(T))) type_error("fractional tensor stride");
            strides_[i] = step / static_cast<Py_ssize_t>(sizeof(T));
            if (shape_[i] <= 1) continue;
            if (step == PY_SSIZE_T_MIN) throw std::overflow_error("tensor stride overflow");
            auto distance = step < 0 ? -step : step;
            auto repetitions = v.shape[i] - 1;
            if (distance > (PY_SSIZE_T_MAX - span) / repetitions)
                throw std::overflow_error("tensor offset overflow");
            span += distance * repetitions;
            if constexpr (!std::is_const_v<E>) axes[count++] = {distance, repetitions};
        }
        if constexpr (!std::is_const_v<E> && N > 0) {
            std::sort(axes.begin(), axes.begin() + count);
            span = sizeof(T);
            for (size_t i = 0; i < count; ++i) {
                if (axes[i].first < span) throw std::invalid_argument("overlapping writable tensor");
                span += axes[i].first * axes[i].second;
            }
        }
    }
    View get() const { return {static_cast<E*>(buffer_.view.buf), shape_, strides_}; }
    pycpp::Tensor<T, N> copy() {
        auto view = get();
        if (view.size() && view.is_contiguous())
            return {shape_, std::vector<T>(view.data(), view.data() + view.size())};
        pycpp::Tensor<T, N> out(shape_);
        if (out.size() && PyBuffer_ToContiguous(out.data(), &buffer_.view, buffer_.view.len, 'C') < 0)
            throw PythonError{};
        return out;
    }
};

// The buffer exporter owns the moved vector. PyMemoryView_FromObject retains
// this exporter for as long as any view (including a slice) still uses it.
template<class T, size_t N> struct TensorOwner {
    using Array = pycpp::Tensor<T, N>;
    PyObject_HEAD
    alignas(Array) unsigned char storage[sizeof(Array)];
    Py_ssize_t shape[N ? N : 1], strides[N ? N : 1];

    Array& array() { return *std::launder(reinterpret_cast<Array*>(storage)); }
    static void destroy(PyObject* obj) {
        reinterpret_cast<TensorOwner*>(obj)->array().~Array();
        PyObject_Del(obj);
    }
    static int get_buffer(PyObject* obj, Py_buffer* v, int flags) {
        auto& self = *reinterpret_cast<TensorOwner*>(obj);
        auto& a = self.array();
        if ((flags & PyBUF_F_CONTIGUOUS) == PyBUF_F_CONTIGUOUS && a.size()) {
            size_t axes = 0;
            for (auto d : a.shape()) axes += d > 1;
            if (axes > 1) {
                PyErr_SetString(PyExc_BufferError, "tensor is not Fortran contiguous");
                return -1;
            }
        }
        // Keep a non-null address even for a buffer with no accessible bytes.
        auto* data = a.size() ? static_cast<void*>(a.data()) : static_cast<void*>(self.storage);
        if (PyBuffer_FillInfo(v, obj, data, a.size() * sizeof(T), 0, flags) < 0) return -1;
        v->format = flags & PyBUF_FORMAT ? const_cast<char*>(tensor_code<T>) : nullptr;
        v->itemsize = sizeof(T);
        if (flags & PyBUF_ND) {
            v->ndim = N;
            v->shape = N ? self.shape : nullptr;
            v->strides = N && (flags & PyBUF_STRIDES) == PyBUF_STRIDES ? self.strides : nullptr;
        }
        return 0;
    }
    static PyObject* make(Array&& a) {
        static_assert(N <= PyBUF_MAX_NDIM && tensor_code<T> != nullptr);
        if (pycpp::detail::elements<T>(a.shape()) != a.size())
            throw std::invalid_argument("invalid or moved-from tensor");
        static PyBufferProcs buffers{get_buffer, nullptr};
        static PyTypeObject type = { PyVarObject_HEAD_INIT(nullptr, 0) };
        if (!type.tp_name) {
            type.tp_name = "_native._TensorStorage";
            type.tp_basicsize = sizeof(TensorOwner);
            type.tp_dealloc = destroy;
            type.tp_as_buffer = &buffers;
            type.tp_flags = Py_TPFLAGS_DEFAULT;
        }
        if (!(type.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&type) < 0) return nullptr;
        auto* owner = PyObject_New(TensorOwner, &type);
        if (!owner) return nullptr;
        static_assert(std::is_nothrow_move_constructible_v<Array>);
        auto& value = *new (owner->storage) Array(std::move(a));
        Py_ssize_t step = sizeof(T);
        for (size_t i = N; i--;) {
            owner->shape[i] = static_cast<Py_ssize_t>(value.shape()[i]);
            owner->strides[i] = step;
            step *= owner->shape[i];
        }
        Owned ref(reinterpret_cast<PyObject*>(owner));
        return PyMemoryView_FromObject(ref.p);
    }
};

template<class T, size_t N> struct Container<pycpp::Tensor<T, N>> {
    using Array = pycpp::Tensor<T, N>;
    static Array read(PyObject* obj) {
        return TensorInput<pycpp::TensorView<const T, N>>(obj).copy();
    }
    static PyObject* write(Array value) {
        return TensorOwner<T, N>::make(std::move(value));
    }
};
} // namespace pycpp_detail
