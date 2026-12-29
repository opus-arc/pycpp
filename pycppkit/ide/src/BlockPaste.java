package local.pycpp;

import com.intellij.codeInsight.editorActions.CopyPastePostProcessor;
import com.intellij.codeInsight.editorActions.TextBlockTransferableData;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.RangeMarker;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.util.Ref;
import com.intellij.psi.PsiDocumentManager;
import com.intellij.psi.PsiFile;
import java.awt.datatransfer.*;
import java.io.IOException;
import java.util.List;

// Let PyCharm insert the selection, normalize newlines and own the undo command.
// Only adjust the marked range, before the generic indent-block pass.
public final class BlockPaste extends CopyPastePostProcessor<BlockPaste.Origin> {
    record Origin(int skipped, int tab) implements TextBlockTransferableData {
        private static final DataFlavor FLAVOR = flavor();
        private static DataFlavor flavor() {
            try {
                return new DataFlavor(DataFlavor.javaJVMLocalObjectMimeType+";class="+Origin.class.getName(),
                    "PyCpp indentation", Origin.class.getClassLoader());
            } catch (ClassNotFoundException e) { throw new ExceptionInInitializerError(e); }
        }
        @Override public DataFlavor getFlavor() { return FLAVOR; }
    }
    private static final List<Origin> EXTERNAL = List.of(new Origin(-1,0));

    @Override public boolean requiresAllDocumentsToBeCommitted(Editor editor, Project project) { return false; }

    // A selection beginning at the first token omits some or all of the first
    // line's indent. Carry only those columns locally, keeping plain text intact.
    @Override public List<Origin> collectTransferableData(PsiFile file, Editor editor, int[] starts, int[] ends) {
        if (starts.length!=1 || editor.isColumnMode() || !BlockCaret.enabled(file)) return List.of();
        var d=editor.getDocument();
        int line=d.getLineNumber(starts[0]);
        if (line==d.getLineNumber(ends[0])) return List.of();
        String before=d.getCharsSequence().subSequence(d.getLineStartOffset(line),starts[0]).toString();
        if (!before.isBlank()) return List.of();
        var style=file.getProject().getService(Watch.class).style(file.getVirtualFile());
        return List.of(new Origin(style.column(before,before.length()),style.tab()));
    }

    @Override public List<Origin> extractTransferableData(Transferable data) {
        if (data.isDataFlavorSupported(Origin.FLAVOR)) {
            try {
                if (data.getTransferData(Origin.FLAVOR) instanceof Origin origin) return List.of(origin);
            } catch (IOException | UnsupportedFlavorException ignored) { }
        }
        return EXTERNAL;
    }

    @Override public void processTransferableData(Project project, Editor editor, RangeMarker range,
            int caretOffset, Ref<? super Boolean> indented, List<? extends Origin> data) {
        if (!range.isValid() || editor.isColumnMode() || editor.getCaretModel().getCaretCount()!=1) return;
        var d=editor.getDocument();
        var file=PsiDocumentManager.getInstance(project).getPsiFile(d);
        if (file==null || !BlockCaret.enabled(file)) return;
        indented.set(true);
        int start=range.getStartOffset(), end=range.getEndOffset();
        int line=d.getLineNumber(start), lineStart=d.getLineStartOffset(line);
        var chars=d.getCharsSequence();
        String text=chars.subSequence(start,end).toString();
        if (text.isBlank()) return;
        String after=chars.subSequence(end,d.getLineEndOffset(d.getLineNumber(end))).toString();
        if (start>lineStart && text.indexOf('\n')<0 && !Character.isWhitespace(text.charAt(0))
                && !after.stripLeading().startsWith("}")) return;
        String before=chars.subSequence(lineStart,start).toString();
        var style=project.getService(Watch.class).style(file.getVirtualFile());
        Origin origin=data.getFirst();
        String result=PasteIndent.adjust(text,before,after,line,
            i->chars.subSequence(d.getLineStartOffset(i),d.getLineEndOffset(i)).toString(),
            style,origin.skipped(),origin.tab());
        if (!text.equals(result)) ApplicationManager.getApplication().runWriteAction(()->
            d.replaceString(start,end,result));
    }
}
