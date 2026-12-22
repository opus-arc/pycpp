#pragma once
// Optional interface types for object-preserving APIs. No Python SDK during stub generation.
#include <array>
#include <vector>
#include <tuple>
#include <functional>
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

// Owned values. Tuple keys use the same recursive hash as unordered_map.
template<class K, class V> using dict = unordered_map<K, V>;
template<class T, std::size_t Width> using Matrix = std::vector<std::array<T, Width>>;

struct KeyError {};

#if defined(PYCPP_INTERFACE_ONLY) || !__has_include(<Python.h>)
class Int {
public:
    using Handle = void*;
    static Int borrow(Handle);
    static Int take(Handle);
    Handle release() noexcept;
    explicit operator bool() const noexcept;
};
#else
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
