// Conversion of exported values uses the current extension's private type slots.
// A reentrant Python conversion may enter another module on the same thread.
namespace pycpp_detail {
struct ValueScope {
    static inline thread_local PyObject** slots = nullptr;
    PyObject** previous;
    explicit ValueScope(void* state) : previous(slots) {
        if (!state) throw PythonError{};
        slots = static_cast<PyObject**>(state);
    }
    ~ValueScope() { slots = previous; }
    static PyObject* type(size_t index) {
        if (!slots || !slots[index]) throw std::runtime_error("value type unavailable");
        return slots[index];
    }
};

template<class T, size_t Index> struct RecordValue {
    static T read(PyObject* obj) {
        if (reinterpret_cast<PyObject*>(Py_TYPE(obj)) != ValueScope::type(Index))
            type_error("expected an instance of the declared value type");
        return Box<T>::get(obj);
    }
    static PyObject* write(T&& value) {
        return Box<T>::make(reinterpret_cast<PyTypeObject*>(ValueScope::type(Index)), std::move_if_noexcept(value));
    }
    static PyObject* write(const T& value) {
        return Box<T>::make(reinterpret_cast<PyTypeObject*>(ValueScope::type(Index)), value);
    }
};

template<class T, size_t Index> struct EnumValue {
    using Int = std::underlying_type_t<T>;
    static T read(PyObject* obj) {
        if (reinterpret_cast<PyObject*>(Py_TYPE(obj)) != ValueScope::type(Index))
            type_error("expected a member of the declared enum class");
        Owned number(PyObject_GetAttrString(obj, "value"));
        return static_cast<T>(integer<Int>(number.p));
    }
    static PyObject* write(T value) {
        Owned number(to(static_cast<Int>(value)));
        return PyObject_CallOneArg(ValueScope::type(Index), number.p);
    }
};

inline int remember_type(PyObject* module, const char* name, size_t slot) {
    auto** types = static_cast<PyObject**>(PyModule_GetState(module));
    PyObject* type = PyObject_GetAttrString(module, name);
    if (!type) return -1;
    Py_XSETREF(types[slot], type);
    return 0;
}

inline int publish_enum(PyObject* module, const char* name, size_t slot, PyObject* values,
                        const char* owner = nullptr) {
    Owned lib(PyImport_ImportModule("enum"));
    Owned factory(PyObject_GetAttrString(lib.p, "Enum"));
    Owned cls(PyObject_CallFunction(factory.p, "sO", name, values));
    Owned module_name(PyModule_GetNameObject(module));
    if (PyObject_SetAttrString(cls.p, "__module__", module_name.p) < 0) return -1;
    if (owner) {
        Owned parent(PyObject_GetAttrString(module, owner));
        if (!PyType_Check(parent.p)) type_error("invalid nested enum owner");
        Owned path(PyUnicode_FromFormat("%s.%s", owner, name));
        if (PyObject_SetAttrString(cls.p, "__qualname__", path.p) < 0) return -1;
        auto* type = reinterpret_cast<PyTypeObject*>(parent.p);
        if (PyDict_SetItemString(type->tp_dict, name, cls.p) < 0) return -1;
        PyType_Modified(type);
        auto** types = static_cast<PyObject**>(PyModule_GetState(module));
        Py_XSETREF(types[slot], cls.release());
        return 0;
    }
    if (PyObject_SetAttrString(module, name, cls.p) < 0) return -1;
    return remember_type(module, name, slot);
}
} // namespace pycpp_detail
