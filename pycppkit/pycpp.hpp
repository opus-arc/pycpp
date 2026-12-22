#pragma once
// Optional interface types for object-preserving APIs. No Python SDK during stub generation.
#include <array>
#include <vector>
#include <tuple>
#include <functional>
#include <limits>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include <cstdint>
#include <cstddef>
#include <utility>

#if !defined(PYCPP_INTERFACE_ONLY) && __has_include(<Python.h>)
#include <Python.h>
#endif

namespace pycpp {
// Use the standard hash whenever available. For tuple-like keys combine
// member hashes in order, including any nested pairs, tuples or arrays.
namespace detail {
template<class T> std::size_t hash_value(const T& value) {
    if constexpr (std::is_invocable_r_v<std::size_t, std::hash<T>, const T&>) {
        return std::hash<T>{}(value);
    } else {
        std::size_t seed = 0;
        auto combine = [&](const auto& item) {
            seed ^= hash_value(item) + 0x9e3779b97f4a7c15ULL + (seed << 6) + (seed >> 2);
        };
        std::apply([&](const auto&... items) { (combine(items), ...); }, value);
        return seed;
    }
}
template<class T> struct Hash {
    std::size_t operator()(const T& value) const { return hash_value(value); }
};
}
template<class K, class V> using unordered_map = std::unordered_map<K, V, detail::Hash<K>>;
template<class K> using unordered_set = std::unordered_set<K, detail::Hash<K>>;
template<class K, class V> using unordered_multimap = std::unordered_multimap<K, V, detail::Hash<K>>;
template<class K> using unordered_multiset = std::unordered_multiset<K, detail::Hash<K>>;

template<class T, std::size_t Width> using Matrix = std::vector<std::array<T, Width>>;

using float16_t = _Float16;
#if defined(__aarch64__) && defined(__clang__)
using bfloat16_t = __bf16;
#endif

namespace detail {
// Bound even the nonzero dimensions of empty shapes so strides fit ptrdiff_t.
template<class T, std::size_t N>
std::size_t elements(const std::array<std::size_t, N>& shape) {
    constexpr auto limit = std::numeric_limits<std::ptrdiff_t>::max() / sizeof(T);
    std::size_t count = 1;
    bool empty = false;
    for (auto dim : shape) {
        if (!dim) empty = true;
        else {
            if (dim > limit / count) throw std::overflow_error("tensor shape is too large");
            count *= dim;
        }
    }
    return empty ? 0 : count;
}
} // namespace detail

// Strides are signed element counts, including for transposes and reversed axes.
// A view borrowed from Python is valid only for the current call.
template<class T, std::size_t Rank> class TensorView {
public:
    using element_type = T;
    using Shape = std::array<std::size_t, Rank>;
    using Strides = std::array<std::ptrdiff_t, Rank>;
    static constexpr std::size_t rank = Rank;
    TensorView(T* data, Shape shape, Strides strides)
        : ptr_(data), shape_(shape), strides_(strides) {}
    // NumPy boolean buffers can contain any nonzero byte. Loading such a
    // byte through a bool lvalue is undefined in C++, so expose the bytes.
    auto data() const noexcept {
        if constexpr (std::is_same_v<T, const bool>)
            return reinterpret_cast<const unsigned char*>(ptr_);
        else return ptr_;
    }
    const Shape& shape() const noexcept { return shape_; }
    const Strides& strides() const noexcept { return strides_; }
    std::size_t size() const { return detail::elements<T>(shape_); }
    bool is_contiguous() const {
        if (!size()) return true;
        std::ptrdiff_t step = 1;
        for (auto i = Rank; i--;) {
            if (shape_[i] > 1 && strides_[i] != step) return false;
            step *= static_cast<std::ptrdiff_t>(shape_[i]);
        }
        return true;
    }
    template<class... I> decltype(auto) operator()(I... indices) const noexcept {
        static_assert(sizeof...(I) == Rank, "wrong number of tensor indices");
        std::array<std::ptrdiff_t, Rank> index{static_cast<std::ptrdiff_t>(indices)...};
        std::ptrdiff_t offset = 0;
        for (std::size_t i = 0; i < Rank; ++i) offset += index[i] * strides_[i];
        if constexpr (std::is_same_v<T, const bool>) return data()[offset] != 0;
        else return ptr_[offset];
    }
    template<class... I> decltype(auto) at(I... indices) const {
        static_assert(sizeof...(I) == Rank, "wrong number of tensor indices");
        std::size_t i = 0;
        if (((static_cast<std::size_t>(indices) >= shape_[i++]) || ...))
            throw std::out_of_range("tensor index out of range");
        return (*this)(indices...);
    }
private:
    T* ptr_;
    Shape shape_;
    Strides strides_;
};

// Contiguous C-order storage. Moving an existing vector in or returning a
// tensor by value transfers its allocation without copying its elements.
template<class T, std::size_t Rank> class Tensor {
    static_assert(!std::is_const_v<T> && !std::is_same_v<T, bool>,
                  "use mutable elements and uint8_t for owned masks");
public:
    using Shape = std::array<std::size_t, Rank>;
    Tensor() : Tensor(Shape{}) {}
    explicit Tensor(Shape shape) : shape_(shape), values_(detail::elements<T>(shape)) {}
    Tensor(Shape shape, std::vector<T> values) : shape_(shape), values_(std::move(values)) {
        if (detail::elements<T>(shape) != values_.size())
            throw std::invalid_argument("tensor shape does not match storage");
    }
    const Shape& shape() const noexcept { return shape_; }
    std::size_t size() const noexcept { return values_.size(); }
    T* data() noexcept { return values_.data(); }
    const T* data() const noexcept { return values_.data(); }
    TensorView<T, Rank> view() noexcept { return {data(), shape_, strides()}; }
    TensorView<const T, Rank> view() const noexcept { return {data(), shape_, strides()}; }
    template<class... I> T& operator()(I... i) noexcept { return view()(i...); }
    template<class... I> const T& operator()(I... i) const noexcept { return view()(i...); }
private:
    typename TensorView<T, Rank>::Strides strides() const noexcept {
        typename TensorView<T, Rank>::Strides result{};
        std::ptrdiff_t step = 1;
        for (auto i = Rank; i--;) {
            result[i] = step;
            step *= static_cast<std::ptrdiff_t>(shape_[i]);
        }
        return result;
    }
    Shape shape_;
    std::vector<T> values_;
};

struct KeyError {};

#if defined(PYCPP_INTERFACE_ONLY) || !__has_include(<Python.h>)
class gil_scoped_release {
public:
    gil_scoped_release();
    ~gil_scoped_release();
    gil_scoped_release(const gil_scoped_release&) = delete;
    gil_scoped_release& operator=(const gil_scoped_release&) = delete;
};
class Int {
public:
    using Handle = void*;
    static Int borrow(Handle);
    static Int take(Handle);
    Handle release() noexcept;
    explicit operator bool() const noexcept;
};
#else
// Opt in around a pure C++ kernel only. The calling thread must hold the GIL.
class gil_scoped_release {
    PyThreadState* state_;
public:
    gil_scoped_release() : state_(PyEval_SaveThread()) {}
    ~gil_scoped_release() { PyEval_RestoreThread(state_); }
    gil_scoped_release(const gil_scoped_release&) = delete;
    gil_scoped_release& operator=(const gil_scoped_release&) = delete;
};
// A strong reference to an exact Python int. No arbitrary objects or cycles.
// Construct, access, copy and destroy only on the interpreter thread with the GIL.
class Int {
    PyObject* value_ = nullptr;
public:
    using Handle = PyObject*;
    Int() noexcept = default;
    static Int take(Handle owned) noexcept {
        Int result;
        result.value_ = owned;
        return result;
    }
    static Int borrow(PyObject* value) noexcept {
        Int result;
        Py_INCREF(value); result.value_ = value;
        return result;
    }
    Int(const Int& other) noexcept : value_(other.value_) { Py_XINCREF(value_); }
    Int(Int&& other) noexcept : value_(other.release()) {}
    Int& operator=(Int other) noexcept {
        std::swap(value_, other.value_);
        return *this;
    }
    ~Int() { Py_XDECREF(value_); }
    explicit operator bool() const noexcept { return value_ != nullptr; }
    PyObject* release() noexcept { return std::exchange(value_, nullptr); }
};
#endif
} // namespace pycpp
