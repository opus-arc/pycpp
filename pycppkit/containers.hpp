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
    Owned(const Owned&) = delete;
    Owned& operator=(const Owned&) = delete;
    ~Owned() { Py_XDECREF(p); }
    PyObject* release() noexcept { return std::exchange(p, nullptr); }
};

template<class Map> struct Mapping {
    static Map read(PyObject* obj) {
        if (!PyDict_Check(obj)) type_error("expected dict");
        // A key or value conversion can call Python and change the dictionary.
        Owned items(PyDict_Items(obj));
        Map result;
        for (Py_ssize_t i = 0; i < PyList_GET_SIZE(items.p); ++i) {
            auto* pair = PyList_GET_ITEM(items.p, i);
            auto key = from<typename Map::key_type>(PyTuple_GET_ITEM(pair, 0));
            auto value = from<typename Map::mapped_type>(PyTuple_GET_ITEM(pair, 1));
            if (!result.emplace(std::move(key), std::move(value)).second)
                throw std::invalid_argument("duplicate map key after conversion");
        }
        return result;
    }
    static PyObject* write(const Map& data) {
        Owned out(PyDict_New());
        for (const auto& entry : data) {
            Owned key(to(entry.first));
            Owned value(to(entry.second));
            if (PyDict_SetItem(out.p, key.p, value.p) < 0) throw PythonError{};
        }
        if (PyDict_Size(out.p) != length(data.size()))
            throw std::invalid_argument("duplicate dict key after conversion");
        return out.release();
    }
};
template<class... A> struct Container<std::map<A...>> : Mapping<std::map<A...>> {};
template<class... A> struct Container<std::unordered_map<A...>> : Mapping<std::unordered_map<A...>> {};

template<class C, bool Set> struct Collection {
    static C read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        C result;
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i) {
            auto value = from<typename C::value_type>(PyTuple_GET_ITEM(items.p, i));
            if constexpr (Set) result.insert(std::move(value));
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
        return Tuple{from<A>(PyTuple_GET_ITEM(obj, I))...};
    }
    static Tuple read(PyObject* obj) {
        if (!PyTuple_Check(obj) || PyTuple_GET_SIZE(obj) != sizeof...(A))
            type_error("expected a tuple of the declared length");
        return read_items(obj, std::index_sequence_for<A...>{});
    }
    static PyObject* write(const Tuple& data) {
        Owned out(PyTuple_New(sizeof...(A)));
        Py_ssize_t i = 0;
        auto put = [&](const auto& item) {
            Owned value(to(item));
            PyTuple_SET_ITEM(out.p, i, value.release());
            ++i;
        };
        std::apply([&](const auto&... items) { (put(items), ...); }, data);
        return out.release();
    }
};

template<class T, size_t N> struct Container<std::array<T, N>> {
    static std::array<T, N> read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        if (PyTuple_GET_SIZE(items.p) != length(N)) type_error("wrong length for std::array");
        std::array<T, N> result{};
        for (size_t i = 0; i < N; ++i) result[i] = from<T>(PyTuple_GET_ITEM(items.p, i));
        return result;
    }
    static PyObject* write(const std::array<T, N>& data) {
        Owned out(PyTuple_New(length(N)));
        for (size_t i = 0; i < N; ++i) {
            Owned value(to(data[i]));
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
    static PyObject* write(const std::optional<T>& value) {
        if (!value) Py_RETURN_NONE;
        return to(*value);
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
