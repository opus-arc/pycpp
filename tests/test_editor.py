"""Unit-level decisions and a real isolated headless PyCharm editor."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Editor(unittest.TestCase):
    def test_paste_layout(self):
        javac = shutil.which('javac')
        if not javac:
            self.skipTest('JDK required')
        sources = Path(__file__).resolve().parents[1]/'pycppkit/ide/src'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            test = root/'PasteCheck.java'
            test.write_text(r'''
package local.pycpp;
class PasteCheck {
    static void check(String expected, String text, String prefix, String... lines) {
        String got=PasteIndent.adjust(text,prefix,"",lines.length,i->lines[i],LineIndent.Style.DEFAULT,-1,0);
        if (!expected.equals(got)) throw new AssertionError("["+got+"] expected ["+expected+"]");
    }
    public static void main(String[] args) {
        check("    x();\n    y();","x();\ny();","","void f() {");
        check("    case 2:\n        break;","case 2:\n    break;","","void f() {","    switch (n) {");
        check("public:\n    void f();","    public:\n        void f();","","class F {");
        check("      y,\n      z","y,\nz","","run_x(x,");
        check("x  = 3;\n        // {}\n        y  = 4;","  x  = 3;\n  // {}\n  y  = 4;","        ");
        check("if (n) {\n\t\t\tgo();\n\t\t}","\tif (n) {\n\t\tgo();\n\t}","\t\t");
        check("if (n) {\n      go();\n    }","  if (n) {\n\tgo();\n  }","    ");
        check("if (x) {\n        if (y) {\n        }","if (x) {\n    if (y) {\n    }","    ");
        check("x();\n    y();\n","    x();\n    y();\n","    ");
        check("f(a,\n        b);","f(a,\n  b);","      ");
        check("x();\n    y();\n","x();\n    y();\n","    ");
        check("/*\n     * body\n     */\n    x();","/*\n * body\n */\nx();","    ");
        check("x();\n\n    y();\n","x();\n\ny();\n","    ");
        check("s = \"a\\\n  b\";\n    x();","s = \"a\\\n  b\";\nx();","    ");
        check("s = \"a\\\n  \\\"b\\\"\\\n c\";\n    x();","s = \"a\\\n  \\\"b\\\"\\\n c\";\nx();","    ");
        check("if (x) {\n        auto s = R\"(\n t\n)\";\n    }",
              "if (x) {\n            auto s = R\"(\n t\n)\";\n        }","    ");
        check("f() {\n    g();\n}","f() {\n            g();\n        }","");
        String data="  x\n  y\n";
        check(data,data,"    ","auto txt = u8R\"tag(");
        check(data,data,"    ","/*");
        check(data,data,"    ","#define M \\");
        check(data,data,"// ");
        check(data,data,"");
        check(data,data,"auto s = \"");
        for (int src=0; src<=12; src++) {
            String pad=" ".repeat(src);
            String block="if(x) {\n"+pad+"  f(a,\n"+pad+"    b);\n\n"+pad+"}";
            for (int dst=1; dst<=16; dst++) {
                String to=" ".repeat(dst);
                String want="if(x) {\n"+to+"  f(a,\n"+to+"    b);\n\n"+to+"}";
                check(want,pad+block,to);
                check(want,block,to);
                for (int cut=0; cut<=src; cut++) {
                    String got=PasteIndent.adjust(pad.substring(cut)+block,to,"",0,i->"",
                        LineIndent.Style.DEFAULT,cut,4);
                    if (!want.equals(got)) throw new AssertionError("indent "+src+"/"+cut+" -> "+dst);
                }
            }
        }
    }
}
''')
            subprocess.run([javac, '-proc:none', '-d', root, sources/'LineIndent.java',
                            sources/'PasteIndent.java', test], check=True)
            subprocess.run([Path(javac).with_name('java'), '-cp', root, 'local.pycpp.PasteCheck'], check=True)

    def test_wrapped_arguments(self):
        javac = shutil.which('javac')
        if not javac:
            self.skipTest('JDK required for editor tests')
        source = Path(__file__).resolve().parents[1]/'pycppkit/ide/src/WrappedArguments.java'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            test = root/'Check.java'
            test.write_text(r'''
package local.pycpp;
import java.util.Objects;
class Check {
    static void check(String expected, String... lines) {
        String result = WrappedArguments.indent(lines.length - 1, n -> lines[n]);
        if (!Objects.equals(result, expected)) throw new AssertionError(String.join("\n", lines));
    }
    public static void main(String[] args) {
        check("        ", "    Output *run(", "        int limit,", "");
        check("        ", "    Output *run(", "        int limit,", "        double rate, ", "  ");
        check("\t", "f(", "\tfirst,", "\t");
        check(null, "    Output *run(", "        int limit,", "    ) {");
        check(null, "void run() {", "    int a,", "");
        check(null, "void run() {", "    if (a) {", "");
        check(null, "    Output *run(", "        int limit", "");
        check(null, "    Output *run(", "        // a comment,", "");
        check(null, "    int a[] = {", "        1,", "");
        check(null, "    void run(int first,", "             int second,", "");
    }
}
''')
            subprocess.run([javac, '-proc:none', '-d', root, source, test], check=True)
            subprocess.run([Path(javac).with_name('java'), '-cp', root, 'local.pycpp.Check'], check=True)

    @unittest.skipUnless(Path('/Applications/PyCharm.app/Contents/jbr').is_dir(), 'PyCharm JBR required')
    def test_pycharm_editor(self):
        import os
        import sys
        import json
        app = Path('/Applications/PyCharm.app/Contents')
        product = json.loads((app/'Resources/product-info.json').read_text())
        plugins = Path.home()/'Library/Application Support/JetBrains'/product['dataDirectoryName']/'plugins'
        if not (plugins/'lsp4ij').is_dir():
            self.skipTest('LSP4IJ required')
        with tempfile.TemporaryDirectory(prefix='pycpp editor ') as directory:
            root = Path(directory).resolve()
            project = root/'project'
            (root/'code').mkdir()
            (project/'.idea').mkdir(parents=True)
            (project/'.idea/modules.xml').write_text(
                '<project version="4"><component name="ProjectModuleManager"><modules>'
                '<module fileurl="file://$PROJECT_DIR$/.idea/probe.iml" filepath="$PROJECT_DIR$/.idea/probe.iml"/>'
                '</modules></component></project>')
            (project/'.idea/probe.iml').write_text(
                '<module type="PYTHON_MODULE" version="4"><component name="NewModuleRootManager">'
                '<content url="file://$MODULE_DIR$/.."/><orderEntry type="sourceFolder" forTests="false"/>'
                '</component></module>')
            private = root/'config/plugins'
            shutil.copytree(plugins/'lsp4ij', private/'lsp4ij')
            (project/'demo/src').mkdir(parents=True)
            (project/'demo/src/probe.hpp').touch()
            (project/'demo/src/probe.cpp').touch()
            (project/'demo/src/typing.cpp').touch()
            for suffix in ('hpp', 'cpp'):
                (project/f'demo/src/select.{suffix}').write_text(
                    '// 测试 vocab 索引长度：1 1 1 1 1 = 5\n'
                    '#include <vector>\nconstexpr int upperLimit = 5;\n'
                    'int vocab_size = upperLimit;\nstd::vector<int> tokens;\n'
                    'inline auto length() { return tokens.size(); }\n')
            (project/'use.py').touch()
            (project/'plain.cpp').touch()
            (project/'demo/custom').mkdir()
            (project/'demo/custom/short.hpp').touch()
            (project/'demo/custom/.clang-format').write_text(
                'BasedOnStyle: LLVM\nIndentWidth: 2\nAccessModifierOffset: -2\n')
            (project/'demo/pycpp-bridge.hpp').write_text('#pragma once\n#include "src/probe.hpp"\n')
            subprocess.run([os.environ.get('PYCPP_BIN','pycpp'), 'init', 'demo', '--python', sys.executable],
                           cwd=project, env=dict(os.environ, PYCPP_PLUGINS=str(private)), check=True)
            subprocess.run([sys.executable, Path(__file__).parent/'ide/run.py', root], check=True)

    def test_cpp_contexts(self):
        javac = shutil.which('javac')
        if not javac:
            self.skipTest('JDK required')
        source = Path(__file__).resolve().parents[1]/'pycppkit/ide/src/LineIndent.java'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            test = root/'IndentCheck.java'
            test.write_text(r'''
package local.pycpp;
class IndentCheck {
    static void check(int col, String next, String... rows) {
        String result = LineIndent.at(rows.length, i->rows[i],LineIndent.Style.DEFAULT,next,null);
        if (col==-1 ? result!=null : result==null || !result.equals(" ".repeat(col)))
            throw new AssertionError(String.join("\n",rows)+" -> ["+result+"]");
    }
    public static void main(String[] args) {
        check(8,"x","class A {","    void run() {","        // } {","        int a[]={1, 2};");
        check(4,"}","class A {","    void run() {","        auto s=\"}\";");
        check(4,"x","void run() {","    char c = '{';","    /* } */","    auto a = R\"x(})x\";");
        check(-1,"x","void run() {","    auto text = R\"tag({\n");
        check(-1,"x","void run() {","    /* }");
        check(-1,"x","void run() {","#define VALUE(x) { \\");
        check(4,"x","void run() {","#define VALUE(x) { \\", "    x");
        check(13,"d","class A {","    void run(int a,");
        check(17,"v","class A {","    void run() {","        call_now(a,");
        check(0,"private:","class A {","    int field;");
        check(4,"case 2:","void run() {","    switch (n) {","    case 1:","        break;");
        check(8,"b","void run() {","    switch (n) {","    case 1:");
        check(8,"v","void f() {","    auto values = {","        1,");
        check(4,"v","void f() {","    auto values = {1, 2};");
        check(4,"e","void f() {","    if (true) {","        a();","    }");
        check(0,"}","void f() {","    std::vector<std::pair<int,int>> x;");
        check(8,"r","void f() {","    if constexpr (mode == Mode::First) // detail");
        check(8,"r","void f() {","    if constexpr (ok(","            x))");
        check(8,"r","void f() {","    if (ok)","        // note");
        check(4,"{","void f() {","    if (ok)");
        check(4,"r","void f() {","    if (a) f();");
        check(4,"r","void f() {","    if (a)","        return;");
        check(8,"r","void f() {","    if (b) {","    } else if constexpr (check(a))");
        check(8,"r","void f() {","    else");
        check(8,"r","void f() {","    for (int i=0; i<n; ++i)");
        check(8,"r","void f() {","    while (test())");
        check(4,"r","void f() {","    f(1); // if (ok)");
        check(4,"r","void f() {","    auto t = \"if (ok)\";");
        for (var line : new String[]{"// /**","auto s = \"/*","auto r = R\"(/**","    /* end */"})
            if (LineIndent.comment(0,i->"",line,"",false,LineIndent.Style.DEFAULT)!=null)
                throw new AssertionError(line);
    }
}
''')
            subprocess.run([javac,'-proc:none','-d',root,source,test],check=True)
            subprocess.run([Path(javac).with_name('java'),'-cp',root,'local.pycpp.IndentCheck'],check=True)
