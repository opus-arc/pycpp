// A raw function pointer has no context argument. Bind one trampoline per
// signature and argument position for the duration of the synchronous call.
namespace pycpp_detail {
template<class F> F native_callback(PyObject*) noexcept;
template<class F, size_t Index> class Callback;

template<class R, size_t Index, class... Args>
class Callback<R (*)(Args...), Index> {
    using Function = R (*)(Args...);
    static inline thread_local PyObject* active = nullptr;
    PyObject* previous;
    Function target;

    template<class... Items>
    static PyObject* invoke(PyObject* f, const Items&... items) {
        if constexpr (sizeof...(Items) == 0) return PyObject_CallNoArgs(f);
        else if constexpr (sizeof...(Items) == 1) return PyObject_CallOneArg(f, items.p...);
        else {
            PyObject* args[] = {items.p...};
            return PyObject_Vectorcall(f, args, sizeof...(Items), nullptr);
        }
    }

    static R call(Args... args) {
        if (!active || !PyGILState_Check())
            throw std::runtime_error("callback requires the active calling thread and the GIL");
        // Snapshot const references before Python allocation can re-enter an owner.
        Owned result(invoke(active, Owned(snapshot(std::forward<Args>(args)))...));
        if constexpr (!std::is_void_v<R>) return from<R>(result.p);
    }

public:
    explicit Callback(PyObject* f) : previous(active), target(native_callback<Function>(f)) {
        if (target) return;
        if (!PyCallable_Check(f)) type_error("expected a callable for a C++ function pointer");
        // Borrow from the enclosing Python call. A nested call saves this slot.
        active = f;
        target = &call;
    }
    Callback(const Callback&) = delete;
    Callback& operator=(const Callback&) = delete;
    ~Callback() { active = previous; }
    Function get() const noexcept { return target; }
};
} // namespace pycpp_detail
