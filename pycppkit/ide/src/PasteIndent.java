package local.pycpp;

import java.util.function.IntFunction;
import static local.pycpp.LineIndent.Style.column;

// Shift a block as a unit. IndentWidth controls its destination, never the
// spacing between its lines (which can include deliberately aligned columns).
final class PasteIndent {
    private static int leading(String row) {
        int i=0;
        while (i<row.length() && (row.charAt(i)==' ' || row.charAt(i)=='\t')) i++;
        return i;
    }

    // For external text there is no copy metadata. A matching outdent or
    // sibling can reveal the missing left edge. A continuation alone cannot.
    private static int margin(String[] rows, int first, int skipped, int tab) {
        String row=rows[first];
        int base=column(row,leading(row),first==0 ? Math.max(0,skipped) : 0,tab);
        if (skipped>=0 || first!=0 || base>0 || rows.length==1) return base;
        var lex=new LineIndent.Lexer();
        String head=lex.code(row);
        boolean sibling=head.endsWith(";") || row.startsWith("//");
        if (!sibling && !head.endsWith("{")) return 0;
        int min=Integer.MAX_VALUE, depth=1;
        for (int i=1; i<rows.length; i++) {
            String s=rows[i];
            boolean literal=lex.inLiteral();
            String code=lex.code(s);
            if (literal || code.isBlank()) continue;
            min=Math.min(min,column(s,leading(s),0,tab));
            if (min==0) return 0;
            // Don't treat an inner '}' in an incomplete selection as the end
            // of the outer block. Braces in comments and strings are masked.
            if (!sibling) for (int j=0; j<code.length(); j++) {
                char c=code.charAt(j);
                if (c=='{') depth++;
                if (c=='}' && --depth==0) { sibling=true; break; }
            }
        }
        return sibling && min!=Integer.MAX_VALUE ? min : 0;
    }

    // The first row can already have some or all of its indent in the document.
    private record Placement(String first, String indent, String suffix) {}

    private static Placement place(String before, String after, String head, String text, int line,
                                   IntFunction<String> read, LineIndent.Style style) {
        boolean closes=after.stripLeading().startsWith("}");
        boolean pair=before.endsWith("{") && after.startsWith("}");
        boolean lambda=before.stripTrailing().endsWith("=") && head.startsWith("[");
        if (!before.isBlank() && (!(pair || lambda) || text.indexOf('\n')<0)) return null;
        var context=new LineIndent.Lexer();
        String incoming=head.startsWith("}") ? "}" : head;
        String expected=null;
        if (before.isEmpty() || closes) expected=LineIndent.at(line,read,style,incoming,null,context);
        else {
            // An explicit caret column is authoritative. Only check whether
            // this is inside literal text, a comment or a continued directive.
            for (int i=0; i<line; i++) context.code(read.apply(i));
        }
        if (context.until!=null || context.directive) return null;
        if (pair || lambda) {
            if (context.code(before).length()!=before.stripTrailing().length()) return null;
            String outer=before.substring(0,leading(before));
            if (lambda) return new Placement("",outer,"");
            String body=style.whitespace(style.column(outer,outer.length())+style.width());
            return new Placement("\n"+body,body,(text.endsWith("\n") ? "" : "\n")+outer);
        }
        // At file scope keep a whole indented snippet verbatim. When the
        // selection starts at a token, resolve the missing margin as usual.
        if (before.isEmpty() && expected==null && Character.isWhitespace(text.charAt(0))) return null;
        String indent=before.isEmpty() && expected!=null ? expected : before;
        String suffix=text.endsWith("\n") && !after.isEmpty() ? before : "";
        if (closes && expected!=null && expected.startsWith(before) && !head.startsWith("}")) {
            indent=expected;
            suffix=(text.endsWith("\n") ? "" : "\n")+before;
        }
        return new Placement(indent.substring(before.length()),indent,suffix);
    }

    static String adjust(String text, String before, String after, int line, IntFunction<String> read,
                         LineIndent.Style style, int skipped, int sourceTab) {
        String[] rows=text.split("\n",-1);
        int first=0;
        while (first<rows.length && rows[first].isBlank()) first++;
        if (first==rows.length) return text;
        String head=rows[first].strip();
        if (head.startsWith("#")) return text;
        var place=place(before,after,head,text,line,read,style);
        if (place==null) return text;
        String target=place.indent;

        int tab=sourceTab>0 ? sourceTab : style.tab();
        int base=margin(rows,first,skipped,tab);
        int dest=style.column(target,target.length());
        // A very wide caret and many short lines must not multiply a small
        // clipboard into a huge editor allocation. Fall back to verbatim paste.
        if ((long)dest*rows.length>text.length()+8L*1024*1024) return text;
        var out=new StringBuilder(text.length());
        var lex=new LineIndent.Lexer();
        for (int i=0; i<rows.length; i++) {
            if (i>0) out.append('\n');
            String row=rows[i];
            boolean literal=lex.inLiteral() || lex.directive;
            lex.code(row);
            int n=leading(row);
            if (literal || n==row.length() || row.startsWith("#")) {
                out.append(row);
                continue;
            }
            if (i==0) out.append(place.first);
            else if (i==first) out.append(target);
            else appendIndent(out,row,n,style,target,tab,base,dest);
            out.append(row,n,row.length());
        }
        return out.append(place.suffix).toString();
    }

    private static void appendIndent(StringBuilder out, String row, int n, LineIndent.Style style,
                                     String target, int tab, int base, int dest) {
        int relative=column(row,n,0,tab)-base;
        if (relative<0) {
            out.append(style.whitespace(dest+relative));
            return;
        }
        out.append(target);
        // Keep tabs when their stops still line up. If the cut splits a tab,
        // preserve the visual offset of the remaining indentation in spaces.
        int cut=0, col=0;
        while (cut<n && col<base) col+=row.charAt(cut++)=='\t' ? tab-col%tab : 1;
        if (col==base && (tab==style.tab() && dest%tab==base%tab || row.indexOf('\t',cut)<0))
            out.append(row,cut,n);
        else out.append(" ".repeat(relative));
    }
}
