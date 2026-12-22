// Extended value types. Only emitted for modules using these containers.
#include <array>
#include <complex>
#include <deque>
#include <list>
#include <map>
#include <optional>
#include <set>
#include <tuple>
#include <unordered_map>
#include <unordered_set>

namespace pycpp_detail {
struct Owned {
    PyObject* p;
    explicit Owned(PyObject* obj) : p(obj) { if (!p) throw PythonError{}; }
    Owned(Owned&& other) noexcept : p(other.release()) {}
    static Owned borrow(PyObject* obj) { Py_INCREF(obj); return Owned(obj); }
    Owned(const Owned&) = delete;
    Owned& operator=(const Owned&) = delete;
    ~Owned() { Py_XDECREF(p); }
    PyObject* release() noexcept { return std::exchange(p, nullptr); }
};

template<class C> void reserve_entries(C&, size_t) {}
template<class... A> void reserve_entries(std::unordered_map<A...>& values, size_t n) {
    values.reserve(n);
}
template<class... A> void reserve_entries(std::unordered_set<A...>& values, size_t n) {
    values.reserve(n);
}

// Members of a temporary result can donate their storage to Python.
template<class Parent, class T> PyObject* result_item(T& item) {
    if constexpr (std::is_lvalue_reference_v<Parent>) return to(item);
    else return to(std::move(item));
}

template<class Map> struct Mapping {
    static Map read(PyObject* obj) {
        if (!PyDict_Check(obj)) type_error("expected dict");
        Map result;
        reserve_entries(result, PyDict_Size(obj));
        Py_ssize_t index = 0;
        auto add = [&](PyObject* k, PyObject* v) {
            auto key = element<typename Map::key_type>(k, "map key", index);
            auto value = element<typename Map::mapped_type>(v, "map value", index);
            ++index;
            auto size = result.size();
            result.emplace_hint(result.end(), std::move(key), std::move(value));
            if (result.size() == size)
                throw std::invalid_argument("duplicate map key after conversion");
        };
#ifndef Py_GIL_DISABLED
        // Hold the original pairs across conversion callbacks. A dict copy
        // can re-compare colliding keys, and dict.items allocates N tuples.
        std::vector<std::pair<Owned, Owned>> items;
        items.reserve(PyDict_Size(obj));
        Py_ssize_t pos = 0;
        PyObject *k, *v;
        while (PyDict_Next(obj, &pos, &k, &v))
            items.emplace_back(Owned::borrow(k), Owned::borrow(v));
        for (auto& item : items) add(item.first.p, item.second.p);
#else
        Owned items(PyDict_Items(obj));
        for (Py_ssize_t i = 0; i < PyList_GET_SIZE(items.p); ++i) {
            auto* pair = PyList_GET_ITEM(items.p, i);
            add(PyTuple_GET_ITEM(pair, 0), PyTuple_GET_ITEM(pair, 1));
        }
#endif
        return result;
    }
    template<class Entries> static PyObject* write(Entries&& data) {
        Owned out(PyDict_New());
        for (auto& entry : data) {
            Owned key(to(entry.first));
            Owned value(result_item<Entries>(entry.second));
            if (PyDict_SetItem(out.p, key.p, value.p) < 0) throw PythonError{};
        }
        if (PyDict_Size(out.p) != length(data.size()))
            throw std::invalid_argument("duplicate dict key after conversion");
        return out.release();
    }
};
template<class... A> struct Container<std::map<A...>> : Mapping<std::map<A...>> {};
template<class... A> struct Container<std::unordered_map<A...>> : Mapping<std::unordered_map<A...>> {};

// A live map must be copied before any Python allocation can run GC callbacks.
// Keep its iteration order, without allocating and rebuilding a second tree.
template<class... A> PyObject* snapshot(const std::map<A...>& data) {
    using Map = std::map<A...>;
    std::vector<typename Map::value_type> entries;
    entries.reserve(data.size());
    for (const auto& item : data) entries.push_back(item);
    return Mapping<Map>::write(std::move(entries));
}

template<class C, bool Set> struct Collection {
    static C read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        C result;
        reserve_entries(result, PyTuple_GET_SIZE(items.p));
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i) {
            auto value = element<typename C::value_type>(PyTuple_GET_ITEM(items.p, i), Set ? "set" : "sequence", i);
            if constexpr (Set) {
                if (!result.insert(std::move(value)).second)
                    throw std::invalid_argument("duplicate set element after conversion");
            }
            else result.push_back(std::move(value));
        }
        return result;
    }
    static PyObject* write(const C& data) {
        Owned out(Set ? PySet_New(nullptr) : PyList_New(length(data.size())));
        Py_ssize_t i = 0;
        for (auto& entry : data) {
            Owned value(to(entry));
            if constexpr (Set) {
                if (PySet_Add(out.p, value.p) < 0) throw PythonError{};
            } else {
                PyList_SET_ITEM(out.p, i, value.release());
                ++i;
            }
        }
        if constexpr (Set) {
            if (PySet_Size(out.p) != length(data.size()))
                throw std::invalid_argument("duplicate set element after conversion");
        }
        return out.release();
    }
};
template<class... A> struct Container<std::list<A...>> : Collection<std::list<A...>, false> {};
template<class... A> struct Container<std::deque<A...>> : Collection<std::deque<A...>, false> {};
template<class... A> struct Container<std::set<A...>> : Collection<std::set<A...>, true> {};
template<class... A> struct Container<std::unordered_set<A...>> : Collection<std::unordered_set<A...>, true> {};

template<class... A> struct Container<std::tuple<A...>> {
    using Tuple = std::tuple<A...>;
    template<size_t... I> static Tuple read_items(PyObject* obj, std::index_sequence<I...>) {
        return Tuple{element<A>(PyTuple_GET_ITEM(obj, I), "tuple", I)...};
    }
    static Tuple read(PyObject* obj) {
        if (!PyTuple_Check(obj) || PyTuple_GET_SIZE(obj) != sizeof...(A))
            type_error("expected a tuple of the declared length");
        return read_items(obj, std::index_sequence_for<A...>{});
    }
    template<class U> static PyObject* write(U&& data) {
        Owned out(PyTuple_New(sizeof...(A)));
        Py_ssize_t i = 0;
        auto put = [&](auto&& item) {
            Owned value(to(std::forward<decltype(item)>(item)));
            PyTuple_SET_ITEM(out.p, i, value.release());
            ++i;
        };
        std::apply([&](auto&&... items) {
            (put(std::forward<decltype(items)>(items)), ...);
        }, std::forward<U>(data));
        return out.release();
    }
};

template<class T, size_t N> struct Container<std::array<T, N>> {
    static std::array<T, N> read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        if (PyTuple_GET_SIZE(items.p) != length(N)) type_error("wrong length for std::array");
        std::array<T, N> result{};
        for (size_t i = 0; i < N; ++i) result[i] = element<T>(PyTuple_GET_ITEM(items.p, i), "array", i);
        return result;
    }
    template<class U> static PyObject* write(U&& data) {
        Owned out(PyTuple_New(length(N)));
        for (size_t i = 0; i < N; ++i) {
            Owned value(result_item<U>(data[i]));
            PyTuple_SET_ITEM(out.p, i, value.release());
        }
        return out.release();
    }
};

template<class T> struct Container<std::optional<T>> {
    static std::optional<T> read(PyObject* obj) {
        if (obj == Py_None) return std::nullopt;
        return from<T>(obj);
    }
    template<class U> static PyObject* write(U&& value) {
        if (!value) Py_RETURN_NONE;
        return to(*std::forward<U>(value));
    }
};

template<class T> struct Container<std::complex<T>> {
    static std::complex<T> read(PyObject* obj) {
        auto v = PyComplex_AsCComplex(obj);
        if (PyErr_Occurred()) throw PythonError{};
        return {static_cast<T>(v.real), static_cast<T>(v.imag)};
    }
    static PyObject* write(const std::complex<T>& value) {
        return PyComplex_FromDoubles(value.real(), value.imag());
    }
};
} // namespace pycpp_detail
