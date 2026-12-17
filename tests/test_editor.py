"""Exercise the newline decision independently of a running IDE."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Editor(unittest.TestCase):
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
