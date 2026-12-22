// Extra STL conversions are emitted only for interfaces that use them.
#include <bitset>
#include <cstddef>
#include <forward_list>
#include <queue>
#include <stack>
#include <valarray>
#include <variant>

namespace pycpp_detail {
// FIFO lists start at front(). A stack's top is the last Python element,
// just as with list.append/pop. Priority queues export in comparator order.
enum class Order { fifo, lifo, priority };
template<class C, Order order> struct Adaptor {
    static C read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        C result;
        constexpr auto name = order == Order::fifo ? "queue" :
                              order == Order::lifo ? "stack" : "priority_queue";
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i)
            result.push(element<typename C::value_type>(PyTuple_GET_ITEM(items.p, i), name, i));
        return result;
    }
    static PyObject* write(C data) {
        auto n = length(data.size());
        Owned result(PyList_New(n));
        for (Py_ssize_t i = 0; i < n; ++i) {
            auto item = [&]() -> decltype(auto) {
                if constexpr (order == Order::fifo) return data.front();
                else return data.top();
            };
            // vector<bool> may expose a proxy instead of bool&.
            Owned value(to(static_cast<const typename C::value_type&>(item())));
            PyList_SET_ITEM(result.p, order == Order::lifo ? n-1-i : i, value.release());
            data.pop();
        }
        return result.release();
    }
};
template<class... A> struct Container<std::queue<A...>> : Adaptor<std::queue<A...>, Order::fifo> {};
template<class... A> struct Container<std::stack<A...>> : Adaptor<std::stack<A...>, Order::lifo> {};
template<class... A> struct Container<std::priority_queue<A...>> : Adaptor<std::priority_queue<A...>, Order::priority> {};

// Duplicate keys are data. Keep each entry as a separate element in both directions.
template<class C, class Item> struct Multi {
    static C read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        C result;
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i)
            result.insert(element<Item>(PyTuple_GET_ITEM(items.p, i), "multi entry", i));
        return result;
    }
    static PyObject* write(const C& data) {
        Owned result(PyList_New(length(data.size())));
        Py_ssize_t i = 0;
        for (const auto& entry : data) {
            Owned value(to(entry));
            PyList_SET_ITEM(result.p, i, value.release());
            ++i;
        }
        return result.release();
    }
};
template<class K, class... A> struct Container<std::multiset<K,A...>>
    : Multi<std::multiset<K,A...>, K> {};
template<class K, class... A> struct Container<std::unordered_multiset<K,A...>>
    : Multi<std::unordered_multiset<K,A...>, K> {};
template<class K, class V, class... A> struct Container<std::multimap<K,V,A...>>
    : Multi<std::multimap<K,V,A...>, std::pair<K,V>> {};
template<class K, class V, class... A> struct Container<std::unordered_multimap<K,V,A...>>
    : Multi<std::unordered_multimap<K,V,A...>, std::pair<K,V>> {};

template<class T, class A> struct Container<std::forward_list<T,A>> {
    using List = std::forward_list<T,A>;
    static List read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        List result;
        auto pos = result.before_begin();
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i)
            pos = result.insert_after(pos, element<T>(PyTuple_GET_ITEM(items.p, i), "forward_list", i));
        return result;
    }
    static PyObject* write(const List& data) {
        Owned result(PyList_New(0));
        for (const auto& item : data) {
            Owned value(to(item));
            if (PyList_Append(result.p, value.p) < 0) throw PythonError{};
        }
        return result.release();
    }
};

template<class T> struct Container<std::valarray<T>> {
    static std::valarray<T> read(PyObject* obj) {
        Owned items(PySequence_Tuple(obj));
        std::valarray<T> result(static_cast<size_t>(PyTuple_GET_SIZE(items.p)));
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(items.p); ++i)
            result[i] = element<T>(PyTuple_GET_ITEM(items.p, i), "valarray", i);
        return result;
    }
    static PyObject* write(const std::valarray<T>& data) {
        Owned result(PyList_New(length(data.size())));
        for (size_t i = 0; i < data.size(); ++i) {
            Owned value(to(data[i]));
            PyList_SET_ITEM(result.p, i, value.release());
        }
        return result.release();
    }
};

template<> struct Container<std::monostate> {
    static std::monostate read(PyObject* obj) {
        if (obj != Py_None) type_error("expected None");
        return {};
    }
    static PyObject* write(std::monostate) { Py_RETURN_NONE; }
};

template<> struct Container<std::byte> {
    static std::byte read(PyObject* obj) { return std::byte{integer<unsigned char>(obj)}; }
    static PyObject* write(std::byte value) { return to(std::to_integer<unsigned char>(value)); }
};

// Base two avoids truncating wide masks through unsigned long long.
template<size_t N> struct Container<std::bitset<N>> {
    static std::bitset<N> read(PyObject* obj) {
        Owned binary(PyNumber_ToBase(obj, 2));
        Py_ssize_t n;
        auto* bits = PyUnicode_AsUTF8AndSize(binary.p, &n);
        if (!bits) throw PythonError{};
        if constexpr (!N) {
            if (n == 3 && bits[2] == '0') return {};
        }
        if (bits[0] == '-' || static_cast<size_t>(n-2) > N)
            throw std::overflow_error("value outside std::bitset width");
        return std::bitset<N>(bits+2, static_cast<size_t>(n-2));
    }
    static PyObject* write(const std::bitset<N>& data) {
        if constexpr (!N) return PyLong_FromLong(0);
        return PyLong_FromString(data.to_string().data(), nullptr, 2);
    }
};
} // namespace pycpp_detail
