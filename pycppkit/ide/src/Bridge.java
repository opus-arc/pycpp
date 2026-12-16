package local.pycpp;

import com.intellij.ide.impl.TrustedProjects;
import com.intellij.openapi.fileEditor.*;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.startup.ProjectActivity;
import com.intellij.openapi.vfs.VirtualFile;
import com.redhat.devtools.lsp4ij.*;
import com.redhat.devtools.lsp4ij.server.*;
import java.nio.file.*;
import java.util.List;
import kotlin.Unit;
import kotlin.coroutines.Continuation;

// C++ subset of the LSP4IJ Clangd template, gated by package and project trust.
public final class Bridge implements LanguageServerFactory, DocumentMatcher, ProjectActivity, FileEditorManagerListener {
    static boolean enabled(Path pkg) {
        return !Files.isSymbolicLink(pkg) && !Files.isSymbolicLink(pkg.resolve("tools"))
            && Files.isRegularFile(pkg.resolve("__init__.py"), LinkOption.NOFOLLOW_LINKS)
            && Files.isRegularFile(pkg.resolve("tools/pycpp.json"), LinkOption.NOFOLLOW_LINKS);
    }

    private static Path root(VirtualFile f, Project p) {
        String base = p.getBasePath();
        if (base == null || !f.isInLocalFileSystem() || !f.getPath().startsWith(base + "/")) return null;
        Path rel = Path.of(base).relativize(f.toNioPath());
        if (rel.getNameCount() < 2 || rel.getName(1).toString().equals("tools")) return null;
        return Path.of(base).resolve(rel.getName(0));
    }

    public boolean match(VirtualFile f, Project p) {
        Path pkg = root(f, p);
        return pkg != null && enabled(pkg) && TrustedProjects.isTrusted(p);
    }

    public StreamConnectionProvider createConnectionProvider(Project p) {
        return new ProcessStreamConnectionProvider(List.of("/usr/bin/xcrun", "clangd",
            "--background-index", "-j=2", "--header-insertion=never", "--log=error"), p.getBasePath()) {};
    }

    public Object execute(Project p, Continuation<? super Unit> unused) {
        if (p.getBasePath() != null && TrustedProjects.isTrusted(p)) {
            try (var dirs = Files.list(Path.of(p.getBasePath()))) {
                dirs.filter(Bridge::enabled).forEach(pkg -> p.getService(Watch.class).attach(pkg));
            } catch (java.io.IOException ignored) {}
        }
        return Unit.INSTANCE;
    }

    // Also handles an init performed from Terminal while the project is already open.
    public void fileOpened(FileEditorManager mgr, VirtualFile f) {
        if (f.getExtension() == null || !List.of("cpp","cc","cxx","hpp","h","hh","hxx").contains(f.getExtension())) return;
        Project p = mgr.getProject();
        if (match(f, p)) p.getService(Watch.class).attach(root(f, p));
    }
}
