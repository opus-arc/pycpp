package local.pycpp;

import java.util.ArrayDeque;
import java.util.function.IntFunction;
import java.util.regex.Pattern;

// Look at code preceding a blank line only. Offsets here are logical columns,
// not brace counts. Preserve actual alignment of siblings and wrapped arguments.
final class LineIndent {
    record Style(int width, int continuation, int access, int tab, boolean tabs,
                 boolean align, boolean indentCases, boolean indentNamespace) {
        static final Style DEFAULT = new Style(4, 4, -4, 4, false, true, false, false);
        private static String option(String text, String key, String fallback) {
            var m = Pattern.compile("(?m)^\\s*" + key + "\\s*:\\s*([A-Za-z0-9_-]+)").matcher(text);
            return m.find() ? m.group(1) : fallback;
        }
        private static int number(String text, String key, int fallback) {
            try {
                int n = Integer.parseInt(option(text, key, String.valueOf(fallback)));
                return n >= -32 && n <= 32 && n != 0 ? n : fallback;
            } catch (NumberFormatException e) { return fallback; }
        }
        static Style parse(String text) {
            String base = option(text,"BasedOnStyle","LLVM");
            boolean google = base.equalsIgnoreCase("Google");
            int w = Math.max(1,number(text,"IndentWidth",base.matches("(?i)WebKit|Microsoft") ? 4 : 2));
            int access = option(text,"AccessModifierOffset","").equals("0") ? 0 :
                number(text,"AccessModifierOffset",google ? -1 : -2);
            return new Style(w, Math.max(1,number(text,"ContinuationIndentWidth",4)), access,
                Math.max(1,number(text,"TabWidth",8)), !option(text,"UseTab","Never").equals("Never"),
                !option(text,"AlignAfterOpenBracket","Align").matches("DontAlign|AlwaysBreak|BlockIndent|false"),
                option(text,"IndentCaseLabels",String.valueOf(google)).equals("true"),
                option(text,"NamespaceIndentation","None").equals("All"));
        }
        String whitespace(int col) {
            col = Math.max(0,col);
            return tabs ? "\t".repeat(col/tab) + " ".repeat(col%tab) : " ".repeat(col);
        }
        int column(String s, int end) {
            return column(s,end,0,tab);
        }
        static int column(String s, int end, int col, int tab) {
            for (int i=0; i<end; i++) col += s.charAt(i)=='\t' ? tab-col%tab : 1;
            return col;
        }
    }
    private record Frame(char open, int base, int body, boolean selection, boolean control) {}
    private static final Pattern CONTROL = Pattern.compile(
        "(?:}\\s*)?(?:else\\s+)?(?:if(?:\\s+constexpr)?|while|for|switch)\\s*\\(");
    private static final Pattern BODY = Pattern.compile("(?:}\\s*)?(?:else|do|(?:else\\s+)?if\\s+!?\\s*consteval)");
    private static final Pattern ACCESS = Pattern.compile("(public|private|protected)\\s*:");
    private static final Pattern CASE = Pattern.compile("(case\\s+.+|default)\\s*:");
    static boolean label(String code) {
        return ACCESS.matcher(code).matches() || CASE.matcher(code).matches();
    }
    private static final Pattern SWITCH = Pattern.compile(".*\\bswitch\\s*\\(.*");
    private static final Pattern RAW = Pattern.compile("R\"([^\\s()\\\\]{0,16})\\(");

    // Mask comments, directives and literals without changing character columns.
    static final class Lexer {
        String until;
        int commentColumn = -1;
        boolean directive;
        boolean inLiteral() { return until!=null && !until.equals("*/"); }

        String code(String line) {
            if (directive || until==null && line.stripLeading().startsWith("#")) {
                directive = line.stripTrailing().endsWith("\\");
                return "";
            }
            if (until==null && line.indexOf('"')<0 && line.indexOf('\'')<0 && line.indexOf('/')<0)
                return line.stripTrailing();
            StringBuilder out = new StringBuilder(line);
            char quote=until!=null && until.length()==1 ? until.charAt(0) : 0;
            if (quote!=0) until=null;
            for (int i=0; i<line.length(); i++) {
                char c=line.charAt(i);
                if (until!=null) {
                    int end=line.indexOf(until,i);
                    int next=end<0 ? line.length() : end+until.length();
                    for (int j=i; j<next; j++) out.setCharAt(j,' ');
                    if (end<0) break;
                    until=null;
                    i=next-1;
                } else if (quote!=0) {
                    out.setCharAt(i,' ');
                    if (c=='\\' && i+1<line.length()) out.setCharAt(++i,' ');
                    else if (c==quote) quote=0;
                } else if (line.startsWith("//",i)) {
                    out.setLength(i);
                    break;
                } else if (line.startsWith("/*",i)) {
                    until="*/";
                    commentColumn=i;
                    out.setCharAt(i++,' ');
                    out.setCharAt(i,' ');
                } else if (line.startsWith("R\"",i)) {
                    var m=RAW.matcher(line).region(i,line.length());
                    if (m.lookingAt()) until=")"+m.group(1)+"\"";
                } else if (c=='"' || c==39 && !(i>0 && Character.isDigit(line.charAt(i-1)))) quote=c;
            }
            if (quote!=0 && line.endsWith("\\")) until=String.valueOf(quote);
            return out.toString().stripTrailing();
        }
    }

    record CommentBreak(String insert, int caret, int remove) {}

    // The caret can be in an empty pair, after an opener, or on a later
    // line. Never consider comment delimiters in literals or line comments.
    static CommentBreak comment(int line, IntFunction<String> read, String before, String after,
                                boolean closedLater, Style style) {
        Lexer lexer = new Lexer();
        String margin = "";
        for (int n=0; n<=line; n++) {
            String row=n==line ? before : read.apply(n);
            lexer.commentColumn=-1;
            lexer.code(row);
            if (lexer.commentColumn>=0) {
                int col=style.column(row,lexer.commentColumn);
                margin=style.whitespace(col)+" ";
            }
        }
        if (!"*/".equals(lexer.until)) return null;
        String rest=after.stripLeading();
        boolean close=rest.startsWith("*/");
        boolean opening=lexer.commentColumn>=0;
        String next="\n"+margin+"* ";
        int remove=after.length()-rest.length();
        if (close) return new CommentBreak(next+"\n"+margin,next.length(),remove);
        if (opening && !closedLater && rest.isEmpty())
            return new CommentBreak(next+"\n"+margin+"*/",next.length(),remove);
        return new CommentBreak(next,next.length(),remove);
    }

    // Null means the platform should keep control, e.g. in raw strings or macros.
    static String at(int line, IntFunction<String> read, Style style, String incoming, String platform) {
        return at(line,read,style,incoming,platform,new Lexer());
    }

    static String at(int line, IntFunction<String> read, Style style, String incoming, String platform, Lexer lex) {
        var stack = new ArrayDeque<Frame>();
        int sibling = -1;
        int pending = -1;
        String previous="";
        for (int n=0; n<line; n++) {
            String raw = read.apply(n);
            String s = lex.code(raw);
            if (s.isBlank()) continue;
            String code = s.stripLeading();
            int start = s.length()-code.length(), base = style.column(raw,start);
            var control=CONTROL.matcher(code);
            int paren=control.lookingAt() ? start+control.end()-1 : -1;
            pending=BODY.matcher(code).matches() ? base : -1;
            boolean nested = false;
            for (int i=start; i<s.length(); i++) {
                char c=s.charAt(i);
                if (c=='{' || c=='(' || c=='[') {
                    int next=i+1;
                    while (next<s.length() && Character.isWhitespace(s.charAt(next))) ++next;
                    boolean block=c=='{';
                    boolean namespace=block && code.matches("(inline\\s+)?namespace\\b.*");
                    boolean selection=block && SWITCH.matcher(code).matches();
                    int width=block ? (namespace && !style.indentNamespace ? 0 : style.width) : style.continuation;
                    int body=!block && style.align && next<s.length() ? style.column(raw,next) : base+width;
                    stack.push(new Frame(c,base,body,selection,i==paren));
                    nested=true;
                } else if ((c=='}'||c==')'||c==']') && !stack.isEmpty()) {
                    Frame f=stack.peek();
                    if ((c=='}' && f.open=='{') || (c==')' && f.open=='(') || (c==']' && f.open=='[')) {
                        base=stack.pop().base;
                        if (f.control && i==s.length()-1) pending=base;
                        nested=false;
                    }
                }
            }
            sibling=nested || label(code) ? -1 : base;
            previous=code;
        }
        if (lex.until!=null || lex.directive || incoming.equals("#")) return null;
        Frame f=stack.peek();
        if (pending>=0 && !incoming.equals("}"))
            return style.whitespace(pending+(incoming.startsWith("{") ? 0 : style.width));
        if (f==null) return null;
        if (incoming.equals("}") && f.open=='{' || incoming.equals(")") && f.open=='('
                || incoming.equals("]") && f.open=='[') return style.whitespace(f.base);
        if (ACCESS.matcher(incoming).matches()) return style.whitespace(f.body+style.access);
        if (CASE.matcher(incoming).matches() && f.selection)
            return style.whitespace(f.base+(style.indentCases ? style.width : 0));
        if (f.open!='{')
            return style.whitespace(sibling>f.base && previous.endsWith(",") ? sibling : f.body);
        if (CASE.matcher(previous).matches()) return style.whitespace(f.body+(style.indentCases ? style.width : 0));
        if (previous.endsWith("=") || previous.endsWith("&&") || previous.endsWith("||"))
            return style.whitespace(f.body+style.continuation);
        if (sibling>=0 && !previous.endsWith(",") && !previous.endsWith("{")
                && (sibling==f.body || previous.endsWith("}") || f.selection)) return style.whitespace(sibling);
        if (platform!=null && !platform.isEmpty() && platform.isBlank()
                && style.column(platform,platform.length())==f.body) return platform;
        return style.whitespace(f.body);
    }
}
