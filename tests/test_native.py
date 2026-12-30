"""Black-box tests for generated slots and Python-facing signatures."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

CLI = os.environ.get('PYCPP_BIN', 'pycpp')


class Native(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix='pycpp native ')
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.pkg = self.root / 'cpp'
        self.cmd(CLI, 'init', '--no-ide', '--python', sys.executable)
        self.h = self.pkg / 'api.hpp'
        self.c = self.pkg / 'api.cpp'
        self.c.write_text('#include "api.hpp"\n')
        self.stub = self.pkg / '__init__.pyi'

    def cmd(self, *args, fail=False):
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=180)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode != 0, fail, output)
        return output

    def check(self, code):
        self.cmd(sys.executable, '-X', 'dev', '-c', 'import cpp, sys\n' + textwrap.dedent(code))
        ast.parse(self.stub.read_text())

    def test_function_pointers(self):
        self.h.write_text("""
#include <vector>
#include <utility>
using Row = std::vector<double>;
inline double first(const Row& v) { return v.at(0); }
class Sampler {
    using Score = double (*)(const Row&);
public:
    enum class Mode { Once = 3, Twice = 7 };
    static double last(const Row& v) { return v.back(); }
    static bool native(Score fn) { return fn == first || fn == last; }
    static double sample(Score fn, Row data, Mode mode = Mode::Twice, double step = 0.5) {
        double a = fn(data);
        if (mode == Mode::Once) return a;
        data.at(0) += step;
        return a + fn(data);
    }
    template<Mode mode = Mode::Twice>
    static double apply(Score fn, const Row& data, double factor = 1.0) {
        if constexpr (mode == Mode::Once) return fn(data);
        return factor * (fn(data) + fn(data));
    }
    template<Mode mode = Mode::Once, typename Fn>
    static double forward(Fn&& metric, const Row& data) {
        if constexpr (mode == Mode::Twice) return metric(data) * 2;
        return metric(data);
    }
    Mode echo(Mode m) const { return m; }
};
class Transform {
public:
    enum class Mode { Raw, Square };
    template<Mode mode = Mode::Square, typename Operation>
    static Row run(Operation&& op, const Row& data, double scale = 1.0) {
        Row copy = data;
        const double base = op(data);
        copy.at(0) += 1;
        const double next = op(copy);
        if constexpr (mode == Mode::Raw) return {base, next};
        return {scale * base * base, scale * next * next};
    }
    template<Mode mode = Mode::Raw, typename Op>
    static Row repeat(Op&& metric, Row data, int count = 1) {
        for (int i = 0; i < count; ++i) data = run<mode>(metric, data);
        return data;
    }
    template<Mode mode = Mode::Raw, typename Op>
    static Row relay(Op&& metric, const Row& data) {
        return repeat<mode>(std::forward<Op>(metric), data);
    }
};
inline int combine(int (*f)(int), int (*g)(int), int n) { return f(n) - g(n); }
inline void send(void (*f)(int, double), int (*source)()) { f(source(), 2.5); }
inline int pick(int (*f)(int)) { return f(4); }
inline int pick(int x) { return -x; }
""")
        self.check("""
            import array, gc, inspect, unittest, weakref
            raises = unittest.TestCase().assertRaises
            S = cpp.Sampler
            mode = S.Mode
            assert mode.__qualname__ == 'Sampler.Mode'
            assert S().echo(mode.Once) is mode.Once
            assert S.sample(cpp.first, [3, 1]) == 6.5
            assert S.sample(S.last, [3, 1]) == 2
            assert S.native(cpp.first) and S.native(S.last) and not S.native(sum)
            assert S.sample(data=array.array('d',[2, 3]), fn=sum, step=1) == 11
            assert S.sample(sum, [2, 3], mode.Once) == 5
            assert list(inspect.signature(S.sample).parameters) == ['fn','data','mode','step']
            assert S.apply(sum, [1, 2]) == 6 and S.apply(cpp.first, [2], 3) == 12
            assert S.apply(fn=sum, data=[1, 2], mode=mode.Once) == 3
            assert S.apply(sum, [1, 2], 0.5, mode.Twice) == 3
            with raises(TypeError): S.apply(sum, [1], mode=7)
            assert list(inspect.signature(S.apply).parameters) == ['fn','data','factor','mode']
            assert S.forward(sum, [2, 3]) == 5
            assert S.forward(cpp.first, [2, 3], mode.Twice) == 4
            T = cpp.Transform
            assert T.run(sum, [2, 3]) == [25, 36]
            assert T.run(cpp.first, [2, 3], 0.5) == [2, 4.5]
            assert T.run(lambda r: r[0], [2], mode=T.Mode.Raw) == [2, 3]
            assert T.repeat(sum, [2], count=2) == [5, 6]
            assert T.repeat(sum, [2], mode=T.Mode.Square) == [4, 9]
            assert T.relay(lambda v: 2*v[0], [3]) == [6, 8]
            with raises(ZeroDivisionError): T.relay(lambda v: 1/0, [3])
            with raises(TypeError): T.run(sum, [1], mode=mode.Once)
            seen = []
            class Score:
                def __call__(self, data):
                    seen.append(data)
                    assert S.sample(len, [1, 2]) == 4
                    return data[0]
            score = Score()
            ref = weakref.ref(score)
            assert S.sample(score, [3]) == 6.5
            assert seen == [[3], [3.5]] and seen[0] is not seen[1]
            del score
            gc.collect()
            assert ref() is None
            assert cpp.combine(lambda x: x*4, lambda x: x+1, 3) == 8
            result = []
            cpp.send(lambda a, b: result.append((a, b)), lambda: 6)
            assert result == [(6, 2.5)]
            assert cpp.pick(lambda x: x*2) == 8 and cpp.pick(3) == -3
            error = ValueError('from a callback')
            def fail(v): raise error
            with raises(ValueError) as ctx: S.sample(fail, [1])
            assert ctx.exception is error
            for bad in (None, 42, lambda: 4, lambda v: object()):
                with raises(TypeError): S.sample(bad, [1])
            with raises(TypeError): S.sample(sum, [1], mode=3)
            assert S.sample(sum, [1]) == 2.5
        """)
        stub = self.stub.read_text()
        self.assertIn('fn: _Callable[[list[float]], float]', stub)
        self.assertIn('mode: Sampler.Mode = Sampler.Mode.Twice', stub)
        self.assertIn('op: _Callable[[list[float]], float]', stub)
        self.assertIn('mode: Transform.Mode = Transform.Mode.Square', stub)
        self.assertIn('f: _Callable[[int, float], None]', stub)

    def test_selector_overloads_and_scoped_values(self):
        (self.pkg/'internal.hpp').write_text("""
#pragma once
#include <vector>
#include <utility>
namespace engine {
class Reading {
    const double* scale;
    double number;
public:
    Reading(const double& s, double v) : scale(&s), number(v) {}
    double value() const { return *scale * number; }
    friend Reading operator+(Reading a, Reading b) { return {*a.scale, a.number+b.number}; }
    friend Reading operator+(Reading a, double b) { return {*a.scale, a.number+b}; }
    friend Reading operator+(double a, Reading b) { return b+a; }
    friend Reading offset(Reading a, double b) { return a+b; }
};
struct Worker {
    template<class F> static double measure(F&& f, double x) {
        double scale = 3;
        std::vector<Reading> values{{scale,x}};
        const Reading result = f(std::as_const(values));
        return result.value();
    }
};
}
""")
        self.h.write_text("""
#include "internal.hpp"
class Gauge {
public:
    enum class Units { Raw, Scaled };
    enum class Side { Left, Right };
    template<Side side> static int sign(int n = 2) { return side == Side::Left ? -n : n; }
    template<Side side, class F> static double read(F&& f, double x=1) {
        return read<Units::Raw,side>(f,x);
    }
    template<Units units=Units::Raw, Side side=Side::Right, class F>
    static double read(F&& f, double x=1) {
        auto call = [&](const auto& data){ return f(data); };
        double v;
        if constexpr (units == Units::Scaled) v = engine::Worker::measure(call, x);
        else {
            const std::vector<double> data{x};
            v = f(data);
        }
        return side == Side::Left ? -v : v;
    }
};
""")
        self.check("""
            import unittest, inspect
            raises = unittest.TestCase().assertRaises
            G = cpp.Gauge
            L, S = G.Side.Left, G.Units.Scaled
            assert G.sign(side=L) == -2 and G.sign(3,L) == -3
            assert 'side' in inspect.signature(G.sign).parameters
            with raises(TypeError): G.sign()
            with raises(TypeError): G.sign(3)
            with raises(TypeError): G.sign(side=S)
            def first(xs): return xs[0]
            assert G.read(first) == 1 and G.read(first, side=L) == -1
            assert G.read(first, 2, L) == -2
            assert G.read(first, 2, S) == 6 and G.read(first, 2, S, L) == -6
            assert G.read(first, units=S, side=L) == -3
            with raises(TypeError): G.read(first, 2, 0)
            saved = []
            def hold(row):
                x = row[0]
                saved.append(x)
                with raises(TypeError): type(x)()
                assert x.value() == 3
                with raises(ReferenceError): G.read(lambda xs: x, units=S)
                return cpp.offset(1+x, 2)
            assert G.read(hold, units=S) == 12
            with raises(ReferenceError): saved[0].value()
            with raises(ReferenceError): saved[0] + 2
            with raises(ReferenceError): G.read(lambda xs: saved[0], units=S)
            with raises(TypeError): G.read(lambda xs: 1., units=S)
            def fail(row):
                saved.append(row[0])
                raise ValueError('failed')
            with raises(ValueError): G.read(fail, units=S)
            with raises(ReferenceError): cpp.offset(saved[-1], 2)
            assert G.read(first, units=S) == 3
        """)
        self.assertIn('*, side: Gauge.Side', self.stub.read_text())

    def test_optional_output_callback(self):
        self.h.write_text("""
#include <optional>
#include <type_traits>
#include <vector>
using Row = std::vector<double>;
struct Mixer {
    template<class F> static double run(F&& fill, const Row& x) {
        Row out(1);
        using R = decltype(fill(x, out));
        std::optional<double> extra;
        if constexpr (std::is_same_v<R, std::optional<double>>) extra = fill(x, out);
        else fill(x, out);
        return out.at(0) + extra.value_or(0.);
    }
};
""")
        self.check("""
            import unittest
            def fill(x,out):
                out[0] = x[0]*2
                return x[1] if len(x) > 1 else None
            assert cpp.Mixer.run(fill,[3]) == 6
            assert cpp.Mixer.run(fill,[3,4]) == 10
            with unittest.TestCase().assertRaises(TypeError):
                cpp.Mixer.run(lambda x,out:'bad',[1])
        """)

    def test_polymorphic_callback(self):
        (self.pkg/'helper.hpp').write_text("""
struct Helper {
    template<typename F> static double extract(F&& f, const std::vector<Sample>& data) {
        return f(data).reading;
    }
};
""")
        self.h.write_text("""
#pragma once
#include <vector>
#include <utility>
struct Sample { double reading; };
#include "helper.hpp"
using Rows = std::vector<Sample>;
using Numbers = std::vector<double>;
inline Sample score(const Rows& xs) { return xs.at(0); }
inline double score(const Numbers& xs) { return xs.at(0); }
inline bool direct(Sample (*one)(const Rows&), double (*two)(const Numbers&)) {
    return one == static_cast<decltype(one)>(score) && two == static_cast<decltype(two)>(score);
}
class Survey {
public:
    template<class F> static double run(F&& fn, const Numbers& a, const Rows& b) {
        double base = fn(a);
        return base + Helper::extract(std::forward<F>(fn), b);
    }
};
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            sample = cpp.Sample(4)
            def run(f): return cpp.Survey.run(f, [3], [sample])
            assert cpp.direct(cpp.score, cpp.score) and not cpp.direct(cpp.score, sum)
            assert run(cpp.score) == 7
            seen = []
            def read(row):
                seen.append(row)
                if isinstance(row[0], cpp.Sample):
                    assert run(lambda r: r[0]) == 7
                    row[0].reading += 1
                return row[0]
            assert run(read) == 8 and sample.reading == 4
            assert seen[0] == [3.] and seen[1][0].reading == 5
            with raises(TypeError): run(lambda r: 3.)
            error = ValueError('inner')
            def fail(row):
                if isinstance(row[0], cpp.Sample): raise error
                return 1.
            with raises(ValueError) as raised: run(fail)
            assert raised.exception is error and run(cpp.score) == 7
        """)
        stub = self.stub.read_text()
        self.assertIn('def __call__(self, a0: list[Sample], /) -> Sample:', stub)
        self.assertIn('def __call__(self, a0: list[float], /) -> float:', stub)

    def test_float_callback_snapshots(self):
        self.h.write_text("""
#include <vector>
using Row = std::vector<double>;
inline void sample(void (*f)(const Row&), Row row) {
    f(row);
    f(row);
    row.at(0) = -0.0;
    f(row);
    row.push_back(42);
    f(row);
    row.resize(1);
    f(row);
}
""")
        self.check("""
            import math, struct
            nan = struct.unpack('>d', bytes.fromhex('7ff8000000000012'))[0]
            row = [0., nan] + [3.] * 128
            seen = []
            def capture(xs):
                seen.append(xs)
                if len(seen) == 2:
                    xs.clear()
                    cpp.sample(lambda other: other.clear(), row)
            cpp.sample(capture, row)
            assert [len(x) for x in seen] == [130,0,130,131,1]
            assert seen[3][-1] == 42 and seen[0][-1] == seen[2][-1] == 3
            assert math.copysign(1,seen[0][0]) == 1 and math.copysign(1,seen[2][0]) == -1
            assert struct.pack('>d',seen[2][1]) == struct.pack('>d',nan)
            assert len({id(x) for x in seen}) == 5
        """)

    def test_nested_values_and_output_callbacks(self):
        self.h.write_text("""
#include <vector>
using Row = std::vector<double>;
class Survey {
public:
    struct Report {
        struct Count { unsigned n; };
        enum class Unit { Total, Average };
        Row values;
        double score;
        Count count;
    };
    enum class Scale { Single, Double };
    enum class Order { Ascending, Descending };
private:
    template<bool reverse, class F>
    static double measure(F&& f, const Row& values) {
        auto visit = [&](const Row& input) { return f(input); };
        double score = 0;
        score = visit(values);
        return reverse ? -score : score;
    }
public:
    template<Scale scale = Scale::Double, Order order = Order::Ascending, class F, class G>
    static Report report(F&& metric, G&& transform, const Row& source, double bias = 0) {
        Row copy(source.size());
        auto fill = [&](const Row& in, Row& out) { transform(in, out); };
        fill(source, copy);
        double s = measure<order == Order::Descending>(metric, copy);
        if constexpr (scale == Scale::Double) s *= 2;
        return {copy, s + bias, {static_cast<unsigned>(copy.size())}};
    }
    template<class F, class G>
    static double compare(F&& first, G&& second, const Row& row) {
        Row out;
        second(row, out);
        const double score = first(out);
        return score;
    }
};
struct Other { struct Report { int n; }; };
inline std::vector<Survey::Report> batch(Survey::Report x) { return {x}; }
inline Row edit(void (*fill)(const Row&, Row&), const Row& row) {
    Row result(row.size());
    fill(row, result);
    return result;
}
""")
        self.check("""
            import inspect, unittest
            raises = unittest.TestCase().assertRaises
            S = cpp.Survey
            assert not hasattr(cpp, 'Report') and S.Report is not cpp.Other.Report
            assert S.Report.__qualname__ == 'Survey.Report'
            assert S.Report.Count.__qualname__ == 'Survey.Report.Count'
            assert S.Report.Unit.__qualname__ == 'Survey.Report.Unit'
            assert S.Report.Unit.Total.value == 0
            with raises(TypeError): S.Report.new_field = 1
            r = S.Report(values=[1, 2], score=2.5, count=S.Report.Count(2))
            assert cpp.batch(r)[0].count.n == 2
            with raises(TypeError): cpp.batch(cpp.Other.Report(4))
            assert list(inspect.signature(S.report).parameters)[-2:] == ['scale', 'order']
            kept = []
            def triple(row, out):
                out[:] = [3*x for x in row]
                kept.append(out)
                row.clear()
            x = [1, 2]
            a = S.report(sum, triple, x)
            kept[0].clear()
            assert type(a) is S.Report and a.score == 18 and a.count.n == 2
            assert x == [1, 2] and a.values == [3., 6.]
            for scale, factor in ((S.Scale.Single,1),(S.Scale.Double,2)):
                for order, sign in ((S.Order.Ascending,1),(S.Order.Descending,-1)):
                    b = S.report(sum, triple, x, 0.5, scale=scale, order=order)
                    assert b.score == factor*sign*9+0.5
            assert S.compare(sum, triple, x) == 9
            assert cpp.edit(triple, x) == [3., 6.]
            assert cpp.edit(lambda v,g: g.extend([4]), []) == [4.]
            with raises(TypeError): S.report(sum, triple, [], order=S.Scale.Single)
            with raises(TypeError): cpp.edit(lambda v,g: [1], x)
            with raises(TypeError): cpp.edit(lambda v,g: g.append('bad'), x)
            error = LookupError('output')
            def fail(v,g): raise error
            with raises(LookupError) as state: S.report(sum, fail, x)
            assert state.exception is error
            def nested(v,g): g[:] = cpp.edit(triple, v)
            assert cpp.edit(nested, x) == [3., 6.]
        """)
        stub = self.stub.read_text()
        self.assertIn('    class Report:', stub)
        self.assertIn(' -> Survey.Report:', stub)
        self.assertIn('transform: _Callable[[list[float], list[float]], None]', stub)
        self.assertIn('order: Survey.Order = Survey.Order.Ascending', stub)

    def test_computed_defaults(self):
        self.h.write_text("""
struct Scale {
    enum class Mode { A, B };
private:
    template<Mode m> static double scale() { return m == Mode::A ? .25 : .75; }
public:
    template<Mode mode = Mode::A, class F>
    static double apply(F&& f, double x, double factor = scale<mode>()) {
        double y = f(x);
        return y * factor;
    }
    static double check(double factor = scale<Mode::A>(), double offset = .5) {
        return factor + offset;
    }
    int f(int x=1+2) { return x; }
};
inline int next_default() { static int n = 0; return ++n; }
inline int count(int x = next_default()) { return x; }
""")
        self.check("""
            import inspect, unittest
            S = cpp.Scale
            assert S().f() == 3 and S().f(x=5) == 5
            assert S.apply(abs, -4) == 1
            assert S.apply(abs, -4, mode=S.Mode.B) == 3
            assert S.apply(abs, -4, factor=2, mode=S.Mode.B) == 8
            assert S.check() == .75 and S.check(.5, offset=1) == 1.5
            with unittest.TestCase().assertRaisesRegex(TypeError, 'pass factor explicitly'):
                S.check(offset=1)
            assert inspect.signature(S.check).parameters['factor'].default is ...
            assert (cpp.count(), cpp.count(5), cpp.count()) == (1, 5, 2)
        """)
        self.assertIn('factor: float = ...', self.stub.read_text())

    def test_hidden_friends(self):
        self.h.write_text("""
#include <cmath>
#include <stdexcept>
struct Quantity {
    double amount;
    Quantity(double n, double unit = 1) : amount(n * unit) {}
    friend Quantity operator+(Quantity a, Quantity b) { return a.amount+b.amount; }
    friend Quantity operator-(Quantity a, Quantity b) { return a.amount-b.amount; }
    friend Quantity operator-(Quantity a) { return -a.amount; }
    friend Quantity operator*(Quantity a, Quantity b) { return a.amount*b.amount; }
    friend Quantity operator/(Quantity a, Quantity b) {
        if (!b.amount) throw std::domain_error("empty divisor");
        return a.amount/b.amount;
    }
    Quantity& operator+=(const Quantity& rhs) { amount += rhs.amount; return *this; }
    Quantity& operator-=(Quantity rhs) { amount -= rhs.amount; return *this; }
    Quantity& operator*=(const Quantity& rhs) { amount *= rhs.amount; return *this; }
    Quantity& operator/=(const Quantity& rhs) { return *this = *this / rhs; }
    bool operator==(const Quantity& rhs) const { return amount == rhs.amount; }
    friend bool operator<(const Quantity& a, const Quantity& b) { return a.amount < b.amount; }
    friend bool operator>=(Quantity a, Quantity b) { return a.amount >= b.amount; }
    friend Quantity pow(const Quantity& x, double n) { return std::pow(x.amount, n); }
    friend Quantity sqrt(const Quantity& x) { return std::sqrt(x.amount); }
    friend Quantity log(const Quantity& x) { return std::log(x.amount); }
    friend Quantity exp(const Quantity& x) { return std::exp(x.amount); }
    template<class F> static Quantity evaluate(F&& f, const Quantity& x) { return f(x); }
};
struct Mark {
    double n;
    explicit Mark(double amount) : n(amount) {}
    Mark& operator+=(const Mark& rhs) { n += rhs.n; return *this; }
    friend Mark operator+(Mark a, Mark b) { return Mark(a.n+b.n); }
    friend Mark sqrt(const Mark& x) { return Mark(std::sqrt(x.n)); }
};
""")
        self.check("""
            import math, unittest
            raises = unittest.TestCase().assertRaises
            x = cpp.Quantity(2, 2)
            y = cpp.Quantity(2)
            assert (x+y).amount == (x+2).amount == (2+x).amount == 6
            assert (x-y).amount == (x-2.).amount == 2 and (2-x).amount == -2
            assert (x*y).amount == (2*x).amount == (x*2).amount == 8
            assert (x/y).amount == (x/2).amount == 2 and (2./x).amount == 0.5
            assert (-x).amount == -4 and cpp.sqrt(x).amount == 2
            assert math.isclose(cpp.exp(cpp.log(x)).amount, 4)
            assert cpp.Quantity.evaluate(lambda v: v*v+1, x).amount == 17
            with raises(TypeError): cpp.Quantity.evaluate(lambda v: 2., x)
            assert cpp.sqrt(cpp.Mark(9)).n == 3
            with raises(RuntimeError): x/0
            with raises(TypeError): cpp.sqrt(2.)
            with raises(TypeError): cpp.Mark(1) + 1
            with raises(TypeError): x + cpp.Mark(2)
            assert x.__add__('x') is NotImplemented
            assert cpp.pow(x, 2).amount == 16
            assert (x ** 2).amount == 16 and pow(x, 0.5).amount == 2
            with raises(TypeError): 2 ** x
            with raises(TypeError): pow(x, 2, 3)
            assert x == cpp.Quantity(4) and x != 4
            assert y < x and x >= 4 and 3.5 < x and x < 5 and 4 <= x
            with raises(TypeError): x < cpp.Mark(1)
            alias = x
            x += y
            x -= 1
            x *= 2.0
            x /= y
            assert x is alias and alias.amount == 5
            with raises(RuntimeError): x /= 0
            with raises(TypeError): x += 'x'
            assert x is alias and x.amount == 5
            mark = cpp.Mark(1)
            mark += cpp.Mark(2)
            with raises(TypeError): mark += 1
            assert mark.n == 3
        """)
        self.assertIn('def __rtruediv__(self, other: float, /)', self.stub.read_text())
        self.assertIn("def __iadd__(self, other: 'Quantity | float', /) -> 'Quantity':", self.stub.read_text())
        self.assertIn('def sqrt(x: Quantity) -> Quantity:', self.stub.read_text())

    def test_numeric_dictionaries(self):
        self.h.write_text("""
#include "tools/pycpp.hpp"
#include <map>
#include <optional>
#include <cstddef>
using std::map;
using std::tuple;
using std::vector;
using std::size_t;
template<class T> using Rows = map<tuple<int, int>, vector<T>>;
using Counts = map<int, int>;
using Bins = pycpp::unordered_map<tuple<int, int>, vector<int>>;
using Nested = vector<map<int, Rows<std::optional<double>>>>;
inline Counts counts(Counts x) { return x; }
inline Rows<int> positions(const Rows<int>& x) { return x; }
inline Bins bins(Bins x) { return x; }
inline Nested nest(Nested x) { return x; }
inline float single(float x) { return x; }
inline double precise(double x) { return x; }
inline size_t width(size_t x) { return x; }
struct Table {
    Rows<float> weights;
    Counts data;
    const Counts& totals() const { return data; }
};
""")
        self.check("""
            import ctypes, math, unittest
            d = {1: -3, 2: 9}
            rows = {(1, -2): [3, 7, 1], (2, 0): []}
            assert cpp.counts(d) == d and cpp.counts({}) == {}
            assert cpp.positions(rows) == cpp.bins(rows) == rows
            nested = [{7: {(1, 0): [0.5, None, -2.75]}}, {}]
            assert cpp.nest(nested) == nested and cpp.width(2**62) == 2**62
            x = 1.234567890123
            assert cpp.single(x) == ctypes.c_float(x).value and cpp.precise(x) == x
            t = cpp.Table(weights={(3, 9): [x, -0., math.inf]}, data=d)
            assert t.weights[3, 9] == [ctypes.c_float(x).value, -0., math.inf]
            assert math.copysign(1, t.weights[3, 9][1]) == -1
            d.clear()
            assert t.totals() == {1: -3, 2: 9}
            raises = unittest.TestCase().assertRaises
            with raises(TypeError): cpp.positions({(1,): [5]})
            with raises(OverflowError): cpp.bins({(2, 3): [2**62]})
        """)
        stub = self.stub.read_text()
        rows = "dict[tuple[int, int], list[int]]"
        for name in ("positions", "bins"):
            self.assertIn(f"def {name}(x: {rows}) -> {rows}", stub)
        self.assertIn("def counts(x: dict[int, int]) -> dict[int, int]", stub)
        self.assertIn("precise(x: float) -> float", stub)
        self.assertIn("single(x: float) -> float", stub)

    def test_matrix_and_span(self):
        self.h.write_text("""
#include "tools/pycpp.hpp"
#include <complex>
#include <numeric>
#include <span>
using namespace std;
using Points = std::vector<std::array<float, 3>>;
inline Points points(Points x) { return x; }
inline vector<vector<double>> grid(vector<vector<double>> x) { return x; }
inline vector<complex<double>> fft(vector<complex<double>> x) { return x; }
inline vector<array<complex<float>, 2>> bands(vector<array<complex<float>, 2>> x) { return x; }
inline double dot(span<const double> a, span<const double> b) {
    if (a.size() != b.size()) throw invalid_argument("size");
    return inner_product(a.begin(), a.end(), b.begin(), 0.);
}
inline uintptr_t address(span<const double> x) { return reinterpret_cast<uintptr_t>(x.data()); }
inline uintptr_t token_address(span<const int64_t> x) { return reinterpret_cast<uintptr_t>(x.data()); }
inline vector<int> tokens(vector<int> x) { return x; }
class Model {
public:
    int sum(span<const int, 2> x) const { return x[0] + x[1]; }
};
""")
        self.check("""
            import array, struct, unittest
            raises = unittest.TestCase().assertRaises
            buf = array.array('d', [2., 4., 6.])
            assert cpp.address(buf) == buf.buffer_info()[0]
            assert cpp.dot(buf, [1., -1., 2.]) == 10.
            assert cpp.dot(memoryview(buf)[::2], (1, 3)) == 20.
            unaligned = memoryview(b'!' + buf.tobytes())[1:].cast('d')
            assert cpp.dot(unaligned, buf) == 56.
            with raises(ValueError): cpp.dot(buf, [])
            buf.append(7.)
            assert cpp.dot([], []) == 0
            m = cpp.Model()
            assert m.sum(x=[3,4]) == 7
            ints = array.array('i', [1])
            with raises(ValueError): m.sum(ints)
            ints.append(2)
            assert m.sum(ints) == 3
            with raises(OverflowError): m.sum([1, 2**50])
            raw = array.array('f', range(6))
            mat = memoryview(raw).cast('B').cast('f', shape=(2, 3))
            assert cpp.points(mat) == [(0, 1, 2), (3, 4, 5)]
            assert cpp.points([[1., 2., 3.]]) == [(1., 2., 3.)]
            with raises(TypeError): cpp.points(memoryview(raw).cast('B').cast('f', shape=(3, 2)))
            mat.release()
            raw.append(6.)
            assert cpp.grid([[3], [], [1, 2]]) == [[3.], [], [1., 2.]]
            assert cpp.fft([1j, 2-3j]) == [1j, 2-3j]
            try:
                import numpy as np
            except ImportError:
                pass
            else:
                x = np.arange(12, dtype=np.float64)
                ids = np.arange(12, dtype=np.int64)
                assert cpp.token_address(ids) == ids.ctypes.data
                assert cpp.tokens(ids[::-3]) == ids[::-3].tolist()
                with raises(OverflowError): cpp.tokens(np.array([2**50, 0], dtype='i8')[::-1])
                assert cpp.address(x) == x.ctypes.data
                assert cpp.dot(x, x) == 506.
                for v in (x.reshape(4, 3), x.reshape(4, 3)[:, ::-1], x.astype('>f8').reshape(4, 3)):
                    assert cpp.grid(v) == v.tolist()
                    assert cpp.points(v.astype('f')) == list(map(tuple, v))
                assert cpp.grid(np.empty((3,0))) == [[], [], []]
                assert cpp.grid(np.empty((0,3))) == []
                assert cpp.grid(x.reshape(3,4).T) == x.reshape(3,4).T.tolist()
                z = np.array([2+4j, 1-1j], dtype=np.complex128)
                assert cpp.fft(z) == z.tolist()
                assert cpp.bands(z.astype('F').reshape(1, 2)) == [tuple(z)]
        """)
        for decl in ('std::span<bool> x', 'std::span<const int> output()',
                     'struct Bad { Bad(std::span<const int> x); }'):
            self.h.write_text('#include <span>\n' + (('void input('+decl+')') if decl.endswith(' x') else decl) + ';')
            self.assertIn('span<const T>', self.cmd(CLI, 'sync', fail=True))

    def test_span_and_vector_buffers(self):
        self.h.write_text("""
#include <array>
#include <complex>
#include <cstdint>
#include <span>
#include <vector>
#include <stdexcept>
using namespace std;
inline uintptr_t address(span<const float> x) { return reinterpret_cast<uintptr_t>(x.data()); }
inline size_t count(span<const float> x) { return x.size(); }
inline void put(span<float, 4> x, float v) { x[2] = v; }
inline void fail(span<float> x) { throw invalid_argument("fail"); }
inline void write_byte(span<byte> x) { if (!x.empty()) x.front() = byte{0xff}; }
inline bool mask(span<const uint8_t, 1> x) { return x[0] != 0; }
inline array<size_t, 3> dims(array<size_t, 3> x) { return x; }
inline vector<uint16_t> ids(vector<uint16_t> x) { return x; }
inline uintptr_t token(span<const uint64_t> x) { return reinterpret_cast<uintptr_t>(x.data()); }
inline float half_value(span<const _Float16, 1> x) { return x[0]; }
inline void write_half(span<_Float16, 1> x) { x[0] = 0.75f; }
inline float brain(span<const __bf16, 1> x) { return x[0]; }
inline complex<float> first(span<const complex<float>, 1> x) { return x[0]; }
inline vector<float> regular(vector<float> x) { return x; }
[[clang::annotate("pycpp:buffer")]]
inline vector<_Float16> halves(vector<_Float16> x) { return x; }
[[clang::annotate("pycpp:buffer")]]
inline vector<complex<double>> signal(vector<complex<double>> x) { return x; }
class Source {
    uintptr_t last_ = 0;
public:
    uintptr_t last() const { return last_; }
    [[clang::annotate("pycpp:buffer")]]
    vector<float> take(vector<float> x) {
        last_ = reinterpret_cast<uintptr_t>(x.data());
        return x;
    }
};
""")
        self.check("""
            from array import array
            import ctypes, gc, unittest
            raises = unittest.TestCase().assertRaises
            a = array('f', [1., 2., 3., 4.])
            m = memoryview(a).cast('B').cast('f', (2, 2))
            assert cpp.address(m.toreadonly()) == a.buffer_info()[0] and cpp.count(m) == 4
            cpp.put(m, 7.)
            assert a[2] == 7. and cpp.count([]) == 0
            f = (ctypes.c_float * 4)(1, 2, 3, 4)
            assert cpp.address(f) == ctypes.addressof(f)
            cpp.put(f, -2)
            assert f[2] == -2
            with raises((BufferError, ValueError, TypeError)): cpp.put(m.toreadonly(), 0)
            m.release()
            for bad in (list(a), array('d', a), memoryview(a)[::-1],
                        memoryview(bytearray(17))[1:].cast('f')):
                with raises(TypeError): cpp.put(bad, 0)
            with raises(ValueError): cpp.fail(a)
            with raises(ValueError): cpp.put(array('f', [1]), 0)
            assert a.tolist() == [1., 2., 7., 4.]
            a.append(5.)
            b = bytearray(b'c')
            cpp.write_byte(b)
            assert b == bytes([255])
            with raises((BufferError, TypeError)): cpp.write_byte(b'c')
            assert cpp.dims(array('Q', [3, 4, 5])) == (3, 4, 5)
            with raises(TypeError): cpp.dims(array('Q', [1, 2]))
            assert type(cpp.regular(a)) is list
            src = cpp.Source()
            empty = src.take([])
            assert empty.shape == (0,) and empty.nbytes == 0
            v = src.take(a)
            assert isinstance(v, memoryview) and v.shape == (5,) and v.format == 'f'
            assert not v.readonly and v.strides == (4,) and v.tolist() == list(a)
            assert src.last() == ctypes.addressof(ctypes.c_float.from_buffer(v))
            assert cpp.address(v) == src.last() != a.buffer_info()[0]
            with raises(TypeError): type(v.obj)()
            tail = v[1:]
            v.release()
            del v, src
            gc.collect()
            cpp.put(tail, -2.)
            assert tail.tolist() == [2., 7., -2., 5.] and a[3] == 4.
            assert cpp.halves([0.5, 1.]).format == 'e'
            try:
                import numpy as np
            except ImportError:
                pass
            else:
                x = np.arange(24, dtype='f').reshape(2, 2, 2, 3)
                assert cpp.address(x) == x.ctypes.data and cpp.count(x) == x.size
                assert cpp.count(np.empty((2,0), dtype='f')) == 0
                with raises(TypeError): cpp.count(x.T)
                with raises(TypeError): cpp.put(np.zeros((2,2), dtype='>f4'), 1.)
                with raises(TypeError): cpp.put(np.zeros((2,2), dtype='f').T, 1.)
                assert cpp.dims(np.arange(3, dtype='uint64')[::-1]) == (2, 1, 0)
                ids = np.array([0, 65535, 1024], dtype='uint16')
                assert cpp.ids(ids[::-1]) == ids[::-1].tolist()
                for fmt in ('Q', 'L'):
                    u = np.arange(8, dtype=fmt)
                    assert cpp.token(u) == u.ctypes.data
                for val in (0,1,2,255):
                    assert cpp.mask(np.array([val], dtype='u1').view('?')) == bool(val)
                fp = np.array([1.25], dtype='f2')
                assert cpp.half_value(fp) == 1.25
                cpp.write_half(fp)
                assert fp[0] == 0.75
                with raises(TypeError): cpp.brain(fp.view('H'))
                half = np.arange(6, dtype='f2')[::-2]
                np.testing.assert_array_equal(np.asarray(cpp.halves(half)), half)
                assert cpp.first(np.array([2+1j], dtype='c8')) == 2+1j
                z = np.array([1+2j, 3-4j], dtype='c16')
                np.testing.assert_array_equal(np.asarray(cpp.signal(z)), z)
                try:
                    import torch
                except ImportError:
                    pass
                else:
                    t = torch.arange(4, dtype=torch.float32).reshape(2,2)
                    assert cpp.address(t) == t.data_ptr()
                    cpp.put(t, 12)
                    assert t[1,0].item() == 12
                    with raises(TypeError): cpp.put(t.T, 8)
                    with raises(TypeError): cpp.address(t.requires_grad_())
                    assert cpp.brain(torch.tensor([1.5], dtype=torch.bfloat16)) == 1.5
                    with raises(TypeError): cpp.brain(torch.tensor([1], dtype=torch.uint16))
        """)
        self.assertIn('def take(self, /, x: list[float]) -> memoryview:', self.stub.read_text())

    def test_buffer_requires_owned_numeric_vector(self):
        for t in ('const std::vector<int>&', 'std::vector<bool>', 'std::vector<std::vector<int>>',
                  'double', 'std::vector<int>*'):
            self.h.write_text('#include <vector>\n[[clang::annotate("pycpp:buffer")]] '+t+' get();')
            self.assertIn('numeric std::vector<T> returned by value', self.cmd(CLI, 'sync', fail=True))

    def test_time_and_text(self):
        self.h.write_text("""
#include <chrono>
#include <vector>
#include <filesystem>
#include <string>
#include <map>
namespace tm_units = std::chrono;
using Moments = std::vector<tm_units::time_point<tm_units::system_clock, tm_units::nanoseconds>>;
using Deltas = std::map<int, tm_units::duration<double, std::milli>>;
inline Moments times(Moments x) { return x; }
inline Deltas durations(Deltas x) { return x; }
inline tm_units::milliseconds ms(tm_units::milliseconds x) { return x; }
inline std::wstring wide(std::wstring x) { return x; }
inline std::u16string utf16(std::u16string x) { return x; }
inline std::u32string utf32(std::u32string x) { return x; }
inline std::u8string utf8(std::u8string x) { return x; }
inline std::vector<std::filesystem::path> paths(std::vector<std::filesystem::path> x) { return x; }
""")
        self.check("""
            from pathlib import Path
            import unittest
            ticks = [-1, 0, 1701234567890123456]
            assert cpp.times(ticks) == ticks and cpp.ms(-5) == -5
            assert cpp.durations({3: 0.125}) == {3: 0.125}
            with unittest.TestCase().assertRaises(OverflowError): cpp.ms(2**66)
            for s in ('', chr(0xfeff) + '汉字𝄞' + chr(0) + '🎹'):
                for fn in (cpp.wide, cpp.utf8, cpp.utf16, cpp.utf32):
                    assert fn(s) == s
            assert cpp.paths([Path('音符/测试'), 'x']) == ['音符/测试', 'x']
            with unittest.TestCase().assertRaises(ValueError): cpp.paths(['a' + chr(0) + 'b'])
        """)

    def test_bulk_conversion(self):
        self.h.write_text("""
#include "tools/pycpp.hpp"
#include <map>
#include <vector>
using Ids = std::vector<int>;
using Handles = std::vector<pycpp::Int>;
inline Handles keep(Handles data) { return data; }
inline Handles invalid() { return Handles(1); }
inline Ids ids(Ids x) { return x; }
inline std::vector<unsigned> keys(std::vector<unsigned> x) { return x; }
inline std::vector<double> scores(std::vector<double> x) { return x; }
inline std::vector<bool> flags(std::vector<bool> x) { return x; }
inline std::map<int,int> table(std::map<int,int> x) { return x; }
inline std::vector<std::pair<int,int>> pairs(std::vector<std::pair<int,int>> x) { return x; }
""")
        self.check("""
            import array, math, unittest
            raises = unittest.TestCase().assertRaises
            values = [0, -1, 2**30, -2**31, 2**31-1]
            assert cpp.ids(values) == cpp.ids(tuple(values)) == values
            assert cpp.ids(iter(values)) == values and cpp.ids([]) == []
            huge = 10**80
            before = sys.getrefcount(huge)
            copy = cpp.keep([huge, huge])
            assert copy[0] is copy[1] is huge and sys.getrefcount(huge) == before + 2
            del copy
            with raises(TypeError): cpp.keep([huge, True])
            with raises(ValueError): cpp.invalid()
            assert sys.getrefcount(huge) == before
            # The direct loop adds the failing index just once on its way out.
            for fn, data, where in (
                (cpp.ids, [1, 2, 2**31], 'vector[2]'),
                (cpp.scores, (1., 10**400), 'vector[1]'),
                (cpp.pairs, [(0, 0), (2, 2**70)], 'vector[1] -> pair[1]'),
            ):
                with raises(OverflowError) as err: fn(data)
                assert where in str(err.exception), err.exception
            assert cpp.flags([True, False]) == [True, False]
            with raises(TypeError): cpp.flags([True, 0])
            for code in 'ilq':
                buf = array.array(code, values)
                assert cpp.ids(buf) == cpp.ids(memoryview(buf).toreadonly()) == values
                assert cpp.ids(memoryview(buf)[::-1]) == values[::-1]
                buf.append(7)  # No leaked buffer export.
            assert cpp.ids(b'abc') == [97, 98, 99]
            assert cpp.keys(array.array('Q', [0, 2**32-1])) == [0, 2**32-1]
            for x in (array.array('q', [-1]), array.array('Q', [2**32])):
                with raises(OverflowError): cpp.keys(x)
                x.append(0)
            for x in (-2**31-1, 2**31):
                with raises(OverflowError): cpp.ids(array.array('q', [7, x]))
                with raises(OverflowError): cpp.ids([7, x])
            unaligned = memoryview(b'!' + array.array('i', values).tobytes())[1:].cast('i')
            assert cpp.ids(unaligned) == values
            assert cpp.ids(memoryview(b'').cast('i')) == []
            assert cpp.scores([1, 2., -3]) == [1., 2., -3.]
            for code in 'fd':
                out = cpp.scores(array.array(code, [-0., 1.25, float('inf'), float('nan')]))
                assert math.copysign(1, out[0]) == -1 and math.isnan(out[-1])
                assert out[1:3] == [1.25, float('inf')]
            class Reverse(array.array):
                def __iter__(self): return reversed(self.tolist())
            class Other(list):
                def __iter__(self): return iter((7, 9))
            assert cpp.ids(Reverse('i', values)) == values[::-1]
            assert cpp.ids(Other(values)) == [7, 9]
            for data in ([i%257 for i in range(4096)], [1]*2048 + [-1, 1000000]):
                result = cpp.ids(data)
                assert result == data and result is not data
                assert type(result) is list and all(type(i) is int for i in result)
            class Mutate:
                def __index__(self):
                    calls.append(1)
                    source.clear()
                    return 42
                def __float__(self): return float(self.__index__())
            for fn, source, expected in [
                (cpp.ids, [8, Mutate(), 7], [8, 42, 7]),
                (cpp.scores, [0., Mutate(), 7.], [0., 42., 7.]),
                (cpp.pairs, [(1, 2), (3, Mutate()), (5, 6)], [(1, 2), (3, 42), (5, 6)]),
                (cpp.table, {1: 2, 3: Mutate(), 5: 6}, {1: 2, 3: 42, 5: 6}),
            ]:
                calls = []
                assert fn(source) == expected and not source and calls == [1]
            class Key:
                compare = True
                def __init__(self, i): self.i = i
                def __hash__(self): return 1
                def __eq__(self, other):
                    if not self.compare: raise AssertionError("re-hashed the input")
                    return self is other
                def __index__(self): return self.i
            sparse = {Key(i): i for i in range(128)}
            for k in list(sparse)[10:]: del sparse[k]
            Key.compare = False
            assert cpp.table(sparse) == {i: i for i in range(10)}
            Key.compare = True
            with raises(ValueError): cpp.table({Key(1): 2, 1: 3})
            try:
                import numpy as np
            except ImportError:
                pass
            else:
                for dtype in (np.int32, np.int64, '>i4'):
                    x = np.array(values, dtype=dtype)
                    assert cpp.ids(x) == values and cpp.ids(x[::2]) == values[::2]
                with raises(OverflowError): cpp.ids(np.array([2**31], dtype=np.int64))
                u = np.array([0, 7, 2**32-1], dtype=np.uint32)
                assert cpp.keys(u) == u.tolist() and cpp.keys(u[::-1]) == u[::-1].tolist()
                with raises(TypeError): cpp.keys(np.array([7], dtype=np.int32))
                class Reversed(np.ndarray):
                    def __iter__(self): return iter(self.tolist()[::-1])
                assert cpp.ids(np.array(values).view(Reversed)) == values[::-1]
        """)

    def test_owner_and_constructor_paths(self):
        (self.pkg/'nodes.hpp').write_text('struct Node { int key; };\n')
        self.h.write_text("""
#include "nodes.hpp"
#include <vector>
class Chain {
    std::vector<Node> nodes;
public:
    Chain(int k) : nodes{{k}} {}
    [[clang::annotate("pycpp:lookup")]]
    Node* find(int key) { return nodes.size() && nodes[0].key == key ? &nodes[0] : nullptr; }
    int read(const Node* p) { return p->key; }
    void grow() { nodes.reserve(1000); }
    void clear() { nodes.clear(); }
    int apply(Node* p, const std::vector<int>& data) { return p->key + data.at(0); }
};
""")
        self.check("""
            import gc, unittest
            raises = unittest.TestCase().assertRaises
            cls = cpp.Chain
            for obj in (cls(2), cls(*(2,)), cls.__new__(cls, 2), type.__call__(cls, 2)):
                ref = obj.find(2)
                obj.grow()
                assert obj.read(ref) == 2
                with raises(ValueError): cls(2).read(ref)
                with raises(TypeError): obj.read(2)
                obj.clear()
                with raises(ReferenceError): obj.read(ref)
            assert cls(k=1).find(1).key == 1
            assert cls.__new__(cls, k=1).find(1).key == 1
            with raises(TypeError): cls(1, 2)
            class Reenter:
                def __index__(self):
                    obj.clear()
                    return 1
            obj = cls(4)
            ref = obj.find(4)
            with raises(ReferenceError): obj.apply(ref, [0, 1, Reenter()])
            class Recursive:
                def __index__(self):
                    cls(self)
                    return 1
            with raises(RecursionError): cls(Recursive())
            assert cls(5).find(5).key == 5
            gc.collect()
        """)

    def test_overloaded_constructors(self):
        self.h.write_text("""
#include <vector>
#include <stdexcept>
class Buffer {
    int length = 0;
    Buffer(const Buffer&) = delete;
public:
    Buffer(int width, int height) : length(width * height) {
        if (length < 0) throw std::invalid_argument("negative size");
    }
    Buffer() = default;
    explicit Buffer(const std::vector<int>& items) : length(items.size()) {}
    int size() const { return length; }
};
struct Plain {};
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            assert len(cpp.Buffer()) == 0
            assert len(cpp.Buffer([4, 8, 9])) == 3
            assert len(cpp.Buffer(iter([4, 8]))) == 2
            assert len(cpp.Buffer(2, 3)) == 6
            with raises(TypeError): cpp.Buffer(1, 2, 3)
            assert len(cpp.Buffer(items=[1])) == 1
            with raises(TypeError): cpp.Buffer(None)
            with raises(TypeError): cpp.Buffer([None])
            with raises(OverflowError): cpp.Buffer([2**90])
            with raises(ValueError): cpp.Buffer(-1, 2)
            assert type(cpp.Plain()) is cpp.Plain
            with raises(TypeError): cpp.Plain(0)
        """)
        stub = self.stub.read_text()
        self.assertEqual(stub.count('from typing import overload as _overload'), 1)
        self.assertEqual(stub.count('@_overload'), 3)
        self.assertIn('def __init__(self, /) -> None', stub)
        self.assertIn('def __init__(self, /, items: list[int]) -> None', stub)
        self.assertIn('def __init__(self, /, width: int, height: int) -> None', stub)
        self.h.write_text('struct Bad { Bad(int* i); Bad(double d); };')
        self.assertIn('unsupported type', self.cmd(CLI, 'sync', fail=True))
        self.assertEqual(self.stub.read_text(), stub)
        self.h.write_text('struct Single { Single() = default; };')
        self.check('assert type(cpp.Single()) is cpp.Single')
        self.assertNotIn('_overload', self.stub.read_text())

    def test_map_results(self):
        self.h.write_text(r"""
#include <map>
#include <string>
#include <utility>
#include <vector>
class Frequencies {
    std::map<std::pair<int, int>, int> counts;
public:
    Frequencies() = default;
    explicit Frequencies(const std::vector<int>& values) {
        for (size_t i = 1; i < values.size(); ++i) ++counts[{values[i-1], values[i]}];
    }
    const std::map<std::pair<int, int>, int>& frequencies() const { return counts; }
};
inline std::map<std::pair<int, int>, int> pairs() { return {{{2, 1}, 1}, {{1, 2}, 2}}; }
inline std::map<int, std::string> bad_value() { return {{1, "ok"}, {2, "\xff"}}; }
inline std::map<std::string, int> bad_key() { return {{"\xff", 1}}; }
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            assert cpp.Frequencies().frequencies() == {}
            assert cpp.Frequencies([9]).frequencies() == {}
            f = cpp.Frequencies([1, 2, 1, 2])
            counts = f.frequencies()
            assert type(counts) is dict
            assert counts == cpp.pairs() == {(1, 2): 2, (2, 1): 1}
            assert list(counts) == [(1, 2), (2, 1)]
            counts.clear()
            assert f.frequencies() == cpp.pairs()
            assert cpp.Frequencies([-1, -1, -1]).frequencies() == {(-1, -1): 2}
            with raises(UnicodeDecodeError): cpp.bad_value()
            with raises(UnicodeDecodeError): cpp.bad_key()
        """)
        stub = self.stub.read_text()
        self.assertIn('def frequencies(self, /) -> dict[tuple[int, int], int]', stub)
        self.assertIn('def pairs() -> dict[tuple[int, int], int]', stub)

    def test_direct_member_pointers(self):
        (self.pkg / 'part.hpp').write_text('struct Part { int key; };\ninline int tracks = 0;\n')
        self.h.write_text("""
#include "part.hpp"
#include <string>
inline int live_tracks() { return tracks; }
class Track {
    int level = 0;
    Part stored{7};
    Track(const Track&) = delete;
public:
    Track() { ++tracks; }
    ~Track() { --tracks; }
    void set_level(int value) { level = value; }
    int get_level() { return level; }
    std::string str() const { return std::to_string(level); }
    [[clang::annotate("pycpp:lookup")]]
    Part* part(int key) { return key == 7 ? &stored : nullptr; }
    int check(Part* p) { return p->key; }
};
class Mixer {
    Track left, right;
public:
    Track* first() { return &left; }
    Track* select(int index) {
        if (index == 0) return &left;
        if (index == 1) return &right;
        if (index == 2) { static Track foreign; return &foreign; }
        return nullptr;
    }
};
class Studio {
    Mixer mixer;
public:
    Mixer* open() { return &mixer; }
};
""")
        self.check("""
            import gc, unittest
            raises = unittest.TestCase().assertRaises
            studio = cpp.Studio()
            assert cpp.live_tracks() == 2
            before = sys.getrefcount(studio)
            mixer = studio.open()
            assert type(mixer) is cpp.Mixer and sys.getrefcount(studio) == before + 1
            t = mixer.first()
            assert type(t) is cpp.Track
            t.set_level(10)
            assert str(mixer.select(0)) == "10" and mixer.select(1).get_level() == 0
            assert mixer.select(3) is None
            with raises(ReferenceError): mixer.select(2)
            assert cpp.live_tracks() == 3  # Includes the static foreign object.
            ref = t.part(7)
            assert mixer.select(0).check(ref) == 7
            with raises(ValueError): mixer.select(1).check(ref)
            with raises(ValueError): cpp.Track().check(ref)
            with raises(ValueError): cpp.Mixer().first().check(ref)
            del mixer, t
            gc.collect()
            assert sys.getrefcount(studio) == before + 1
            del ref
            gc.collect()
            assert sys.getrefcount(studio) == before
            t = studio.open().first()
            del studio
            gc.collect()
            t.set_level(22)
            assert t.get_level() == 22
            for _ in range(1000):
                t = cpp.Studio().open().first()
                t.set_level(3)
            assert cpp.live_tracks() == 3
            del t
            gc.collect()
            assert cpp.live_tracks() == 1
        """)
        self.assertIn('def first(self, /) -> Track | None', self.stub.read_text())
        for field in ('Track* ptr;', 'const Track track;', 'Track a[2];'):
            self.h.write_text('class Track {}; class Studio { ' + field +
                              ' public: Track* get_track(); };')
            self.assertIn('direct member', self.cmd(CLI, 'sync', fail=True))
        self.h.write_text('class Track {}; class Studio { Track t; public: const Track* get_track(); };')
        self.assertIn('const pointer', self.cmd(CLI, 'sync', fail=True))

    def test_recursive_containers(self):
        self.h.write_text(r"""
#include <array>
#include <complex>
#include <deque>
#include <list>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <vector>
using Positions = std::map<std::pair<int, int>, std::vector<int>>;
class Index {
    Positions entries;
public:
    using Table = Positions;
    explicit Index(const Table& input) : entries(input) {}
    const Table& data() const { return entries; }
};
inline std::vector<std::pair<int, std::vector<bool>>> flags(
    std::vector<std::pair<int, std::vector<bool>>> x) { return x; }
inline std::unordered_map<std::string, std::list<std::optional<int>>> by_name(
    const std::unordered_map<std::string, std::list<std::optional<int>>>& x) { return x; }
inline std::tuple<std::set<int>, std::array<double, 2>, std::complex<double>, char> sample(
    std::tuple<std::set<int>, std::array<double, 2>, std::complex<double>, char> input) { return input; }
inline std::deque<std::unordered_set<std::string>> groups(
    std::deque<std::unordered_set<std::string>> entries) { return entries; }
inline std::map<std::tuple<int, bool>, std::vector<std::map<std::string, long double>>> deep(
    const std::map<std::tuple<int, bool>, std::vector<std::map<std::string, long double>>>& x) { return x; }
inline std::map<int, std::vector<std::string>> bad() { return {{1, {"a", "\xff"}}}; }
inline std::tuple<> empty(std::tuple<> x) { return x; }
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            data = {(2, 1): [1], (1, 2): [0, 2], (3, 4): []}
            index = cpp.Index(data)
            a = index.data()
            assert a == data and list(a) == sorted(data)
            a[(1, 2)].clear()
            assert index.data() == data and cpp.Index({}).data() == {}
            assert cpp.flags([(1, [False, True]), (2, [])]) == [(1, [False, True]), (2, [])]
            names = {'λ': [1, None, 3], '': []}
            assert cpp.by_name(names) == names
            sample = ({1, 4}, (1.25, 2.), 1+2j, 48)
            assert cpp.sample(input=sample) == sample
            assert cpp.groups([{'x', 'y'}, set()]) == [{'x', 'y'}, set()]
            deep = {(10, True): [{'x': -1.5}, {}]}
            assert cpp.deep(deep) == deep and cpp.empty(()) == ()
            with raises(UnicodeDecodeError): cpp.bad()
            for bad in (None, [], {1: []}, {(1,2): [None]}, {(1,): []}):
                with raises(TypeError): cpp.Index(bad)
            with raises(OverflowError): cpp.Index({(1,2): [2**90]})
            with raises(TypeError): cpp.sample((set(), (1.,), 1j, 48))
            with raises(TypeError): cpp.sample(())
            with raises(TypeError): cpp.flags([(1,[0])])
            class Mutate:
                def __index__(self):
                    changing.clear()
                    return 7
            changing = {(1, 2): [Mutate()], (3, 4): [8]}
            assert cpp.Index(changing).data() == {(1, 2): [7], (3, 4): [8]}
            assert changing == {}
        """)
        stub = self.stub.read_text()
        self.assertIn('def data(self, /) -> dict[tuple[int, int], list[int]]', stub)
        self.assertIn('dict[str, list[int | None]]', stub)
        self.assertIn('tuple[set[int], tuple[float, ...], complex, int]', stub)
        self.h.write_text('#include <map>\n#include <vector>\nstd::map<std::vector<int>, int> bad();')
        self.assertIn('unhashable', self.cmd(CLI, 'sync', fail=True))
        self.assertEqual(self.stub.read_text(), stub)

    def test_nested_pairs(self):
        self.h.write_text(r"""
#include <string>
#include <utility>
class Stats {
public:
    std::pair<std::pair<int, int>, int> pair_frequency() const { return {{1, -2}, 7}; }
    int count(const std::pair<std::pair<int, int>, int>& item) const { return item.second; }
};
inline std::pair<int, std::pair<double, std::pair<std::string, bool>>> echo(
    std::pair<int, std::pair<double, std::pair<std::string, bool>>> x) { return x; }
inline std::pair<int, std::pair<int, std::string>> bad() { return {0, {1, "\xff"}}; }
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            s = cpp.Stats()
            pair, count = s.pair_frequency()
            assert pair == (1, -2) and count == 7
            assert s.count((pair, count)) == count
            item = (9, (0.125, ('é', True)))
            assert cpp.echo(item) == item
            for wrong in (([], 3), ((1,), 3), ((1, 2, 3), 3), ((1, None), 3)):
                with raises(TypeError): s.count(wrong)
            with raises(OverflowError): s.count(((1, 2**80), 3))
            with raises(UnicodeDecodeError): cpp.bad()
        """)
        stub = self.stub.read_text()
        self.assertIn('pair_frequency(self, /) -> tuple[tuple[int, int], int]', stub)
        self.assertIn('tuple[int, tuple[float, tuple[str, bool]]]', stub)
        self.h.write_text('#include <utility>\nstd::pair<int, std::pair<int*, int>> bad();\n')
        self.assertIn('unsupported type', self.cmd(CLI, 'sync', fail=True))
        self.assertEqual(self.stub.read_text(), stub)

    def test_borrowed_references(self):
        (self.pkg/'objects.hpp').write_text("""
#pragma once
struct Item { int amount; };
struct Channel { double level; };
""")
        self.h.write_text("""
#include "objects.hpp"
#include <unordered_map>
class Rack {
    std::unordered_map<int, Item> items{{4, {20}}};
    Channel master{0.5};
public:
    int amount(const Item* entry) const { return entry->amount; }
    void change(Item* entry, int value) { entry->amount = value; }
    void drop(int key) { items.erase(key); }
    [[clang::annotate("pycpp:lookup")]]
    Item* item(int key) {
        auto it = items.find(key);
        return it == items.end() ? nullptr : &it->second;
    }
    [[clang::annotate("pycpp:lookup")]]
    Channel* channel(int key) { return key == 0 ? &master : nullptr; }
    double mix(const Item* entry, Channel* output) { return entry->amount * output->level; }
};
class Other {
    Item first{12};
public:
    [[clang::annotate("pycpp:lookup")]]
    Item* item(int key) { return key == 4 ? &first : nullptr; }
    int read(const Item* entry) const { return entry->amount; }
};
""")
        self.check("""
            import gc, unittest
            raises = unittest.TestCase().assertRaises
            r = cpp.Rack()
            before = sys.getrefcount(r)
            i, c = r.item(4), r.channel(0)
            assert type(i) is cpp.RackItemRef and i.key == 4
            assert type(c) is cpp.RackChannelRef and 'key=0' in repr(c)
            assert sys.getrefcount(r) == before + 2
            with raises(AttributeError): i.key = 0
            with raises(TypeError): cpp.RackItemRef()
            with raises(TypeError): object.__new__(cpp.RackItemRef)
            with raises(KeyError): r.item(999)
            with raises(OverflowError): r.item(2**80)
            with raises(ValueError): cpp.Rack().change(i, 9)
            other = cpp.Other()
            assert other.read(other.item(4)) == 12
            for obj in (other.item(4), c, None, 4, 0, r):
                with raises(TypeError): r.change(obj, 9)
            del obj  # The last loop variable also owns a reference to r.
            assert r.amount(i) == 20 and r.mix(i, c) == 10.
            r.change(i, 18)
            assert r.mix(r.item(4), c) == 9.
            class Mutate:
                def __index__(self):
                    r.drop(4)
                    return 7
            with raises(ReferenceError): r.change(i, Mutate())
            with raises(ReferenceError): r.amount(i)
            with raises(ReferenceError): r.mix(i, c)
            del i, c
            gc.collect()
            assert sys.getrefcount(r) == before
        """)
        stub = self.stub.read_text()
        self.assertIn('def item(self, /, key: int) -> RackItemRef', stub)
        self.assertIn('def mix(self, /, entry: RackItemRef, output: RackChannelRef) -> float', stub)

    def test_child_pointer_results(self):
        (self.pkg/'objects.hpp').write_text('struct Entry { int key; int value; };\n')
        self.h.write_text("""
#include "objects.hpp"
#include <vector>
class Playlist {
    std::vector<Entry> items{{12, 20}, {45, 30}};
    Entry unrelated{45, 99};
public:
    Entry* at(int pos) { return &items.at(pos); }
    Entry* first() { return items.empty() ? nullptr : &items.front(); }
    Entry* other() { return &unrelated; }
    Entry* bump(Entry* entry, int amount) { entry->value += amount; return entry; }
    int read(const Entry* entry) const { return entry->value; }
    void pop_front() { items.erase(items.begin()); }
    [[clang::annotate("pycpp:lookup")]]
    Entry* by_key(int key) {
        for (auto& entry : items) if (entry.key == key) return &entry;
        return nullptr;
    }
};
""")
        self.check("""
            import gc, unittest
            raises = unittest.TestCase().assertRaises
            p = cpp.Playlist()
            before = sys.getrefcount(p)
            item = p.at(1)
            assert type(item) is cpp.PlaylistEntryRef and item.key == 45
            assert p.read(p.bump(item, 2)) == 32
            with raises(IndexError): p.at(2)
            with raises(ReferenceError): p.other()
            with raises(ValueError): cpp.Playlist().read(item)
            p.pop_front()
            assert p.first().key == p.at(0).key == item.key
            assert p.read(item) == p.read(p.by_key(45)) == 32
            class Remove:
                def __index__(self):
                    p.pop_front()
                    return 1
            with raises(ReferenceError): p.bump(item, Remove())
            with raises(ReferenceError): p.read(item)
            with raises(ReferenceError): p.first()
            del item
            gc.collect()
            assert sys.getrefcount(p) == before
        """)
        stub = self.stub.read_text()
        self.assertIn('def at(self, /, pos: int) -> PlaylistEntryRef', stub)
        self.assertIn('def bump(self, /, entry: PlaylistEntryRef, amount: int) -> PlaylistEntryRef', stub)

    def test_invalid_references(self):
        (self.pkg/'objects.hpp').write_text('struct Item {};\n')
        marker = '[[clang::annotate("pycpp:lookup")]] '
        before = self.stub.read_text()
        for decl, error in [
            ('void use(Item* item);', 'pycpp:lookup'),
            ('Item* raw();', 'pycpp:lookup'),
            (marker + 'Item* by_name(double key);', 'pycpp:lookup requires'),
            (marker + 'const Item* by_id(int key);', 'pycpp:lookup requires'),
            (marker + 'int* by_id(int key);', 'pycpp:lookup requires'),
            (marker + 'Item* a(int k);' + marker + 'Item* b(int k);', 'duplicate reference'),
            (marker + 'Item* a(int k); Rack(Item* item);', 'ordinary instance methods'),
            (marker + 'Item* a(int k); Item* first();', 'public int key'),
            (marker + 'Item* a(int k); const Item* first();', 'const pointer'),
        ]:
            self.h.write_text('#include "objects.hpp"\nstruct Rack { ' + decl + ' };\n')
            self.assertIn(error, self.cmd(CLI, 'sync', fail=True))
            self.assertEqual(self.stub.read_text(), before)

    def test_pair_tuple_conversion(self):
        self.h.write_text(r"""
#include <string>
#include <utility>
class Samples {
public:
    std::pair<int, int> operator[](int i) const { return {i, -i}; }
    bool get(int i) const { return i > 0; }
    std::pair<double, bool> echo(const std::pair<double, bool>& x) { return x; }
};
inline std::pair<std::string, int> swap_pair(std::pair<int, std::string> x) {
    return {x.second, x.first};
}
inline std::pair<std::string, std::string> bad_text(bool first) {
    return first ? std::make_pair("\xff", "ok") : std::make_pair("ok", "\xff");
}
""")
        self.check(r"""
            import unittest
            raises = unittest.TestCase().assertRaises
            s = cpp.Samples()
            assert type(s[9]) is tuple and s[9] == (9, -9)
            assert s.get(9) is True
            assert s.echo((1.25, False)) == (1.25, False)
            assert cpp.swap_pair(x=(4, "é\x00λ")) == ("é\x00λ", 4)
            for arg in (None, [1, "x"], (), (1,), (1, "a", "b"), (1, 2)):
                with raises(TypeError): cpp.swap_pair(arg)
            with raises(OverflowError): cpp.swap_pair((2**80, ""))
            with raises(TypeError): s.echo((2, 3))
            for first in (False, True):
                with raises(UnicodeDecodeError): cpp.bad_text(first)
        """)
        stub = self.stub.read_text()
        self.assertIn('def __getitem__(self, i: int, /) -> tuple[int, int]', stub)
        self.assertIn('def swap_pair(x: tuple[int, str]) -> tuple[str, int]', stub)
        self.h.write_text('#include <utility>\nstd::pair<int, int*> unsupported();\n')
        self.assertIn('unsupported type', self.cmd(CLI, 'sync', fail=True))
        self.assertEqual(self.stub.read_text(), stub)


    def test_protocols(self):
        self.h.write_text("""
#include <vector>
#include <stdexcept>
#include <string>
#include <cstdint>
// UTF-8 offsets 前后
class Box {
    std::vector<int> data;
public:
    Box(int value) : data{value} {
        if (value < 0) throw std::invalid_argument("negative");
    }
    std::size_t size() const { return data.size(); }
    int operator[](std::size_t id) const { return data.at(id); }
    void set(std::size_t id, int value) { data.at(id) = value; }
    void erase(std::size_t id) { data.at(id); data.erase(data.begin()+id); }
    Box operator+(const Box& other) const { return Box(data.at(0)+other.data.at(0)); }
    bool operator==(const Box& other) const { return data == other.data; }
    bool operator<(const Box& other) const { return data < other.data; }
    auto begin() const { return data.begin(); }
    auto end() const { return data.end(); }
    std::string str() const { return "hello"; }
    std::string repr() const { return "Box()"; }
    std::string echo(const std::string& s) const { return s; }
    std::uint32_t token(std::uint32_t id) const { return id; }
    short narrow(short x) const { return x; }
    double add(double a, float b, bool enabled) { return enabled ? a+b : 0; }
    void extend(const std::vector<int>& tail) { data.insert(data.end(),tail.begin(),tail.end()); }
    const std::vector<int>& values() const { return data; }
};
""")
        self.check(r"""
            import unittest
            raises = unittest.TestCase().assertRaises
            for _ in range(100):
                with raises(ValueError): cpp.Box(-1)
            with raises(TypeError): cpp.Box()
            a,b = cpp.Box(3),cpp.Box(4)
            assert str(a) == "hello" and repr(a) == "Box()"
            assert a != b and a < b and b > a and a == cpp.Box(3) and a != 3
            assert (a+b)[0] == 7
            with raises(TypeError): 3+a
            with raises(TypeError): hash(a)
            snap = iter(a)
            a[0] = 9
            a.extend([10,11])
            assert list(snap) == [3] and list(a) == a.values() == [9,10,11]
            del a[1]
            assert len(a)==2 and a[1]==11
            with raises(IndexError): del a[100]
            with raises(TypeError): a.extend([1,'no'])
            assert len(a)==2
            assert a.echo("中\x00文") == "中\x00文"
            for x in (0, 1, (1 << sys.int_info.bits_per_digit)-1, 1 << sys.int_info.bits_per_digit, 2**32-1):
                assert a.token(x)==x
            for x in (-32768, -1, 0, 1, 32767):
                assert a.narrow(x)==x
            for x in (-32769, 32768, 65535, 1 << 65):
                with raises(OverflowError): a.narrow(x)
            for n in (-1,2**32,2**256):
                with raises(OverflowError): a.token(n)
            assert a.add(4,0.5,True)==4.5
            with raises(TypeError): a.add()
            with raises(TypeError): a.add(1,2,1)
            assert a.add(1,2,enabled=True)==3
        """)
        self.assertNotIn('pybind11', (self.pkg / 'tools/cache/bindings.cpp').read_text())
        for name in ('__getitem__','__setitem__','__delitem__','__iter__','__add__','__lt__','__eq__'):
            self.assertIn('def '+name+'(', self.stub.read_text())

    def test_native_free_calls(self):
        self.h.write_text(r"""
#pragma once
#include <string>
#include <vector>
#include <stdexcept>
inline double affine(double x, double gain = 0.5, double offset = -1.) noexcept {
    return x * gain + offset;
}
constexpr int answer() { return 42; }
inline std::string label(const std::string& text = "钢琴") { return text; }
inline void verify(bool ok = true) { if (!ok) throw std::invalid_argument("failed"); }
inline unsigned short narrow(unsigned short x) { return x; }
int scale(int amount, int factor = 2);
inline std::vector<bool> echo(const std::vector<bool>& flags) { return flags; }
class Sample { public: double eval(double x) { return affine(x); } };
""")
        self.c.write_text('#include "api.hpp"\nint scale(int amount, int factor) {return amount*factor;}\n')
        (self.pkg/'api_extra.hpp').write_text('inline float gain(float x, float g=1.25f) {return x*g;}\n')
        self.check(r"""
            import unittest, inspect
            raises = unittest.TestCase().assertRaises
            assert inspect.isbuiltin(cpp.scale) and inspect.isbuiltin(cpp.affine)
            assert str(inspect.signature(cpp.affine)) == "(x, gain=0.5, offset=-1.0)"
            assert str(inspect.signature(cpp.answer)) == "()" and cpp.answer() == 42
            assert cpp.scale(4) == 8 and cpp.scale(factor=3, amount=4) == 12
            assert cpp.label() == "钢琴" and cpp.label(text="x\0y") == "x\0y"
            assert cpp.echo(flags=[False, True]) == [False, True]
            assert cpp.verify() is None and cpp.verify(ok=True) is None
            assert cpp.gain(4) == 5 and cpp.Sample().eval(4) == cpp.affine(4) == 1
            assert cpp.affine(4, offset=3) == cpp.affine(offset=3, x=4) == 5
            assert cpp.affine(4, 0.25, offset=-1) == cpp.affine(4, .25, -1) == 0
            with raises(TypeError): cpp.answer(1)
            with raises(TypeError): cpp.affine()
            with raises(TypeError): cpp.affine(4, 2, 1, 9)
            with raises(TypeError): cpp.affine(1, 2, 3, 4, x=2)
            with raises(TypeError): cpp.affine(4, x=1)
            with raises(TypeError): cpp.affine(gain=4)
            with raises(TypeError): cpp.affine(1, fake=2)
            with raises(TypeError): cpp.affine("broken")
            with raises(TypeError): cpp.verify(1)
            with raises(ValueError): cpp.verify(False)
            with raises(OverflowError): cpp.narrow(65536)
            with raises(OverflowError): cpp.narrow(x=-1)
            class Bad:
                def __float__(self): raise LookupError("from Python")
            with raises(LookupError): cpp.affine(Bad())
            assert cpp.narrow(x=65535) == 65535 and cpp.affine(-1.) == -1.5
        """)
        self.assertIn('def affine(x: float, gain: float = 0.5, offset: float = -1.0) -> float:', self.stub.read_text())
        code = (self.pkg / 'tools/cache/bindings.cpp').read_text()
        self.assertNotIn('pybind11', code)
        self.assertIn('METH_FASTCALL | METH_KEYWORDS', code)

    def test_inline_refresh_and_rejection(self):
        self.h.write_text('inline int value(int x=7) { return x+1; }\n')
        self.check('assert cpp.value()==8')
        before = self.stub.stat().st_mtime_ns
        self.h.write_text('inline int value(int x=7) { return x+2; }\n')
        self.check('assert cpp.value()==9')
        self.assertEqual(self.stub.stat().st_mtime_ns, before)
        self.h.write_text('inline int value(int x=1+2) { return x; }\n')
        self.check('assert cpp.value()==3 and cpp.value(7)==7')
        before = self.stub.stat().st_mtime_ns
        for decl in ('inline int value(int x=7) { return unknown; }',
                     'inline int value(int x=7) { return x;',
                     'int value(int x) { return x; }',
                     'inline int value(int x=unknown()) { return x; }',
                     'inline int value(int x) = delete;',
                     'consteval int value(int x) { return x; }',
                     'int value(int x); double value(double* x);',
                     'double* value();', 'void value(int, ...);'):
            with self.subTest(decl=decl):
                self.h.write_text(decl)
                self.assertIn('api.hpp:', self.cmd(sys.executable, '-c', 'import cpp', fail=True))
                self.assertEqual(self.stub.stat().st_mtime_ns, before)
        self.h.write_text('inline int renamed(int x=8) { return x+2; }\n')
        self.check('assert not hasattr(cpp, "value") and cpp.renamed()==10')
        self.assertIn('renamed(x: int = 8)', self.stub.read_text())
        self.h.write_text('#pragma once\n')
        self.check('assert not hasattr(cpp, "renamed")')
        self.assertNotIn('def ', self.stub.read_text())


    def test_mixed(self):
        self.h.write_text('#pragma once\n#include <vector>\n'
                          'std::vector<int> twice(std::vector<int> v, int factor = 2);\n')
        self.c.write_text('#include "api.hpp"\nstd::vector<int> twice(std::vector<int> v, int factor) '
                          '{ for(auto& x : v) x *= factor; return v; }\n')
        (self.pkg/'api_more.hpp').write_text('class List { public: int get(int id) { return id; } };\n')
        self.check('assert cpp.List()[3]==3 and cpp.twice([4])==[8] and cpp.twice([4], factor=3)==[12]')
        self.assertIn('class List:', self.stub.read_text())
        self.assertIn('_List[int]', self.stub.read_text())

    def test_rejected_declarations(self):
        before = self.stub.read_bytes()
        for decl in ('class A { A(); };', 'struct A { ~A() = delete; };',
                     'struct A { int get(int id) &&; };', 'struct A { int* data(); };',
                     'struct A { int f(); static int f(int x); };', 'struct A { int f(int x=unknown()); };',
                     'struct A { int begin(); };', 'struct A { int* public_data; };',
                     'int use(int (*fn)(int&));', 'int use(int (*fn)(int, ...));',
                     '#include <vector>\nint use(int (*fn)(std::vector<double>&));',
                     '#include <vector>\nint use(void (*fn)(std::vector<int>&, int));',
                     'struct A { struct Inner { int *ptr; }; };',
                     'int use(int (*fn)(int) noexcept);', 'int use(int (*fn)(int)) noexcept;',
                     'int use(int& (*fn)(int));', 'int use(int (*fn)(int*));',
                     'struct A { template<int N = 1> static int run(); };',
                     'struct A { template<class T> static T run(T x); };',
                     'struct A { enum class M { X }; template<M m=M::X, class F> '
                     'static int run(F&& f) { return run<m>(f); } };',
                     'struct A { enum class M { X }; template<M m=M::X, class F> '
                     'static int run(F&& f) { return f(2) + f(2,3); } };'):
            with self.subTest(decl=decl):
                self.h.write_text(decl)
                self.assertIn('api.hpp', self.cmd(CLI, 'sync', fail=True))
                self.assertEqual(self.stub.read_bytes(), before)

    def test_refresh_pre_native_package(self):
        helper = self.pkg/'tools/pycpp.hpp'
        helper.unlink()
        self.h.write_text('class Example {};')
        self.cmd(CLI, 'init', '--no-ide', '--python', sys.executable)
        self.check('assert cpp.Example().__class__ is cpp.Example')
        helper.write_text('local edits')
        self.cmd(CLI, 'init', '--no-ide', '--python', sys.executable, fail=True)
        self.cmd(CLI, 'clear')
        self.assertEqual(helper.read_text(), 'local edits')

    def test_record_vector_snapshot_and_transfer(self):
        self.h.write_text("""
#include <utility>
#include <vector>
struct Row {
    std::vector<int> ids;
    int index;
};
class Batch {
    std::vector<Row> rows;
public:
    Batch(std::vector<Row> items) : rows(std::move(items)) {}
    const std::vector<Row>& snapshot() const { return rows; }
    std::vector<Row> take() { return std::exchange(rows, {}); }
};
""")
        self.check("""
            import array, gc
            first = cpp.Row(array.array('i', [3, 5]), 7)
            batch = cpp.Batch(items=[first, cpp.Row([], 8)])
            first.ids = [42]
            snapshot = batch.snapshot()
            assert snapshot[0].ids == [3, 5] and snapshot[0] is not first
            snapshot[0].ids = [91]
            taken = batch.take()
            assert batch.snapshot() == []
            del batch
            gc.collect()
            assert [(r.index, r.ids) for r in taken] == [(7, [3, 5]), (8, [])]
            assert snapshot[0].ids == [91]
        """)

    def test_value_fields_enums_signatures_and_overloads(self):
        self.h.write_text(r"""
#include <vector>
#include <map>
#include <optional>
#include <string>
enum class Mode : unsigned char { Quiet = 1, Normal = 7 };
struct Point {
    int x = 0;
    int y = 0;
    Point operator-(const Point& b) const {return {x-b.x,y-b.y};}
    Point operator*(const Point& b) const {return {x*b.x,y*b.y};}
    bool operator<=(const Point& b) const {return x<=b.x;}
};
class Stats {
    int secret = 11;
public:
    int count;
    const int id=8;
    std::vector<int> xs;
    std::map<int,Point> table;
    Mode mode = Mode::Normal;
    static constexpr int LIMIT=17;
    inline static int live=3;
    Stats(int n = 2) : count(n) {}
    int add(int n, int delta = 1) {return count+n+delta;}
    std::string label(const std::string& prefix = "a") {return prefix;}
    static int combine(int a,int b=3) {return a+b;}
    static void bump() {++live;}
    static Point offset(Point p) {return {p.x+1,p.y};}
    int choose(int i) {return i;}
    int choose(double d) {return 2;}
    int choose(const std::string& s) {return 3;}
    int choose(int x, int y) {return x+y;}
};
struct Entry {
    int kind;
    Entry(int n):kind(n) {}
    Entry(const std::string& text):kind(text.size()) {}
};
using Row = std::vector<std::optional<Point>>;
inline Row points(const Row& input) {return input;}
inline std::vector<Mode> modes(std::vector<Mode> x) {return x;}
inline int pick(int i) {return i;}
inline int pick(std::string text) {return text.size();}
inline int similar(int i) {return 1;}
inline int similar(long i) {return 2;}
inline int ambiguous(std::vector<int> values) {return 1;}
inline int ambiguous(std::vector<double> values) {return 2;}
""")
        self.check("""
            import inspect, unittest
            raises=unittest.TestCase().assertRaises
            assert str(inspect.signature(cpp.Stats))=='(n=2)'
            s=cpp.Stats(n=4)
            assert str(inspect.signature(s.add))=='(n, delta=1)'
            assert str(inspect.signature(cpp.Stats.combine))=='(a, b=3)'
            assert s.id==8 and s.count==4 and not hasattr(s,'secret')
            s.count = 7
            assert s.add(n=2)==10 and s.add(delta=3,n=1)==11
            assert s.label()=='a' and s.label(prefix='b')=='b'
            assert cpp.Stats.combine(2)==s.combine(b=3,a=2)==5
            assert cpp.Stats.LIMIT==17 and s.LIMIT==17
            cpp.Stats.set_live(10)
            s.bump()
            assert cpp.Stats.live==s.live==11
            with raises(AttributeError): s.id=1
            with raises(TypeError): cpp.Stats.LIMIT=1
            with raises(TypeError): cpp.Stats.live=5
            with raises(AttributeError): s.live=0
            with raises(TypeError): del s.xs
            with raises(TypeError): s.count='bad'
            with raises(TypeError): s.add(1,n=2)
            with raises(TypeError): s.add(unknown=1)
            with raises(TypeError): cpp.Stats(2,n=3)
            assert s.count==7
            s.xs=[2,3]
            v=s.xs
            v.append(4)
            assert s.xs==[2,3]
            s.xs=v
            assert s.xs==[2,3,4]
            with raises(TypeError): s.xs=[1,'wrong']
            assert s.xs==v
            assert cpp.Entry(6).kind==6 and cpp.Entry('abc').kind==3 and cpp.Entry(text='a').kind==1
            assert s.choose(9)==9 and s.choose(2.5)==2 and s.choose('a')==3 and s.choose(y=4,x=1)==5
            assert cpp.pick(8)==8 and cpp.pick(text='abc')==3
            with raises(TypeError): cpp.similar(1)
            gen=iter([2,3])
            with raises(TypeError): cpp.ambiguous(gen)
            assert list(gen)==[2,3]
            with raises(TypeError): cpp.ambiguous([])
            p=cpp.Point(x=2,y=3)
            assert cpp.Point().x==0 and cpp.Stats.offset(p).x==3
            assert (p-cpp.Point(1,2)).x==1 and (p*p).y==9 and p<=p
            s.table={1:p}
            p.x=9
            assert s.table[1].x==2
            row=cpp.points([p,None])
            assert row[0].x==9 and row[0] is not p and row[1] is None
            with raises(TypeError): cpp.points([s])
            assert s.mode is cpp.Mode.Normal
            s.mode=cpp.Mode.Quiet
            assert cpp.modes([s.mode])==[cpp.Mode.Quiet]
            with raises(TypeError): s.mode=1
            assert s.mode is cpp.Mode.Quiet
        """)
        stub=self.stub.read_text()
        for token in ('class Mode(_Enum)', 'def id(self) -> int:', 'LIMIT: _ClassVar[int]',
                      '@staticmethod', 'def add(self, /, n: int, delta: int = 1)',
                      'table: dict[int, Point]', 'class Point:', 'def pick(text: str) -> int'):
            self.assertIn(token,stub)
        self.assertNotIn('secret',stub)

    def test_hash_aliases_ranges_and_nested_errors(self):
        (self.pkg/'hash.hpp').write_text("""
#pragma once
#include <utility>
struct PairHash {
    unsigned operator()(const std::pair<int,int>& pair) const {return (unsigned)pair.first;}
};
""")
        self.h.write_text(r"""
#include "tools/pycpp.hpp"
#include "hash.hpp"
struct PublicHash { unsigned operator()(const std::pair<int,int>& p) const {return p.second;} };
#include <set>
#include <string>
#include <vector>
#include <map>
#include <optional>
#include <complex>
using Pair = std::pair<int,int>;
using Positions = pycpp::unordered_map<Pair, std::set<int>>;
using Key = std::tuple<Pair,std::array<int,2>,std::string>;
using Keys = pycpp::unordered_set<Key>;
using Manual = std::unordered_map<Pair,int,PairHash>;
inline Positions echo(const Positions& x) {return x;}
inline Keys seen(Keys x) {return x;}
inline Manual manual(Manual x) {return x;}
using Other = std::unordered_map<Pair,int,PublicHash>;
inline Other other(Other x) {return x;}
inline std::unordered_map<int,int> ints(std::unordered_map<int,int> x) {return x;}
using Data = std::map<Pair,std::vector<std::optional<std::array<unsigned char,2>>>>;
inline Data data(const Data& d) {return d;}
using Range = std::tuple<int8_t,uint8_t,int16_t,uint16_t,int32_t,uint32_t,int64_t,uint64_t,float,double,bool,std::string,std::complex<float>>;
inline Range widths(Range x) {return x;}
inline std::optional<int> option(std::optional<int> n=std::nullopt){return n;}
""")
        self.check("""
            import unittest
            raises=unittest.TestCase().assertRaises
            p={(1,2):{0,3}, (4,5):set()}
            assert cpp.echo(p)==p and cpp.echo({})=={}
            assert cpp.ints({1:2})=={1:2}
            assert cpp.other({(2,5):4})=={(2,5):4} and cpp.PublicHash()(p=(2,5))==5
            k={((1,-2),(3,4),'x'), ((1,-2),(4,3),'x')}
            assert cpp.seen(k)==k and cpp.manual({(1,2):3})=={(1,2):3}
            x={(-1,2):[None,(255,0)]}
            assert cpp.data(x)==x
            with raises(TypeError) as err: cpp.data({(1,2):[(1,'two')]})
            assert all(t in str(err.exception) for t in ('map value[0]','vector[0]','array[1]')), err.exception
            with raises(OverflowError): cpp.data({(1,2):[(0,256)]})
            with raises(ValueError): cpp.echo({(1,2):[1,1]})
            limits=(-128,255,-32768,65535,-2**31,2**32-1,-2**63,2**64-1,0.5,2.75,True,'中文',1+2j)
            assert cpp.widths(limits)==limits
            assert cpp.option() is None and cpp.option(n=3)==3
            for i in range(8):
                row=list(limits)
                row[i]+=1 if i%2 else -1
                with raises(OverflowError): cpp.widths(tuple(row))
        """)
        self.assertIn('def echo(x: dict[tuple[int, int], set[int]]) -> dict[tuple[int, int], set[int]]',self.stub.read_text())

        self.h.write_text('#include <unordered_map>\nstd::unordered_map<std::pair<int,int>,int> bad();')
        self.assertIn('no portable default hash',self.cmd(CLI,'sync',fail=True))

    def test_adaptors_nested_order_and_snapshots(self):
        self.h.write_text(r"""
#include <queue>
#include <stack>
#include <map>
#include <string>
#include <functional>
using Row = std::pair<int, std::pair<int, int>>;
using Heap = std::priority_queue<Row>;
using MinHeap = std::priority_queue<Row, std::vector<Row>, std::greater<Row>>;
inline std::priority_queue<std::pair<int, std::pair<int, int>>> test() {
    Heap q;
    q.push({450, {5,7}});
    q.push({730, {3,5}});
    q.push({120, {1,3}});
    return q;
}
inline Heap heap(Heap q) { return q; }
using PositionsHeap = std::priority_queue<std::pair<int, std::pair<std::pair<int,int>,std::vector<int>>>>;
inline PositionsHeap ranked(PositionsHeap q) { return q; }
inline MinHeap minimum(const MinHeap& q) { return q; }
inline std::map<std::string, std::vector<Heap>> nested(std::map<std::string, std::vector<Heap>> x) { return x; }
inline std::queue<int> enqueue(std::queue<int> q) { q.push(5); return q; }
inline std::stack<int> push(std::stack<int> s) { s.push(5); return s; }
inline int top(std::stack<int> s) { return s.top(); }
inline int front(std::queue<int> q) { return q.front(); }
inline std::stack<bool,std::vector<bool>> flags(std::stack<bool,std::vector<bool>> s) {return s;}
class Board {
public:
    Heap items;
    Board(Heap q) : items(q) {}
    const Heap& contents() const { return items; }
    Row pop() { auto v = items.top(); items.pop(); return v; }
    void replace(Heap q) { items = q; }
};
""")
        self.check("""
            import unittest
            raises = unittest.TestCase().assertRaises
            assert cpp.test()==[(730,(3,5)),(450,(5,7)),(120,(1,3))]
            a = [(2,(0,3)),(2,(0,5)),(2,(0,3)),(-1,(1,1))]
            desc = sorted(a,reverse=True)
            assert cpp.heap([])==[] and cpp.heap(q=iter(a))==desc
            assert cpp.minimum(a)==sorted(a)
            rows = [(7,((1,2),[4,5])),(10,((3,4),[])),(7,((1,2),[4,6]))]
            assert cpp.ranked(rows)==sorted(rows,reverse=True)
            assert cpp.nested({'x':[a,[]]})=={'x':[desc,[]]}
            assert cpp.enqueue([4,2])==cpp.push([4,2])==[4,2,5]
            assert cpp.top([4,2])==2 and cpp.front([4,2])==4
            assert cpp.flags([True,False])==[True,False]
            b = cpp.Board(q=a)
            b.items.clear()
            assert b.items==b.contents()==b.contents()==desc
            assert b.pop()==desc[0] and b.items==desc[1:]
            b.replace(q=[])
            assert b.items==[]
            b.items=a
            with raises(TypeError) as e: b.items=[a[0],(2,(1,'x'))]
            assert 'priority_queue[1]' in str(e.exception), str(e.exception)
            assert b.contents()==desc
            with raises(OverflowError): cpp.heap([(2**50,(0,1))])
            with raises(TypeError): cpp.nested({'x': [[(3,1)]]})
        """)
        self.assertIn('items: list[tuple[int, tuple[int, int]]]', self.stub.read_text())
        self.h.write_text('#include <map>\n#include <queue>\nstd::map<std::queue<int>,int> bad();')
        self.assertIn('unhashable Python key', self.cmd(CLI, 'sync', fail=True))

    def test_multi_numeric_and_forward_values(self):
        self.h.write_text(r"""
#include "tools/pycpp.hpp"
#include <map>
#include <set>
#include <forward_list>
#include <bitset>
#include <valarray>
#include <complex>
#include <string>
using Index = std::multimap<int, std::vector<std::string>>;
using Pair = std::pair<int,int>;
inline Index entries(const Index& x) {return x;}
inline std::multiset<int> bag(std::multiset<int> x) {return x;}
using Rows = pycpp::unordered_multimap<Pair,int>;
using Items = pycpp::unordered_multiset<Pair>;
inline Rows rows(Rows x) {return x;}
inline Items items(Items x) {return x;}
inline std::forward_list<std::multiset<int>> chain(std::forward_list<std::multiset<int>> x) {return x;}
inline std::valarray<double> twice(std::valarray<double> x) {return x * 2.0;}
inline std::valarray<std::complex<double>> complex_values(std::valarray<std::complex<double>> x) {return x;}
inline std::vector<std::byte> octets(std::vector<std::byte> x) {return x;}
inline std::bitset<129> bits(std::bitset<129> n) {return n;}
inline std::bitset<0> empty_mask(std::bitset<0> n) {return n;}
""")
        self.check("""
            import unittest
            from collections import Counter
            raises=unittest.TestCase().assertRaises
            assert cpp.entries([(2,['z']),(1,['a']),(1,['b'])])==[(1,['a']),(1,['b']),(2,['z'])]
            assert cpp.entries([])==[] and cpp.bag([3,1,3])==[1,3,3]
            x=[((1,2),4),((1,2),4),((1,2),7),((2,3),0)]
            assert Counter(cpp.rows(x))==Counter(x)
            assert Counter(cpp.items([k for k,v in x]))==Counter(k for k,v in x)
            assert cpp.chain([[3,1,1],[],[7]])==[[1,1,3],[],[7]]
            assert cpp.twice([0.5,-2])==[1,-4] and cpp.twice([])==[]
            assert cpp.complex_values([1j])==[1j]
            assert cpp.octets([0,1,255])==[0,1,255]
            assert cpp.empty_mask(0)==0
            for n in (0,1,2**64+2,2**129-1): assert cpp.bits(n)==n
            with raises(OverflowError): cpp.octets([256])
            with raises(OverflowError): cpp.empty_mask(1)
            with raises(OverflowError): cpp.bits(-1)
            with raises(OverflowError): cpp.bits(2**129)
            with raises(TypeError): cpp.bits(0.5)
            with raises(TypeError): cpp.entries([(3,)])
        """)

    def test_distinct_variant_shapes(self):
        self.h.write_text(r"""
#include <optional>
#include <string>
#include <variant>
#include <vector>
#include <queue>
#include <map>
struct Point { int x=1; };
using Value = std::variant<int, bool, double, std::string, Point, std::monostate>;
using Inner = std::variant<std::string, std::pair<int,int>>;
using Outer = std::variant<Inner, std::priority_queue<int>, std::optional<int>>;
inline Value echo(Value x) {return x;}
inline int which(Value x) {return x.index();}
inline std::vector<Value> values(std::vector<Value> x) {return x;}
inline Outer nested(Outer x) {return x;}
inline int select_value(Inner x) {return 1;}
inline int select_value(double x) {return 2;}
""")
        self.check("""
            import unittest
            raises=unittest.TestCase().assertRaises
            a=[1,True,1.5,'hi',cpp.Point(4),None]
            assert [cpp.which(x) for x in a]==list(range(6))
            for i,v in enumerate(cpp.values(a)):
                assert cpp.which(v)==i
                if i==4: assert v.x==4
                else: assert v==a[i]
            assert cpp.nested([2,5])==[5,2]
            for x in ('s',(4,2),None,123): assert cpp.nested(x)==x
            assert cpp.select_value('v')==cpp.select_value((2,3))==1
            assert cpp.select_value(1.5)==2
            with raises(TypeError): cpp.echo({})
            with raises(TypeError): cpp.nested([0,None])
        """)
        self.assertIn('int | bool | float | str | Point | None',self.stub.read_text())
        for t in ('int,long', 'std::vector<int>,std::queue<int>', 'std::monostate,std::optional<int>'):
            self.h.write_text('#include <variant>\n#include <optional>\n#include <vector>\n#include <queue>\n'
                              f'std::variant<{t}> bad();')
            self.assertIn('ambiguous std::variant',self.cmd(CLI,'sync',fail=True))
