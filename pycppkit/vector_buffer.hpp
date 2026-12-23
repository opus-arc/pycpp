// Only for explicitly annotated by-value results. A memoryview (and any
// slices) keeps this private buffer exporter alive until the last release.
namespace pycpp_detail {
template<class T> struct VectorBuffer {
    using V = std::vector<T>;
    PyObject_HEAD
    alignas(V) unsigned char storage[sizeof(V)];
    Py_ssize_t count, stride;

    V& value() { return *std::launder(reinterpret_cast<V*>(storage)); }
    static void destroy(PyObject* obj) {
        reinterpret_cast<VectorBuffer*>(obj)->value().~V();
        PyObject_Del(obj);
    }
    static int get_buffer(PyObject* obj, Py_buffer* view, int flags) {
        auto& self = *reinterpret_cast<VectorBuffer*>(obj);
        void* ptr = self.count ? static_cast<void*>(self.value().data()) : static_cast<void*>(self.storage);
        if (PyBuffer_FillInfo(view, obj, ptr, self.count * self.stride, 0, flags) < 0) return -1;
        view->format = flags & PyBUF_FORMAT ? const_cast<char*>(buffer_format<T>) : nullptr;
        view->itemsize = sizeof(T);
        view->shape = flags & PyBUF_ND ? &self.count : nullptr;
        view->strides = (flags & PyBUF_STRIDES) == PyBUF_STRIDES ? &self.stride : nullptr;
        return 0;
    }
};

template<class T> PyObject* vector_buffer(std::vector<T>&& values) {
    using Owner = VectorBuffer<T>;
    static_assert(buffer_format<T> && std::is_nothrow_move_constructible_v<std::vector<T>>);
    if (values.size() > PY_SSIZE_T_MAX / sizeof(T)) throw std::overflow_error("buffer too large");
    static PyBufferProcs buffers{Owner::get_buffer, nullptr};
    static PyTypeObject type = { PyVarObject_HEAD_INIT(nullptr, 0) };
    if (!type.tp_name) {
        type.tp_name = "_native._VectorBuffer";
        type.tp_basicsize = sizeof(Owner);
        type.tp_dealloc = Owner::destroy;
        type.tp_as_buffer = &buffers;
        type.tp_flags = Py_TPFLAGS_DEFAULT;
#ifdef Py_TPFLAGS_DISALLOW_INSTANTIATION
        type.tp_flags |= Py_TPFLAGS_DISALLOW_INSTANTIATION;
#endif
    }
    if (!(type.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&type) < 0) return nullptr;
    auto* owner = PyObject_New(Owner, &type);
    if (!owner) return nullptr;
    owner->count = static_cast<Py_ssize_t>(values.size());
    owner->stride = sizeof(T);
    new (owner->storage) std::vector<T>(std::move(values));
    Owned ref(reinterpret_cast<PyObject*>(owner));
    return PyMemoryView_FromObject(ref.p);
}
} // namespace pycpp_detail
