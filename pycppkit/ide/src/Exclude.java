package local.pycpp;

import com.intellij.openapi.project.Project;
import com.intellij.openapi.roots.impl.DirectoryIndexExcludePolicy;
import com.intellij.openapi.vfs.VfsUtilCore;

public final class Exclude implements DirectoryIndexExcludePolicy {
    private final Project project;
    public Exclude(Project project) { this.project = project; }

    public String[] getExcludeUrlsForProject() {
        return Bridge.packages(project).stream()
            .map(d -> VfsUtilCore.pathToUrl(Bridge.tools(d).resolve("cache").toString())).toArray(String[]::new);
    }
}
