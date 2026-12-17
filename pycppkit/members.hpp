// Instantiated only for direct members of an exported owner. The field
// pointers stay internal to the generated translation unit.
#include <memory>
namespace pycpp_detail {
template<class Tag, auto Field> struct MemberField {
    friend constexpr auto field(Tag) noexcept { return Field; }
};

template<class Owner, class Child, class... Fields>
PyObject* view_of(PyObject* self, Child* result, Fields... fields) {
    static_assert(Box<Child>::shareable);
    if (!result) Py_RETURN_NONE;
    auto& owner = Box<Owner>::get(self);
    if (!((std::addressof(owner.*fields) == result) || ...)) {
        PyErr_SetString(PyExc_ReferenceError, "pointer does not refer to a direct member of this owner");
        return nullptr;
    }
    auto** types = static_cast<PyObject**>(PyType_GetModuleState(Py_TYPE(self)));
    if (!types || !types[member_slot<Child>]) throw std::runtime_error("member type unavailable");
    auto* type = reinterpret_cast<PyTypeObject*>(types[member_slot<Child>]);
    auto* obj = Box<Child>::allocate(type);
    if (!obj) return nullptr;
    auto& storage = reinterpret_cast<Box<Child>*>(obj)->storage;
    Py_INCREF(self);
    storage.owner = self;
    storage.target = result;
    return obj;
}
} // namespace pycpp_detail
