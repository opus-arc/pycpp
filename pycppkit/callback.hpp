// A raw function pointer has no context argument. Bind one trampoline per
// signature and argument position for the duration of the synchronous call.
#include <tuple>

namespace pycpp_detail {
template<class F> F native_callback(PyObject*) noexcept;
template<class F, size_t Index> class Callback;

template<class R, size_t Index, class... Args>
class Callback<R (*)(Args...), Index> {
    using Function = R (*)(Args...);
    static inline thread_local PyObject* active = nullptr;
    PyObject* previous;
    Function target;

    template<class T>
    static constexpr bool writable = std::is_lvalue_reference_v<T>
        && !std::is_const_v<std::remove_reference_t<T>>;

    template<class V>
    static void update(V& out, PyObject* list) {
#ifndef Py_GIL_DISABLED
        // The usual gradient has unchanged length and exact floats. No Python
        // hooks can run after validation. Reuse the caller's vector storage.
        using T = typename V::value_type;
        if constexpr (std::is_floating_point_v<T>) {
            if (PyList_CheckExact(list) && static_cast<size_t>(PyList_GET_SIZE(list)) == out.size()) {
                auto** items = PySequence_Fast_ITEMS(list);
                size_t i = 0;
                while (i < out.size() && PyFloat_CheckExact(items[i])) ++i;
                if (i == out.size()) {
                    for (i = 0; i < out.size(); ++i) out[i] = static_cast<T>(PyFloat_AS_DOUBLE(items[i]));
                    return;
                }
            }
        }
#endif
        out = from<V>(list);
    }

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
        // Keep a snapshot for Python even if it retains the list after return.
        if constexpr ((writable<Args> || ...)) {
            static_assert(std::is_void_v<R>);
            Owned items[] = {Owned(snapshot(std::forward<Args>(args)))...};
            PyObject* values[sizeof...(Args)];
            for (size_t i = 0; i < sizeof...(Args); ++i) values[i] = items[i].p;
            Owned result(PyObject_Vectorcall(active, values, sizeof...(Args), nullptr));
            if (result.p != Py_None) type_error("update the output list in place and return None");
            // Only the last argument can be a writable vector. Convert it
            // completely before replacing the native value.
            auto& out = std::get<sizeof...(Args)-1>(std::tie(args...));
            update(out, values[sizeof...(Args)-1]);
        } else {
            Owned result(invoke(active, Owned(snapshot(std::forward<Args>(args)))...));
            if constexpr (!std::is_void_v<R>) return from<R>(result.p);
        }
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
