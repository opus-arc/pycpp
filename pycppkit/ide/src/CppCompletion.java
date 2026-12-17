package local.pycpp;

import com.intellij.codeInsight.completion.CompletionResultSet;
import com.intellij.codeInsight.lookup.LookupElement;
import com.intellij.psi.PsiFile;
import com.redhat.devtools.lsp4ij.client.features.LSPCompletionFeature;
import com.redhat.devtools.lsp4ij.client.features.LSPCompletionProposal;
import com.redhat.devtools.lsp4ij.features.completion.CompletionPrefix;
import com.redhat.devtools.lsp4ij.features.completion.LSPCompletionContributor;
import java.util.Set;
import org.eclipse.lsp4j.CompletionItem;

// Rank clangd's actual proposals, keeping its text edits, snippets and overloads.
public final class CppCompletion extends LSPCompletionFeature {
    @Override public LookupElement createLookupElement(CompletionItem item, LSPCompletionContext context) {
        if ("nullptr".equals(item.getFilterText()) && "nullptr".equals(item.getLabel().strip())) {
            // IntelliJ places exact matches before priorities, including the NULL macro.
            return new LSPCompletionProposal(item, context, this) {
                @Override public Set<String> getAllLookupStrings() {
                    return Set.of("nullptr", "null");
                }
            };
        }
        return super.createLookupElement(item, context);
    }

    @Override public boolean useContextAwareSorting(PsiFile file) {
        // A popup first opened for "co" must be ranked again for "cout".
        return true;
    }

    @Override public void addLookupItem(LSPCompletionContext context, CompletionPrefix prefix,
            CompletionResultSet result, LookupElement element, int priority, CompletionItem item) {
        // The LSP edit range can be empty for a matching candidate.
        // Use the same current word as LSP4IJ's context-aware comparator.
        String word = LSPCompletionContributor.getCurrentWord(context.getParameters());
        // Leave room for clangd's original order (100 items by default).
        int bonus = 1000 * rank(word, item.getFilterText(), item.getLabel().strip());
        super.addLookupItem(context, prefix, result, element, priority + bonus, item);
    }

    // Keep the server's relative order within each band. A qualified lookup
    // (e.g. std::pmr::) already has that scope removed from its label by clangd.
    static int rank(String word, String name, String label) {
        if (word == null || word.isEmpty() || name == null || !name.startsWith(word)) return 0;
        int scope = label.equals(name) ? 3 : label.equals("std::" + name) ? 2 : 1;
        if (name.equals(word)) return 20 + scope;
        if (name.equals("nullptr") && word.length() >= 2) return 16;
        if (word.length() < 3) return 0;
        int extra = name.length() - word.length();
        return scope + Math.max(0, 4 - extra) * 4;
    }
}
