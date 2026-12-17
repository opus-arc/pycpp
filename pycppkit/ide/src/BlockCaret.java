package local.pycpp;

import com.intellij.codeInsight.editorActions.enter.EnterHandlerDelegate;
import com.intellij.ide.impl.TrustedProjects;
import com.intellij.openapi.actionSystem.DataContext;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.actionSystem.EditorActionHandler;
import com.intellij.openapi.util.Ref;
import com.intellij.psi.PsiFile;
import java.util.Set;

// LSP4IJ can leave the caret after the closing brace when clangd expands {}.
// Let it format the block, then repair only that particular caret position.
public final class BlockCaret implements EnterHandlerDelegate {
    private static final Set<String> CPP = Set.of("cpp", "cc", "cxx", "h", "hpp", "hh", "hxx", "ipp", "inl");

    @Override public Result preprocessEnter(PsiFile file, Editor editor, Ref<Integer> offset,
            Ref<Integer> advance, DataContext context, EditorActionHandler original) {
        Document doc = editor.getDocument();
        int at = offset.get();
        if (at < 1 || at >= doc.getTextLength() || doc.getCharsSequence().charAt(at - 1) != '{'
                || doc.getCharsSequence().charAt(at) != '}' || editor.getCaretModel().getCaretCount() != 1
                || editor.getSelectionModel().hasSelection()) return Result.Continue;
        var vf = file.getVirtualFile();
        if (vf == null || vf.getExtension() == null || !CPP.contains(vf.getExtension())
                || Bridge.root(vf, file.getProject()) == null || !TrustedProjects.isTrusted(file.getProject())) {
            return Result.Continue;
        }
        int line = doc.getLineNumber(at);
        ApplicationManager.getApplication().invokeLater(() -> restore(editor, line));
        return Result.Continue;
    }

    private static void restore(Editor editor, int line) {
        if (editor.isDisposed() || editor.getCaretModel().getCaretCount() != 1
                || editor.getSelectionModel().hasSelection()) return;
        var caret = editor.getCaretModel();
        Document doc = editor.getDocument();
        int offset = caret.getOffset();
        if (doc.getLineNumber(offset) != line + 2) return;
        CharSequence text = doc.getCharsSequence();
        int end = doc.getLineEndOffset(line + 1);
        if (text.subSequence(doc.getLineStartOffset(line + 2), offset).toString().stripLeading().equals("}")
                && text.subSequence(doc.getLineStartOffset(line + 1), end).toString().isBlank()
                && text.subSequence(doc.getLineStartOffset(line), doc.getLineEndOffset(line))
                       .toString().stripTrailing().endsWith("{")) {
            caret.moveToOffset(end);
        }
    }
}
