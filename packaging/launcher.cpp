// Resolve the real bundle from any Homebrew symlink, including opt and ~/.local.
#include <mach-o/dyld.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char** argv) {
    char path[PATH_MAX], resolved[PATH_MAX];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size) || !realpath(path, resolved)) {
        fputs("pycpp: could not locate the installed executable\n", stderr);
        return 1;
    }
    const char suffix[] = "/PyCpp.app/Contents/MacOS/pycpp";
    size_t n = strlen(resolved);
    if (n < sizeof(suffix) || strcmp(resolved + n - (sizeof(suffix) - 1), suffix)) {
        fputs("pycpp: launch the Homebrew installation of PyCpp\n", stderr);
        return 1;
    }
    strcpy(resolved + n - (sizeof(suffix) - 1), "/bin/python");
    char isolated[] = "-I";
    char no_cache[] = "-B";
    char command[] = "-c";
    char code[] = "import pycppkit; pycppkit.main()";
    char** args = static_cast<char**>(calloc(static_cast<size_t>(argc) + 5, sizeof(char*)));
    if (!args) return 1;
    args[0] = resolved;
    args[1] = isolated;
    args[2] = no_cache;
    args[3] = command;
    args[4] = code;
    for (int i = 1; i < argc; ++i) args[i+4] = argv[i];
    execv(resolved, args);
    perror("pycpp: unable to start the Homebrew Python environment");
    free(args);
    return 1;
}
