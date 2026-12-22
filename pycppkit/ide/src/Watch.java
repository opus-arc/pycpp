package local.pycpp;

import com.intellij.openapi.Disposable;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.editor.EditorFactory;
import com.intellij.openapi.editor.event.DocumentEvent;
import com.intellij.openapi.editor.event.DocumentListener;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.vfs.*;
import com.intellij.openapi.vfs.newvfs.BulkFileListener;
import com.intellij.openapi.vfs.newvfs.events.*;
import com.intellij.openapi.wm.StatusBar;
import com.intellij.util.concurrency.AppExecutorUtil;
import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;

public final class Watch implements Disposable, BulkFileListener {
    private final Project project;
    private volatile boolean closed;
    private final Map<Document, ScheduledFuture<?>> pending = new ConcurrentHashMap<>();
    private final Map<Path, Job> jobs = new ConcurrentHashMap<>();

    private final Map<VirtualFile,LineIndent.Style> styles = new ConcurrentHashMap<>();

    LineIndent.Style style(VirtualFile file) {
        return styles.getOrDefault(file, LineIndent.Style.DEFAULT);
    }

    // Read the nearest package/project style off the EDT. No process or disk
    // access during typing. Existing sibling alignment remains authoritative.
    void readStyle(VirtualFile file) {
        styles.putIfAbsent(file,LineIndent.Style.DEFAULT);
        AppExecutorUtil.getAppExecutorService().execute(()->{
            var style=LineIndent.Style.DEFAULT;
            outer: for (Path dir=file.toNioPath().getParent(); dir!=null; dir=dir.getParent()) {
                for (String name:List.of(".clang-format","_clang-format")) {
                    Path path=dir.resolve(name);
                    if (!Files.isRegularFile(path)) continue;
                    try {
                        if (Files.size(path)<131072) style=LineIndent.Style.parse(Files.readString(path));
                    } catch (IOException ignored) {}
                    break outer;
                }
            }
            if (!closed) styles.replace(file,style);
        });
    }

    void forgetStyle(VirtualFile file) { styles.remove(file); }

    public Watch(Project p) {
        project = p;
        ApplicationManager.getApplication().getMessageBus().connect(this)
            .subscribe(VirtualFileManager.VFS_CHANGES, this);
        // Only an enabled project creates a Watch. Do not change IDE-wide save settings.
        EditorFactory.getInstance().getEventMulticaster().addDocumentListener(new DocumentListener() {
            public void documentChanged(DocumentEvent event) {
                Document d = event.getDocument();
                VirtualFile f = FileDocumentManager.getInstance().getFile(d);
                if (f == null || !f.isInLocalFileSystem()) return;
                if ("pycpp-bridge.hpp".equals(f.getName())) {
                    // A user may have had this document open before init or move.
                    Path dir = Bridge.root(f, project);
                    if (dir != null && !jobs.containsKey(dir) && Bridge.enabled(dir)) attach(dir);
                }
                for (Job job : jobs.values()) {
                    if (!job.accepts(f.getPath())) continue;
                    long revision = d.getModificationStamp();
                    var future = AppExecutorUtil.getAppScheduledExecutorService().schedule(() ->
                        ApplicationManager.getApplication().invokeLater(() -> {
                            if (closed || project.isDisposed() || revision != d.getModificationStamp()) return;
                            pending.remove(d);
                            var manager = FileDocumentManager.getInstance();
                            if (manager.isDocumentUnsaved(d) && f.isValid() && job.accepts(f.getPath())
                                    && Bridge.enabled(job.pkg)) {
                                job.idleSave = true;
                                try { manager.saveDocument(d); }
                                finally { job.idleSave = false; }
                            }
                        }), 800, TimeUnit.MILLISECONDS);
                    var previous = pending.put(d, future);
                    if (previous != null) previous.cancel(false);
                }
            }
        }, this);
    }

    public void attach(Path pkg) {
        jobs.computeIfAbsent(pkg, dir -> {
            Job job = new Job(dir);
            job.schedule();
            return job;
        });
    }

    public void after(List<? extends VFileEvent> events) {
        for (var e : events) {
            if (e instanceof VFileDeleteEvent || e instanceof VFileMoveEvent ||
                    (e instanceof VFilePropertyChangeEvent r && r.isRename())) {
                String old = e instanceof VFileMoveEvent m ? m.getOldPath()
                    : e instanceof VFilePropertyChangeEvent r ? r.getOldPath() : e.getPath();
                jobs.forEach((pkg, job) -> {
                    if ((pkg.toString().equals(old) || pkg.toString().startsWith(old + "/")
                            || old.equals(job.tools + "/pycpp.json") || old.equals(job.tools.toString())) && !Bridge.enabled(pkg)
                            && jobs.remove(pkg, job)) job.cancel();
                });
            }
            if (e instanceof VFileCreateEvent || e instanceof VFileMoveEvent
                    || (e instanceof VFilePropertyChangeEvent r && r.isRename())) {
                VirtualFile file = e.getFile();
                if (file != null && file.isValid() && file.isDirectory() && file.isInLocalFileSystem()
                        && file.getPath().startsWith(project.getBasePath() + "/")) {
                    VirtualFile header = file.findChild("pycpp-bridge.hpp");
                    if (header != null) file = header;
                }
                if (file != null && file.isValid() && "pycpp-bridge.hpp".equals(file.getName())) {
                    Path dir = Bridge.root(file, project);
                    if (dir != null && Bridge.enabled(dir)) attach(dir);
                }
            }
            if (e.getPath().endsWith("/.clang-format") || e.getPath().endsWith("/_clang-format"))
                styles.keySet().forEach(this::readStyle);
            changed(e.getPath());
            if (e instanceof VFilePropertyChangeEvent r && r.isRename()) changed(r.getOldPath());
            if (e instanceof VFileMoveEvent m) changed(m.getOldPath());
        }
    }

    private void changed(String path) {
        for (Job j : jobs.values()) if (j.accepts(path)) j.schedule();
    }

    public void dispose() {
        closed = true;
        pending.values().forEach(f -> f.cancel(false));
        pending.clear();
        jobs.values().forEach(Job::cancel);
        jobs.clear();
        styles.clear();
    }

    private final class Job {
        final Path pkg, tools;
        final boolean bridge;
        final String prefix;
        volatile Set<String> inputs;
        ScheduledFuture<?> future;
        volatile boolean idleSave;
        boolean accepts(String path) {
            if (!path.startsWith(prefix)) return false;
            String n = path.substring(prefix.length());
            return inputs.contains(n) || (!bridge && n.startsWith("api_") && n.endsWith(".hpp")
                    && !n.contains("/") && !n.contains("~"));
        }
        Job(Path p) {
            pkg = p;
            prefix = p + "/";
            tools = Bridge.tools(p);
            bridge = tools.getFileName().toString().equals("_pycpp");
            inputs = Set.of(bridge ? "pycpp-bridge.hpp" : "api.hpp");
        }
        synchronized void cancel() { if (future != null) future.cancel(false); }
        synchronized void schedule() {
            cancel();
            future = AppExecutorUtil.getAppScheduledExecutorService().schedule(this::sync, idleSave ? 0 : 800, TimeUnit.MILLISECONDS);
        }
        private void message(String text) {
            ApplicationManager.getApplication().invokeLater(() -> {
                if (!project.isDisposed()) StatusBar.Info.set(text, project);
            });
        }
        private final Object gate = new Object();
        void sync() {
            synchronized (gate) {
                if (closed || project.isDisposed() || !Bridge.enabled(pkg)) return;
                try {
                    String cli;
                    try (var stream = Watch.class.getResourceAsStream("/local/pycpp/command.txt")) {
                        cli = new String(Objects.requireNonNull(stream).readAllBytes(),
                                java.nio.charset.StandardCharsets.UTF_8).strip();
                    }
                    var pb = new ProcessBuilder(cli, "sync", ".", "--package", pkg.getFileName().toString())
                            .directory(pkg.getParent().toFile()).redirectErrorStream(true);
                    pb.environment().remove("PYTHONPATH");
                    pb.environment().remove("PYTHONHOME");
                    var child = pb.start();
                    String result = new String(child.getInputStream().readAllBytes()).strip();
                    int status = child.waitFor();
                    if (closed || project.isDisposed() || !Bridge.enabled(pkg)) return;
                    if (status != 0) {
                        Path pending = tools.resolve("cache/watch.txt");
                        if (bridge && Files.isRegularFile(pending)) {
                            var all = new HashSet<>(inputs);
                            all.addAll(Files.readAllLines(pending));
                            inputs = Set.copyOf(all);
                        }
                        message("PyCpp · " + result.replace(prefix,"").lines().findFirst().orElse("see " + tools + "/cache/error.txt"));
                        return;
                    }
                    inputs = Set.copyOf(Files.readAllLines(tools.resolve("cache/inputs.txt")));
                    // Atomic replacement can leave a clean, cached VFS entry until the
                    // next window focus change. Refresh only this stub on our worker.
                    Path stub = (bridge ? tools : pkg).resolve("__init__.pyi");
                    VirtualFile cached = LocalFileSystem.getInstance().findFileByNioFile(stub);
                    if (cached == null || cached.getTimeStamp() != Files.getLastModifiedTime(stub).toMillis()
                            || cached.getLength() != Files.size(stub)) {
                        VfsUtil.markDirtyAndRefresh(false, false, false, stub.toFile());
                    }
                } catch (Exception ex) { message("PyCpp · " + ex.getMessage()); }
            }
        }
    }
}
