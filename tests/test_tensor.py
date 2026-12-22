"""Exercise the installed generator and compiled C++ extension in fresh interpreters."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

CLI = os.environ.get('PYCPP_BIN', 'pycpp')
HEADER = r'''
#pragma once
#include "tools/pycpp.hpp"
#include <chrono>
#include <complex>
#include <optional>
#include <thread>
#include <string>

using Plane = pycpp::Tensor<float, 2>;
using Input = pycpp::TensorView<const float, 2>;
using Output = pycpp::TensorView<float, 2>;
inline uintptr_t address(Input x) { return reinterpret_cast<uintptr_t>(x.data()); }
inline float read(Input x, size_t i, size_t j) { return x.at(i, j); }
inline bool dense(Input x) { return x.is_contiguous(); }
inline void scale(Output x, float factor) {
    for (size_t i = 0; i < x.shape()[0]; ++i)
        for (size_t j = 0; j < x.shape()[1]; ++j) x(i,j) *= factor;
}
inline Plane owned(Plane x) { return x; }
inline Plane zeros(size_t n, size_t m) { return Plane({n,m}); }
inline Plane mismatch() { return Plane({1,2}, std::vector<float>(1)); }
inline float scalar(pycpp::TensorView<const float, 0> x) { return x(); }
inline pycpp::Tensor<float, 0> loss() { return { {}, {1.25f} }; }
inline int64_t token(pycpp::TensorView<const int64_t, 1> x) { return x.at(0); }
inline uint16_t small(pycpp::TensorView<const uint16_t, 1> x) { return x.at(0); }
inline bool mask(pycpp::TensorView<const bool, 2> x) { return x.at(0,0); }
inline float half_value(pycpp::TensorView<const pycpp::float16_t, 1> x) { return x.at(0); }
inline pycpp::Tensor<pycpp::float16_t, 1> half_copy(pycpp::Tensor<pycpp::float16_t, 1> x) { return x; }
inline float bf_value(pycpp::TensorView<const pycpp::bfloat16_t, 1> x) { return x.at(0); }
inline std::complex<float> freq(pycpp::TensorView<const std::complex<float>, 2> x) { return x.at(0,0); }
inline double attention(pycpp::TensorView<const double, 4> x) { return x.at(1,0,1,0); }

class State {
    uintptr_t address_ = 0;
    Plane plane() {
        std::vector<float> data{1,2,3,4,5,6};
        address_ = reinterpret_cast<uintptr_t>(data.data());
        return {{2,3}, std::move(data)};
    }
public:
    uintptr_t last() const { return address_; }
    Plane direct() { return plane(); }
    std::pair<Plane, int> pair() { return {plane(), 1}; }
    std::tuple<int, Plane> group() { return {2, plane()}; }
    std::unordered_map<std::string, Plane> named() {
        std::unordered_map<std::string, Plane> m;
        m.emplace("x", plane());
        return m;
    }
    std::optional<Plane> optional() { return plane(); }
    std::array<Plane, 1> fixed() { return {plane()}; }
    std::vector<Plane> dynamic() {
        std::vector<Plane> list;
        list.emplace_back(plane());
        return list;
    }
};
class Model {
    Plane weights;
public:
    Model(Plane x) : weights(std::move(x)) {}
    const Plane& snapshot() const { return weights; }
    float run(Input x) const { return weights.view().at(0,0) * x.at(0,0); }
};
inline void failure(Input x) {
    pycpp::gil_scoped_release release;
    throw std::invalid_argument("kernel failed");
}
inline void idle() {
    pycpp::gil_scoped_release release;
    std::this_thread::sleep_for(std::chrono::milliseconds(60));
}
'''


class TensorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix='pycpp tensor ')
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.cmd(CLI, 'init', '--python', sys.executable, '--no-ide', '--std', '17')
        cls.h = cls.root/'cpp/api.hpp'
        cls.h.write_text(HEADER)
        (cls.root/'cpp/api.cpp').write_text('#include "api.hpp"\n')
        cls.cmd(sys.executable, '-B', '-X', 'dev', '-c', 'import cpp')

    @classmethod
    def cmd(cls, *args, fail=False):
        p = subprocess.run(args, cwd=cls.root, timeout=150, capture_output=True, text=True)
        if (p.returncode != 0) != fail:
            raise AssertionError(p.stdout + p.stderr)
        return p.stdout + p.stderr

    def check(self, code):
        self.cmd(sys.executable, '-B', '-X', 'dev', '-c',
                 'import cpp, gc, unittest\nfrom array import array\n'
                 'raises = unittest.TestCase().assertRaises\n' + textwrap.dedent(code))

    def test_export_and_lifetime(self):
        self.check("""
            state = cpp.State()
            for get in [state.direct, lambda: state.pair()[0], lambda: state.group()[1],
                        lambda: state.named()['x'], state.optional,
                        lambda: state.fixed()[0], lambda: state.dynamic()[0]]:
                y = get()
                assert type(y) is memoryview and not y.readonly and y.format == 'f'
                assert y.shape == (2,3) and y.strides == (12,4)
                assert cpp.address(y) == state.last()
                with raises(TypeError): type(y.obj)()
            sub = y[1:]
            y.release()
            del state, get, y
            gc.collect()
            assert sub.tolist() == [[4.,5.,6.]]
            cpp.scale(sub, 2)
            assert sub.tolist() == [[8.,10.,12.]]
            assert cpp.loss().shape == () and cpp.scalar(cpp.loss()) == 1.25
            assert cpp.zeros(0, 4).shape == (0,4)
            assert cpp.zeros(3, 0).nbytes == 0
            with raises(ValueError): cpp.mismatch()
            with raises(OverflowError): cpp.zeros(2**62, 8)
            with raises(IndexError): cpp.read(sub, 0, 3)
        """)
        stub = (self.root/'cpp/__init__.pyi').read_text()
        self.assertIn('def direct(self, /) -> memoryview', stub)
        self.assertIn('def scale(x: _TensorInput, factor: float) -> None', stub)

    def test_ownership_errors_and_gil(self):
        self.check("""
            import threading, time
            a = array('f', [2,3,4,5])
            x = memoryview(a).cast('B').cast('f', (2,2))
            assert cpp.address(x) == a.buffer_info()[0]
            model = cpp.Model(x)
            x[0,0] = 7
            model.snapshot()[0,0] = 99
            assert model.run(x) == 14 and model.snapshot()[0,0] == 2
            class BadFloat:
                def __float__(self):
                    with raises(BufferError): x.release()
                    raise RuntimeError("stop")
            with raises(RuntimeError): cpp.scale(x, BadFloat())
            with raises(ValueError): cpp.failure(x)
            with raises((BufferError,TypeError)): cpp.scale(x.toreadonly(), 2)
            with raises(ValueError): cpp.dense(a)
            with raises(TypeError): cpp.dense([[1., 2.]])
            with raises(TypeError): cpp.small(array('h',[1]))
            assert cpp.small(array('H',[65535])) == 65535
            assert cpp.token(array('q',[2**48])) == 2**48
            x.release()
            a.append(7)
            done = threading.Event()
            t = threading.Timer(.01, done.set)
            t.start()
            cpp.idle()
            assert done.is_set()
            t.join()
        """)

    @unittest.skipUnless(importlib.util.find_spec('numpy'), 'NumPy optional')
    def test_numpy(self):
        self.check("""
            import numpy as np
            x = np.arange(30, dtype='f').reshape(5,6)
            for a in (x, x.T, x[::-1,::2], x[2:,2:], x[1:1], np.asfortranarray(x),
                      np.broadcast_to(x[:1], (5,6))):
                assert cpp.address(a) == a.ctypes.data
                assert cpp.dense(a) == a.flags.c_contiguous
                b = np.asarray(cpp.owned(a))
                assert b.flags.c_contiguous and not np.shares_memory(a,b)
                np.testing.assert_array_equal(b, a)
                if a.size: assert cpp.read(a, 0, 1) == a[0,1]
            a = x[::-1,1::2].T
            expected = a.copy()*2
            cpp.scale(a, 2.)
            np.testing.assert_array_equal(a, expected)
            with raises(TypeError): cpp.read(x.astype('>f4'), 0, 0)
            with raises(TypeError): cpp.read(x.astype('f8'), 0, 0)
            unaligned = np.ndarray((2,3),dtype='f',buffer=bytearray(25), offset=1)
            with raises(TypeError): cpp.dense(unaligned)
            overlap = np.lib.stride_tricks.as_strided(x, (2,2), (4,4), writeable=True)
            with raises(ValueError): cpp.scale(overlap, 2)
            x.flags.writeable = False
            with raises((ValueError,BufferError)): cpp.scale(x, 1.)
            assert cpp.mask(np.ones((1,1), dtype=bool))
            for byte in (0, 1, 2, 255):
                assert cpp.mask(np.array([[byte]], dtype='u1').view('?')) == bool(byte)
            assert cpp.token(np.array([2**48], dtype='int64')) == 2**48
            assert cpp.freq(np.array([[1-3j]], dtype='complex64')) == 1-3j
            q = np.arange(120.,dtype='d').reshape(2,3,4,5).transpose(0,2,1,3)
            assert cpp.attention(q) == q[1,0,1,0]
            fp16 = np.array([1.75,-1.25], dtype='f2')
            assert cpp.half_value(fp16) == 1.75
            np.testing.assert_array_equal(np.asarray(cpp.half_copy(fp16)), fp16)
            with raises(TypeError): cpp.bf_value(fp16.view('H'))
        """)

    @unittest.skipUnless(importlib.util.find_spec('torch') and importlib.util.find_spec('numpy'),
                         'CPU PyTorch and NumPy optional')
    def test_torch(self):
        self.check("""
            import torch
            import numpy as np
            x = torch.arange(12, dtype=torch.float32).reshape(3,4).T
            assert x.data_ptr() == cpp.address(x)
            cpp.scale(x, 3.)
            assert x[1,2] == 27
            assert cpp.token(torch.tensor([2**50])) == 2**50
            assert cpp.bf_value(torch.tensor([1.125],dtype=torch.bfloat16)) == 1.125
            assert cpp.half_value(torch.tensor([1.125],dtype=torch.float16)) == 1.125
            with raises(TypeError): cpp.bf_value(torch.zeros(1, dtype=torch.float16))
            with raises(TypeError): cpp.dense(x.requires_grad_())
            with raises(TypeError): cpp.dense(torch.nn.Parameter(x))
            state = cpp.State()
            result = torch.from_numpy(np.asarray(state.direct()))
            assert result.data_ptr() == state.last()
            del state
            gc.collect()
            assert result.sum().item() == 21
        """)

    def test_reject_borrowed_escape(self):
        try:
            for declaration in ['Input result()', 'struct Bad { Input x; }',
                                'struct Bad { Bad(Input x); }', 'void nested(std::vector<Input> x)']:
                self.h.write_text(HEADER + '\n' + declaration + ';')
                self.assertIn('TensorView is a borrowed', self.cmd(CLI, 'sync', fail=True))
        finally:
            self.h.write_text(HEADER)
