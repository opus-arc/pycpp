// Keep the declared tick unit and representation, including integer nanoseconds.
#include <chrono>

namespace pycpp_detail {
template<class Rep, class Period> struct Container<std::chrono::duration<Rep, Period>> {
    using Duration = std::chrono::duration<Rep, Period>;
    static Duration read(PyObject* obj) { return Duration(from<Rep>(obj)); }
    static PyObject* write(Duration value) { return to(value.count()); }
};

template<class Clock, class Duration> struct Container<std::chrono::time_point<Clock, Duration>> {
    using Point = std::chrono::time_point<Clock, Duration>;
    static Point read(PyObject* obj) { return Point(from<Duration>(obj)); }
    static PyObject* write(Point value) { return to(value.time_since_epoch()); }
};
} // namespace pycpp_detail
