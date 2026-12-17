// Embedded only for modules using owner-checked references or member views.
#include <memory>
namespace pycpp_detail {
// One private type per lookup per module. Never trust an assignable module
// attribute to decide whether an object has the required native layout.
struct ReferenceTypes {
    static int traverse(PyObject* m, visitproc visit, void* arg) {
        auto** types = static_cast<PyObject**>(PyModule_GetState(m));
        if (types) {
            auto n = PyModule_GetDef(m)->m_size / sizeof(PyObject*);
            for (size_t i = 0; i < n; ++i) Py_VISIT(types[i]);
        }
        return 0;
    }
    static int clear(PyObject* m) {
        auto** types = static_cast<PyObject**>(PyModule_GetState(m));
        if (types) {
            auto n = PyModule_GetDef(m)->m_size / sizeof(PyObject*);
            for (size_t i = 0; i < n; ++i) Py_CLEAR(types[i]);
        }
        return 0;
    }
    static void free(void* m) { clear(static_cast<PyObject*>(m)); }
};

// Borrow by identity. The Python object keeps its owner alive, never the
// address of a child. Lookup must be pure and keys must never be recycled.
template<class Owner, auto Lookup, size_t Slot> struct KeyRef {
    PyObject_HEAD
    PyObject* owner;
    int key;

    static PyTypeObject* type_of(PyObject* owner) {
        auto** types = static_cast<PyObject**>(PyType_GetModuleState(Py_TYPE(owner)));
        if (!types || !types[Slot]) throw std::runtime_error("reference type unavailable");
        return reinterpret_cast<PyTypeObject*>(types[Slot]);
    }

    static auto find(PyObject* owner, int key) {
        return (Box<Owner>::get(owner).*Lookup)(key);
    }
    static PyObject* make(PyObject* owner, PyObject* arg) {
        int key = integer<int>(arg);
        if (!find(owner, key)) {
            PyErr_SetObject(PyExc_KeyError, arg);
            return nullptr;
        }
        return wrap(owner, key);
    }
    // A selector's arguments (e.g. a position) need not identify the child.
    // Read its stable key once and check that the owner resolves the same object.
    template<class Child> static PyObject* from_pointer(PyObject* owner, Child* child) {
        if (!child) {
            PyErr_SetString(PyExc_ReferenceError, "method returned a null child");
            return nullptr;
        }
        const int key = child->key;
        if (find(owner, key) != child) {
            PyErr_Format(PyExc_ReferenceError, "returned child does not match owner lookup for key %d", key);
            return nullptr;
        }
        return wrap(owner, key);
    }
    static PyObject* wrap(PyObject* owner, int key) {
        auto* type = type_of(owner);
        // The generated reference is a final, fixed-size, non-GC type.
        auto* ref = PyObject_New(KeyRef, type);
        if (!ref) return nullptr;
        Py_INCREF(owner);
        ref->owner = owner;
        ref->key = key;
        return reinterpret_cast<PyObject*>(ref);
    }
    static auto resolve(PyObject* owner, PyObject* arg) {
        auto* type = type_of(owner);
        if (Py_TYPE(arg) != type) {
            PyErr_Format(PyExc_TypeError, "expected %s, got %.200s", type->tp_name, Py_TYPE(arg)->tp_name);
            throw PythonError{};
        }
        auto* ref = reinterpret_cast<KeyRef*>(arg);
        if (ref->owner != owner) {
            // Two live Python views can refer to the same embedded owner.
            if constexpr (Box<Owner>::shareable) {
                if (std::addressof(Box<Owner>::get(ref->owner)) != std::addressof(Box<Owner>::get(owner)))
                    throw std::invalid_argument("reference belongs to a different owner");
            } else throw std::invalid_argument("reference belongs to a different owner");
        }
        auto* target = find(owner, ref->key);
        if (!target) {
            PyErr_Format(PyExc_ReferenceError, "%s key %d was removed", type->tp_name, ref->key);
            throw PythonError{};
        }
        return target;
    }
    static void drop(PyObject* self) {
        Py_DECREF(reinterpret_cast<KeyRef*>(self)->owner);
        auto* type = Py_TYPE(self);
        type->tp_free(self);
        Py_DECREF(type);
    }
    static PyObject* get_key(PyObject* self, void*) {
        return PyLong_FromLong(reinterpret_cast<KeyRef*>(self)->key);
    }
    static PyObject* show(PyObject* self) {
        return PyUnicode_FromFormat("<%s key=%d>", Py_TYPE(self)->tp_name, reinterpret_cast<KeyRef*>(self)->key);
    }
    static PyObject* deny_new(PyTypeObject*, PyObject*, PyObject*) {
        PyErr_SetString(PyExc_TypeError, "get this reference from its owner");
        return nullptr;
    }
    static int publish(PyObject* m, const char* name) {
        static PyGetSetDef props[] = {
            {"key", get_key, nullptr, nullptr, nullptr}, {nullptr}
        };
        static PyType_Slot slots[] = {
            {Py_tp_dealloc, reinterpret_cast<void*>(drop)},
            {Py_tp_new, reinterpret_cast<void*>(deny_new)},
            {Py_tp_getset, props},
            {Py_tp_repr, reinterpret_cast<void*>(show)},
            {0, nullptr}
        };
        const char* base = PyModule_GetName(m);
        if (!base) return -1;
        auto path = std::string(base) + "." + name;
        unsigned flags = Py_TPFLAGS_DEFAULT;
#ifdef Py_TPFLAGS_IMMUTABLETYPE
        flags |= Py_TPFLAGS_IMMUTABLETYPE;
#endif
        PyType_Spec spec{path.c_str(), sizeof(KeyRef), 0, flags, slots};
        auto** types = static_cast<PyObject**>(PyModule_GetState(m));
        if (!types) return -1;
        auto* cls = PyType_FromSpec(&spec);
        if (!cls) return -1;
        Py_XSETREF(types[Slot], cls);
        Py_INCREF(cls);
        if (PyModule_AddObject(m, name, cls) < 0) { Py_DECREF(cls); return -1; }
        return 0;
    }
};
} // namespace pycpp_detail
