package local.pycpp;

import java.util.function.IntFunction;

// Only match a blank continuation after a run of comma-terminated arguments
// on separate lines below an opening parenthesis.
final class WrappedArguments {
    static String indent(int line, IntFunction<String> read) {
        if (line < 2 || !read.apply(line).isBlank()) return null;
        String previous = read.apply(line - 1);
        int width = previous.length() - previous.stripLeading().length();
        if (width == 0) return null;
        String indent = previous.substring(0, width);
        for (int n = line - 1; n >= 0; --n) {
            String raw = read.apply(n).stripTrailing();
            String code = raw.stripLeading();
            if (code.startsWith("//") || code.startsWith("/*") || code.startsWith("*")
                    || code.startsWith("#") || code.contains("//")) return null;
            if (n < line - 1 && code.endsWith("(") && raw.length() - code.length() < width)
                return indent;
            if (!raw.startsWith(indent) || !code.endsWith(",") || code.contains(";")) return null;
        }
        return null;
    }
}
