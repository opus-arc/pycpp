// A span borrows a compatible typed buffer only for the duration of this call.
#include <span>

namespace pycpp_detail {
inline bool torch_input(PyObject* obj) {
    return loaded_type(obj, "torch", "Tensor") || loaded_type(obj, "torch.nn.parameter", "Parameter");
}
inline bool span_input(PyObject* obj) { return PyObject_CheckBuffer(obj) || torch_input(obj); }

// Use the sharing CPU conversion only. Never detach, transfer or cast.
// BF16 has no buffer code. Check the original dtype before viewing its bits.
template<class T> Owned torch_array(PyObject* obj) {
    Owned grad(PyObject_GetAttrString(obj, "requires_grad"));
    if (grad.p != Py_False) type_error("expected a CPU tensor without autograd");
    if constexpr (std::is_same_v<T, __bf16>) {
        auto* torch = PyDict_GetItemString(PyImport_GetModuleDict(), "torch");
        if (!torch) type_error("expected torch.bfloat16");
        Owned dtype(PyObject_GetAttrString(obj, "dtype"));
        Owned bf16(PyObject_GetAttrString(torch, "bfloat16"));
        if (dtype.p != bf16.p) type_error("expected torch.bfloat16");
        Owned u16(PyObject_GetAttrString(torch, "uint16"));
        Owned bits(PyObject_CallMethod(obj, "view", "O", u16.p));
        return Owned(PyObject_CallMethod(bits.p, "numpy", nullptr));
    }
    return Owned(PyObject_CallMethod(obj, "numpy", nullptr));
}

template<class Span> class SpanInput {
    using E = typename Span::element_type;
    using T = typename Span::value_type;
    static constexpr bool writable = !std::is_const_v<E>;
    static constexpr bool bf16 = std::is_same_v<T, __bf16>;
    InputBuffer buffer;
    std::vector<T> copy;
    E* data = nullptr;
    size_t count = 0;

    bool borrow(PyObject* obj) {
        const auto& v = buffer.view;
        using Format = std::conditional_t<bf16, std::uint16_t, T>;
        if (!buffer.open(obj, InputBuffer::flat, false, writable) ||
            reinterpret_cast<std::uintptr_t>(v.buf) % alignof(T)) return false;
        if (!exact_format<Format>(v)) {
            // Boolean buffers can contain any nonzero byte. Do not alias
            // those bytes as C++ bool or write arbitrary bytes into a mask.
            if constexpr (writable || !std::is_same_v<T, unsigned char>) return false;
            if (v.itemsize != 1 || std::strcmp(buffer.format(), "?")) return false;
        }
        data = static_cast<E*>(v.buf);
        count = static_cast<size_t>(v.len) / sizeof(T);
        return true;
    }
public:
    explicit SpanInput(PyObject* obj) {
        if (!PyObject_CheckBuffer(obj) && torch_input(obj)) {
            auto a = torch_array<T>(obj);
            if (!borrow(a.p)) type_error("expected a contiguous CPU buffer of the requested dtype");
        } else if constexpr (bf16) {
            type_error("expected torch.bfloat16");
        } else if (!borrow(obj)) {
            // Preserve the original, checked 1-D sequence conversion. A
            // writable span must never direct writes into temporary storage.
            if constexpr (!writable && std::is_arithmetic_v<T>) {
                if (buffer.view.obj && buffer.view.ndim != 1)
                    type_error("expected a C-contiguous buffer of the requested dtype");
                buffer.close();
                copy = read_vector<std::vector<T>>(obj);
                data = copy.data();
                count = copy.size();
            } else type_error("expected an aligned C-contiguous buffer of the requested dtype and access");
        }
        if constexpr (Span::extent != std::dynamic_extent)
            if (count != Span::extent) throw std::invalid_argument("wrong length for std::span");
    }
    Span get() const { return Span(data, count); }
};
} // namespace pycpp_detail
