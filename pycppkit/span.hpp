// A span borrows a compatible typed buffer only for the duration of this call.
#include <span>

namespace pycpp_detail {
template<class Span> class SpanInput {
    using T = typename Span::value_type;
    InputBuffer buffer;
    std::vector<T> copy;
    const T* data = nullptr;
    size_t count = 0;
public:
    explicit SpanInput(PyObject* obj) {
        const auto& v = buffer.view;
        if (buffer.open(obj, 1) && exact_format<T>(v) &&
            reinterpret_cast<std::uintptr_t>(v.buf) % alignof(T) == 0) {
            data = static_cast<const T*>(v.buf);
            count = static_cast<size_t>(v.shape[0]);
        } else {
            buffer.close();
            copy = read_vector<std::vector<T>>(obj);
            data = copy.data();
            count = copy.size();
        }
        if constexpr (Span::extent != std::dynamic_extent)
            if (count != Span::extent) throw std::invalid_argument("wrong length for std::span");
    }
    Span get() const { return Span(data, count); }
};
} // namespace pycpp_detail
