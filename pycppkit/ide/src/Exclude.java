package local.pycpp;

import com.intellij.openapi.project.Project;
import com.intellij.openapi.roots.impl.DirectoryIndexExcludePolicy;
import com.intellij.openapi.vfs.VfsUtilCore;
import java.nio.file.*;

public final class Exclude implements DirectoryIndexExcludePolicy {
    private final Project project;
    public Exclude(Project project) { this.project = project; }

    public String[] getExcludeUrlsForProject() {
        if (project.getBasePath() == null) return new String[0];
        try (var dirs = Files.list(Path.of(project.getBasePath()))) {
            return dirs.filter(Bridge::enabled)
                .map(d -> VfsUtilCore.pathToUrl(d.resolve("tools/cache").toString())).toArray(String[]::new);
        } catch (java.io.IOException ex) { return new String[0]; }
    }
}
