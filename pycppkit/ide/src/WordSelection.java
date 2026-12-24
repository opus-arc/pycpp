package local.pycpp;

import com.intellij.codeInsight.editorActions.ExtendWordSelectionHandler;
import com.intellij.codeInsight.editorActions.SelectWordUtil;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.project.DumbAware;
import com.intellij.openapi.util.TextRange;
import com.intellij.psi.PsiElement;
import java.util.ArrayList;
import java.util.List;

// LSP4IJ filters out the platform's word selector when clangd offers selection
// ranges. A range can start at a declaration or even the entire file. Offer
// the lexical word too, keeping those larger ranges for Extend Selection.
public final class WordSelection implements ExtendWordSelectionHandler, DumbAware {
    @Override public boolean canSelect(PsiElement element) {
        if (!element.isValid()) return false;
        var file = element.getContainingFile();
        return file != null && file.isValid() && BlockCaret.enabled(file);
    }

    @Override public List<TextRange> select(PsiElement element, CharSequence text, int offset, Editor editor) {
        var ranges = new ArrayList<TextRange>(2);
        SelectWordUtil.addWordSelection(editor.getSettings().isCamelWords(), text, offset, ranges);
        return ranges;
    }
}
