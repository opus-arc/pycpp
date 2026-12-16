#pragma once
// Optional interface types for object-preserving APIs. No Python SDK during stub generation.
#include <cstdint>
#include <cstddef>
#include <utility>

#ifndef PYCPP_INTERFACE_ONLY
#include <Python.h>
#endif

namespace pycpp {
struct KeyError {};

#ifdef PYCPP_INTERFACE_ONLY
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
