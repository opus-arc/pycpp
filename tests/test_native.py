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
            with raises(TypeError): a.add(1,2,enabled=True)
        """)
        self.assertNotIn('pybind11', (self.pkg / 'tools/cache/bindings.cpp').read_text())
        for name in ('__getitem__','__setitem__','__delitem__','__iter__','__add__','__lt__','__eq__'):
            self.assertIn('def '+name+'(', self.stub.read_text())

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
                     'struct A { int f(); int f(int x); };', 'struct A { int f(int x=0); };',
                     'struct A { int begin(); };', 'struct A { int public_data; };'):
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
