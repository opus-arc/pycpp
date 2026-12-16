package local.pycpp;

import com.intellij.ide.FileIconProvider;
import com.intellij.ide.IconProvider;
import com.intellij.openapi.project.DumbAware;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.util.IconLoader;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.psi.PsiElement;
import com.intellij.psi.PsiFile;
import javax.swing.Icon;

public final class PackageIcons extends IconProvider implements FileIconProvider, DumbAware {
    private static final Icon SOURCE = IconLoader.getIcon("/icons/pycpp-source.svg", PackageIcons.class);
    private static final Icon HEADER = IconLoader.getIcon("/icons/pycpp-header.svg", PackageIcons.class);

    @Override public Icon getIcon(PsiElement element, int flags) {
        if (!(element instanceof PsiFile file)) return null;
        return getIcon(file.getVirtualFile(), flags, file.getProject());
    }

    @Override public Icon getIcon(VirtualFile file, int flags, Project project) {
        if (file == null || project == null || project.isDisposed() || !file.isInLocalFileSystem()
                || file.isDirectory() || file.getExtension() == null) return null;
        Icon icon = switch(file.getExtension()) {
            case "cpp", "cc", "cxx" -> SOURCE;
            case "h", "hpp", "hh", "hxx", "ipp", "inl" -> HEADER;
            default -> null;
        };
        if (icon == null) return null;
        return icon != null && Bridge.root(file, project) != null ? icon : null;
    }
}
