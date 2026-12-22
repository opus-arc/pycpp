package local.pycpp;

import com.intellij.codeInsight.editorActions.enter.EnterHandlerDelegate;
import com.intellij.ide.impl.TrustedProjects;
import com.intellij.openapi.actionSystem.DataContext;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.command.CommandEvent;
import com.intellij.openapi.command.CommandListener;
import com.intellij.openapi.command.CommandProcessor;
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

    static boolean enabled(PsiFile file) {
        var vf = file.getVirtualFile();
        return vf != null && vf.getExtension() != null && CPP.contains(vf.getExtension())
            && Bridge.root(vf, file.getProject()) != null && TrustedProjects.isTrusted(file.getProject());
    }

    @Override public Result preprocessEnter(PsiFile file, Editor editor, Ref<Integer> offset,
            Ref<Integer> advance, DataContext context, EditorActionHandler original) {
        Document doc = editor.getDocument();
        int at = offset.get();
        if (at < 1 || at >= doc.getTextLength() || doc.getCharsSequence().charAt(at - 1) != '{'
                || doc.getCharsSequence().charAt(at) != '}' || editor.getCaretModel().getCaretCount() != 1
                || editor.getSelectionModel().hasSelection()) return Result.Continue;
        if (!enabled(file)) return Result.Continue;
        int line = doc.getLineNumber(at);
        // Finish before the next keystroke, after all other Enter handlers.
        // The formatter can also add spaces *before* the opening brace, so
        // an offset calculated before the edit can land on the following line.
        var command = CommandProcessor.getInstance().getCurrentCommand();
        if (command == null) return Result.Continue;
        var connection = ApplicationManager.getApplication().getMessageBus().simpleConnect();
        connection.subscribe(CommandListener.TOPIC, new CommandListener() {
            @Override public void beforeCommandFinished(CommandEvent event) {
                if (event.getCommand() != command) return;
                connection.disconnect();
                restore(editor, line);
            }
        });
        return Result.Continue;
    }

    // clangd can join a deliberately split signature while formatting the
    // newline after a comma. Preserve that one continuation before LSP4IJ runs.
    @Override public Result postProcessEnter(PsiFile file, Editor editor, DataContext context) {
        var caret = editor.getCaretModel();
        if (caret.getCaretCount() != 1 || editor.getSelectionModel().hasSelection()) return Result.Continue;
        Document doc = editor.getDocument();
        int line = doc.getLineNumber(caret.getOffset());
        if (line < 1 || !enabled(file)) return Result.Continue;
        CharSequence text = doc.getCharsSequence();
        int start = doc.getLineStartOffset(line), end = doc.getLineEndOffset(line);
        String rest = text.subSequence(start, end).toString();
        String before = text.subSequence(doc.getLineStartOffset(line - 1), start - 1).toString().stripTrailing();
        if (before.endsWith("{") && (rest.isBlank() || rest.strip().equals("}"))) {
            String body = BlankLine.indent(file, editor, line, "");
            String close = BlankLine.indent(file, editor, line, "}");
            if (body!=null && close!=null) {
                String insert = rest.isBlank() ? body : body + "\n" + close + "}";
                if (!rest.equals(insert)) doc.replaceString(start, end, insert);
                caret.moveToOffset(start + body.length());
                return Result.Stop;
            }
        }
        boolean closing = rest.stripLeading().startsWith(")") || rest.stripLeading().startsWith("]");
        if (!rest.isBlank() && !(closing && (before.endsWith(",") || before.endsWith("(")))) return Result.Continue;
        String indent = before.endsWith(",") ? WrappedArguments.indent(line,
            n -> text.subSequence(doc.getLineStartOffset(n), doc.getLineEndOffset(n)).toString()) : null;
        if (indent == null) indent = BlankLine.indent(file, editor, line, "");
        if (indent == null) return Result.Continue;
        String insert = indent + rest.stripLeading();
        if (!rest.equals(insert)) doc.replaceString(start, end, insert);
        caret.moveToOffset(start + indent.length());
        return Result.Stop;
    }

    private static void restore(Editor editor, int line) {
        if (editor.isDisposed() || editor.getCaretModel().getCaretCount() != 1
                || editor.getSelectionModel().hasSelection()) return;
        var caret = editor.getCaretModel();
        Document doc = editor.getDocument();
        if (line + 2 >= doc.getLineCount()) return;
        CharSequence text = doc.getCharsSequence();
        int end = doc.getLineEndOffset(line + 1);
        int close = doc.getLineStartOffset(line + 2);
        if (caret.getOffset() >= close
                && text.subSequence(close, doc.getLineEndOffset(line + 2)).toString().stripLeading().startsWith("}")
                && text.subSequence(doc.getLineStartOffset(line + 1), end).toString().isBlank()
                && text.subSequence(doc.getLineStartOffset(line), doc.getLineEndOffset(line))
                       .toString().stripTrailing().endsWith("{")) {
            caret.moveToOffset(end);
        }
    }
}
