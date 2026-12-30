// A raw function pointer has no context argument. Bind one trampoline per
// signature and argument position for the duration of the synchronous call.
#include <tuple>
#include <cstring>
#include <memory>

namespace pycpp_detail {
template<class F> F native_callback(PyObject*) noexcept;
template<class F, size_t Index> class Callback;

// Finite differences change very few coordinates per evaluation. Reuse
// immutable floats, never the list handed to Python or a mutable record.
struct FloatSnapshot {
    std::vector<Owned> numbers;
    bool dense = false;

    template<class T> PyObject* list(std::vector<T> values) {
        if (dense) return to(std::move(values));
        const auto n = length(values.size());
        Owned result(PyList_New(n));
        if (numbers.size() != values.size()) {
            numbers.clear();
            numbers.reserve(values.size());
            for (Py_ssize_t i = 0; i < n; ++i) {
                numbers.emplace_back(PyFloat_FromDouble(values[i]));
                Py_INCREF(numbers.back().p);
                PyList_SET_ITEM(result.p, i, numbers.back().p);
            }
            return result.release();
        }
        Py_ssize_t changes = 0;
        for (Py_ssize_t i = 0; i < n; ++i) {
            auto*& item = numbers[i].p;
            double x = values[i], old = PyFloat_AS_DOUBLE(item);
            // Bitwise comparison preserves signed zero and NaN payloads.
            if (std::memcmp(&x, &old, sizeof(x))) {
                Owned replacement(PyFloat_FromDouble(x));
                std::swap(item, replacement.p);
                ++changes;
            }
            Py_INCREF(item);
            PyList_SET_ITEM(result.p, i, item);
        }
        // A dense update stream is cheaper to box directly.
        if (changes > n / 2) {
            dense = true;
            numbers.clear();
        }
        return result.release();
    }
};

template<class R, size_t Index, class... Args>
class Callback<R (*)(Args...), Index> {
    using Function = R (*)(Args...);
    static inline thread_local Callback* active = nullptr;
    Callback* previous;
    PyObject* callable;
    Function target;
    std::unique_ptr<FloatSnapshot> cache;
    bool repeated = false;

    template<class T> PyObject* input(T&& value) {
        using V = std::decay_t<T>;
        if constexpr (sizeof...(Args) == 1 && (std::is_same_v<V, std::vector<double>>
                                               || std::is_same_v<V, std::vector<float>>)) {
            if (value.size() >= 32 && std::exchange(repeated, true)) {
                if (!cache) cache = std::make_unique<FloatSnapshot>();
                return cache->list(std::forward<T>(value));
            }
        }
        return snapshot(std::forward<T>(value));
    }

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
            Owned items[] = {Owned(snapshot(std::forward<Args>(args)))...};
            PyObject* values[sizeof...(Args)];
            for (size_t i = 0; i < sizeof...(Args); ++i) values[i] = items[i].p;
            Owned result(PyObject_Vectorcall(active->callable, values, sizeof...(Args), nullptr));
            // Only the last argument can be a writable vector. Convert it
            // completely before replacing the native value.
            auto& out = std::get<sizeof...(Args)-1>(std::tie(args...));
            auto* list = values[sizeof...(Args)-1];
            if constexpr (std::is_void_v<R>) {
                if (result.p != Py_None) type_error("update the output list in place and return None");
                update(out, list);
            } else {
                auto value = from<R>(result.p);
                update(out, list);
                return value;
            }
        } else {
            [[maybe_unused]] CallbackLifetime<R> lifetime;
            Owned result(invoke(active->callable, Owned(active->input(std::forward<Args>(args)))...));
            if constexpr (!std::is_void_v<R>) return from<R>(result.p);
        }
    }

public:
    explicit Callback(PyObject* f) : previous(active), callable(f), target(native_callback<Function>(f)) {
        if (target) return;
        if (!PyCallable_Check(f)) type_error("expected a callable for a C++ function pointer");
        // Borrow from the enclosing Python call. A nested call saves this slot.
        active = this;
        target = &call;
    }
    Callback(const Callback&) = delete;
    Callback& operator=(const Callback&) = delete;
    ~Callback() { active = previous; }
    Function get() const noexcept { return target; }
    R operator()(Args... args) const { return target(std::forward<Args>(args)...); }
};

// C++ overload resolution chooses the appropriate trampoline or native
// function pointer at the call site. All slots unwind together on exceptions.
template<size_t Index, class... F>
struct CallbackSet : Callback<F, Index>... {
    explicit CallbackSet(PyObject* f) : Callback<F, Index>(f)... {}
    using Callback<F, Index>::operator()...;
};
} // namespace pycpp_detail
