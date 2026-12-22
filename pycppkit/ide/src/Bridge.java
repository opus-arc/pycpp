package local.pycpp;

import com.intellij.ide.impl.TrustedProjects;
import com.intellij.openapi.fileEditor.*;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.startup.ProjectActivity;
import com.intellij.openapi.vfs.VirtualFile;
import com.redhat.devtools.lsp4ij.*;
import com.redhat.devtools.lsp4ij.server.*;
import com.redhat.devtools.lsp4ij.client.features.LSPClientFeatures;
import com.redhat.devtools.lsp4ij.client.LanguageClientImpl;
import java.nio.file.*;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import kotlin.Unit;
import kotlin.coroutines.Continuation;

// C++ subset of the LSP4IJ Clangd template, gated by package and project trust.
public final class Bridge implements LanguageServerFactory, DocumentMatcher, ProjectActivity, FileEditorManagerListener {
    static Path tools(Path pkg) {
        Path bridge = pkg.resolve("_pycpp");
        return Files.isRegularFile(bridge.resolve("pycpp.json"), LinkOption.NOFOLLOW_LINKS)
            ? bridge : pkg.resolve("tools");
    }

    static boolean enabled(Path pkg) {
        Path tools = tools(pkg);
        return !Files.isSymbolicLink(pkg) && !Files.isSymbolicLink(tools)
            && Files.isRegularFile(pkg.resolve("__init__.py"), LinkOption.NOFOLLOW_LINKS)
            && Files.isRegularFile(tools.resolve("pycpp.json"), LinkOption.NOFOLLOW_LINKS);
    }

    // Walk only the opened file's parents. Use VFS markers for project-tree icons.
    static Path root(VirtualFile f, Project p) {
        String base = p.getBasePath();
        if (base == null || !f.isInLocalFileSystem() || !f.getPath().startsWith(base + "/")) return null;
        VirtualFile child = f;
        for (var dir = f.getParent(); dir != null && !dir.getPath().equals(base); dir = dir.getParent()) {
            if (dir.is(com.intellij.openapi.vfs.VFileProperty.SYMLINK)) return null;
            var tools = dir.findChild("_pycpp");
            if (tools == null || tools.findChild("pycpp.json") == null) tools = dir.findChild("tools");
            if (tools != null && tools.findChild("pycpp.json") != null && dir.findChild("__init__.py") != null) {
                var link = com.intellij.openapi.vfs.VFileProperty.SYMLINK;
                if (tools.is(link) || tools.findChild("pycpp.json").is(link) || dir.findChild("__init__.py").is(link))
                    return null;
                return child.equals(tools) ? null : dir.toNioPath();
            }
            child = dir;
        }
        return null;
    }

    // Same per-user location index as the CLI. No recursive traversal at IDE startup.
    static Set<Path> packages(Project p) {
        Set<Path> result = new LinkedHashSet<>();
        if (p.getBasePath() == null) return result;
        Path base = Path.of(p.getBasePath());
        try (var dirs = Files.list(base)) {
            dirs.filter(Bridge::enabled).forEach(result::add);
        } catch (IOException ignored) {}
        try {
            byte[] key = MessageDigest.getInstance("SHA-256").digest(base.toString().getBytes(StandardCharsets.UTF_8));
            Path index = Path.of(System.getProperty("user.home"), "Library/Application Support/PyCpp/projects",
                                 HexFormat.of().formatHex(key));
            if (!Files.isDirectory(index)) return result;
            try (var entries = Files.list(index)) {
                entries.filter(e -> Files.isRegularFile(e, LinkOption.NOFOLLOW_LINKS)).forEach(e -> {
                    try {
                        Path rel = Path.of(Files.readString(e));
                        if (rel.isAbsolute() || !rel.normalize().equals(rel) || rel.startsWith("..")) return;
                        Path pkg = base.resolve(rel);
                        if (enabled(pkg) && pkg.toRealPath().equals(pkg)) result.add(pkg);
                    } catch (IOException | InvalidPathException ignored) {}
                });
            }
        } catch (IOException | java.security.NoSuchAlgorithmException ignored) {}
        return result;
    }

    public boolean match(VirtualFile f, Project p) {
        Path pkg = root(f, p);
        return pkg != null && enabled(pkg) && TrustedProjects.isTrusted(p);
    }

    @Override public LSPClientFeatures createClientFeatures() {
        return LanguageServerFactory.super.createClientFeatures().setCompletionFeature(new CppCompletion());
    }

    @Override public LanguageClientImpl createLanguageClient(Project project) {
        if (!com.intellij.openapi.application.ApplicationManager.getApplication().isHeadlessEnvironment())
            return LanguageServerFactory.super.createLanguageClient(project);
        // Without a window the platform runs progress tasks synchronously on
        // the LSP reader, blocking delivery of the matching end notification.
        return new LanguageClientImpl(project) {
            @Override public void notifyProgress(org.eclipse.lsp4j.ProgressParams ignored) {}
        };
    }

    public StreamConnectionProvider createConnectionProvider(Project p) {
        return new ProcessStreamConnectionProvider(List.of("/usr/bin/xcrun", "clangd",
            "--background-index", "-j=2", "--header-insertion=never",
            "--header-insertion-decorators=false", "--log=error"), p.getBasePath()) {};
    }

    public Object execute(Project p, Continuation<? super Unit> unused) {
        if (p.getBasePath() != null && TrustedProjects.isTrusted(p)) {
            for (Path pkg : packages(p)) p.getService(Watch.class).attach(pkg);
        }
        return Unit.INSTANCE;
    }

    // Also handles an init performed from Terminal while the project is already open.
    public void fileOpened(FileEditorManager mgr, VirtualFile f) {
        if (f.getExtension() == null || !List.of("cpp","cc","cxx","hpp","h","hh","hxx","inl","ipp").contains(f.getExtension())) return;
        Project p = mgr.getProject();
        if (match(f, p)) {
            Watch watch = p.getService(Watch.class);
            watch.attach(root(f, p));
            watch.readStyle(f);
        }
    }

    public void fileClosed(FileEditorManager mgr, VirtualFile f) {
        Watch watch = mgr.getProject().getServiceIfCreated(Watch.class);
        if (watch!=null) watch.forgetStyle(f);
    }
}
