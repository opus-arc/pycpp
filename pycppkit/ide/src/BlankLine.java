package local.pycpp;

import com.intellij.application.options.CodeStyle;
import com.intellij.codeInsight.editorActions.BackspaceHandlerDelegate;
import com.intellij.codeInsight.editorActions.TypedHandlerDelegate;
import com.intellij.openapi.editor.*;
import com.intellij.openapi.fileTypes.FileType;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.util.Key;
import com.intellij.psi.PsiFile;
import java.util.function.IntFunction;

// Only the first typed character can materialize indentation. Navigation, paste
// and completion remain ordinary editor actions. The typing command owns undo.
public final class BlankLine extends TypedHandlerDelegate {
    private static final Key<Integer> MANUAL = Key.create("pycpp.manual.indent");
    private static final Key<Boolean> LISTENING = Key.create("pycpp.manual.listener");

    private static void manual(Editor e) {
        e.putUserData(MANUAL,e.getCaretModel().getLogicalPosition().line);
        if (e.getUserData(LISTENING)!=null) return;
        e.putUserData(LISTENING,true);
        e.getCaretModel().addCaretListener(new com.intellij.openapi.editor.event.CaretListener() {
            @Override public void caretPositionChanged(com.intellij.openapi.editor.event.CaretEvent ev) {
                if (ev.getNewPosition().line!=ev.getOldPosition().line) e.putUserData(MANUAL,null);
            }
        });
    }

    public static final class Backspace extends BackspaceHandlerDelegate {
        public void beforeCharDeleted(char c, PsiFile f, Editor e) {}
        public boolean charDeleted(char c, PsiFile f, Editor e) {
            if (c!='\n' && Character.isWhitespace(c) && BlockCaret.enabled(f)) manual(e);
            return false;
        }
    }

    static String indent(PsiFile file, Editor editor, int line, String incoming) {
        Document d=editor.getDocument();
        CharSequence text=d.getCharsSequence();
        IntFunction<String> read=n->text.subSequence(d.getLineStartOffset(n),d.getLineEndOffset(n)).toString();
        String platform=CodeStyle.getLineIndent(editor,file.getLanguage(),d.getLineStartOffset(line),false);
        var style=file.getProject().getService(Watch.class).style(file.getVirtualFile());
        // Keep the synchronous path bounded even in a very large generated file.
        if (d.getLineStartOffset(line)>65536) {
            if (platform!=null && !platform.isEmpty()) return platform;
            for (int i=line-1; i>=Math.max(0,line-24); i--) {
                String raw=read.apply(i);
                if (raw.isBlank()) continue;
                if (!raw.stripTrailing().endsWith(";") || incoming.equals("}")) return null;
                return raw.substring(0,raw.length()-raw.stripLeading().length());
            }
            return null;
        }
        return LineIndent.at(line,read,style,incoming,platform);
    }

    @Override public Result beforeCharTyped(char ch, Project project, Editor editor, PsiFile file, FileType type) {
        var caret=editor.getCaretModel();
        if (caret.getCaretCount()!=1 || editor.isColumnMode() || editor.getSelectionModel().hasSelection()
                || editor.isViewer() || !editor.isInsertMode()) return Result.CONTINUE;
        Document d=editor.getDocument();
        int at=caret.getOffset(), line=d.getLineNumber(at);
        if (line==0 || Integer.valueOf(line).equals(editor.getUserData(MANUAL))) return Result.CONTINUE;
        int start=d.getLineStartOffset(line), end=d.getLineEndOffset(line);
        if (end-start>512 || at!=end && at!=start || caret.getLogicalPosition().column>
                editor.offsetToLogicalPosition(at).column) return Result.CONTINUE;
        CharSequence text=d.getCharsSequence();
        if (ch!=':' && start<end && !Character.isWhitespace(text.charAt(end-1))) return Result.CONTINUE;
        String raw=text.subSequence(start,end).toString();
        String incoming=String.valueOf(ch);
        int limit=end;
        if (ch==':' && at==end) {
            incoming=raw.stripLeading()+":";
            if (!LineIndent.label(incoming)) return Result.CONTINUE;
            limit=start+raw.length()-raw.stripLeading().length();
        } else if (!raw.isBlank()) return Result.CONTINUE;
        if (!BlockCaret.enabled(file)) return Result.CONTINUE;
        if (Character.isWhitespace(ch)) {
            manual(editor);
            return Result.CONTINUE;
        }
        String target=indent(file,editor,line,incoming);
        if (target==null) return Result.CONTINUE;
        if (!target.contentEquals(text.subSequence(start,limit))) d.replaceString(start,limit,target);
        caret.moveToOffset(start+target.length()+Math.max(0,at-limit));
        return Result.CONTINUE;
    }
}
