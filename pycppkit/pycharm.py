"""Stage the IDE integration at init time, never in Homebrew's install sandbox."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from . import VERSION, tool_prefix
from .project import FORMAT
from .runtime import digest, write

SOURCE = Path(__file__).with_name('ide')
LSP_HASH = '3adbf7f866f07721275bf7fb5722ce0b91213248f3a9a82c4530acb16994796f'
LEGACY = '440a53706891873699425293f91aadd94afec69f33e0937485542e3a66477193'


def discover():
    explicit = os.getenv('PYCPP_PYCHARM')
    if explicit:
        apps = [Path(explicit).expanduser()]
    else:
        apps = [app for folder in (Path('/Applications'), Path.home()/'Applications')
                for pattern in ('PyCharm.app', 'PyCharm*.app', 'JetBrains Toolbox/PyCharm*.app')
                for app in folder.glob(pattern)]
    for app in apps:
        contents = app/'Contents'
        info = contents/'Resources/product-info.json'
        if info.exists():
            data = json.loads(info.read_text())
            if data.get('productCode') in ('PY', 'PC'):
                return contents, data
    raise ValueError('Set PYCPP_PYCHARM to the path of PyCharm.app, or use init --no-ide.')


def setup():
    app, data = discover()
    branch = data['buildNumber'].split('.')[0]
    if not branch.isdigit() or int(branch) < 252:
        raise ValueError('PyCharm 2025.2+ required. Use init --no-ide for CLI only.')
    config = Path.home()/'Library/Application Support/JetBrains'/data['dataDirectoryName']
    plugins = Path(os.environ.get('PYCPP_PLUGINS', config/'plugins')).expanduser()
    disabled = plugins.parent/'disabled_plugins.txt'
    ids = {'dev.opusarc.pycpp', 'com.redhat.devtools.lsp4ij'}
    if disabled.is_file() and ids.intersection(disabled.read_text().splitlines()):
        raise ValueError('Enable PyCpp and LSP4IJ in PyCharm or use init --no-ide.')
    lsp = plugins/'lsp4ij'
    jar = plugins/'pycpp/lib/pycpp.jar'
    for path in (lsp, jar.parent.parent, jar.parent, jar):
        if path.is_symlink():
            raise ValueError(f'Refusing symlink {path}. Use init --no-ide to skip plugin setup.')
    archive = Path(sys.prefix)/'lsp4ij.zip'
    cli = tool_prefix()/'bin/pycpp'
    if not cli.is_file():
        raise ValueError(f'Missing PyCpp launcher at {cli}')
    plugins.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=plugins) as work:
        work = Path(work)
        add_lsp = not lsp.exists()
        if add_lsp:
            if digest(archive) != LSP_HASH:
                raise ValueError('Missing verified LSP4IJ archive. Reinstall via brew, or install LSP4IJ in PyCharm.')
            with zipfile.ZipFile(archive) as z:
                z.extractall(work)
        lib = (work/'lsp4ij' if add_lsp else lsp)/'lib'
        jars = sorted(p for p in lib.glob('lsp4ij-*.jar') if 'searchableOptions' not in p.name)
        if len(jars) != 1:
            raise ValueError('Unrecognized LSP4IJ installation. Check the PyCharm Plugins page.')
        key = hashlib.sha256((VERSION + data['buildNumber'] + str(cli) + digest(jars[0])).encode())
        for src in sorted(SOURCE.rglob('*')):
            if src.suffix in ('.java', '.xml', '.svg'):
                key.update(src.read_bytes())
        key.update(FORMAT.encode())
        signature = key.hexdigest().encode()
        if jar.exists() and digest(jar) != LEGACY:
            try:
                with zipfile.ZipFile(jar) as z:
                    if z.read('local/pycpp/installation') == signature and not add_lsp:
                        return
            except (KeyError, zipfile.BadZipFile):
                raise ValueError(f'Unrecognized plugin {jar}. Left untouched.') from None
        javac = app/'jbr/Contents/Home/bin/javac'
        if not javac.exists():
            raise ValueError('PyCharm JBR javac not found. Use a full PyCharm install or init --no-ide.')
        cp = os.pathsep.join(str(d/'*') for d in (lib, app/'lib', app/'lib/modules'))
        classes = work/'classes'
        classes.mkdir()
        subprocess.run([javac, '-proc:none', '-classpath', cp, '-d', classes,
                        *sorted((SOURCE/'src').glob('*.java'))], check=True)
        descriptor = (SOURCE/'META-INF/plugin.xml').read_text().replace('BUILD_BRANCH', branch)
        with zipfile.ZipFile(work/'pycpp.jar', 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('META-INF/plugin.xml', descriptor)
            z.writestr('local/pycpp/command.txt', str(cli))
            z.writestr('local/pycpp/installation', signature)
            z.writestr('local/pycpp/default-format.txt', FORMAT)
            for file in sorted((SOURCE/"icons").glob("*.svg")):
                z.write(file, file.relative_to(SOURCE))
            for file in sorted(classes.rglob('*.class')):
                z.write(file, file.relative_to(classes))
        if add_lsp:
            (work/'lsp4ij').rename(lsp)
        jar.parent.mkdir(parents=True, exist_ok=True)
        write(jar, (work/'pycpp.jar').read_bytes())
    print(f'Installed PyCpp for {data["dataDirectoryName"]}. Restart PyCharm once if it is open.')
