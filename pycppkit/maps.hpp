// Only emitted for a public map result. Copy into a Python-owned snapshot.
#include <map>
namespace pycpp_detail {
template<class K, class V, class Compare, class Alloc>
PyObject* to(const std::map<K, V, Compare, Alloc>& entries) {
    auto* result = PyDict_New();
    if (!result) return nullptr;
    PyObject* key = nullptr;
    PyObject* value = nullptr;
    try {
        for (const auto& entry : entries) {
            key = to(entry.first);
            if (!key) throw PythonError{};
            value = to(entry.second);
            if (!value || PyDict_SetItem(result, key, value) < 0) throw PythonError{};
            Py_CLEAR(key);
            Py_CLEAR(value);
        }
        if (PyDict_Size(result) != length(entries.size()))
            throw std::invalid_argument("duplicate dict key after conversion");
        return result;
    } catch (...) {
        Py_XDECREF(key);
        Py_XDECREF(value);
        Py_DECREF(result);
        throw;
    }
}
} // namespace pycpp_detail
