import json, os, subprocess, sys, zipfile
from pathlib import Path
# Launch only the isolated fixture created by test_editor.py.
root=Path(sys.argv[1]).resolve()
assert (root/'project/demo/_pycpp/pycpp.json').is_file()
source=Path(__file__).parent.resolve()
app=Path('/Applications/PyCharm.app/Contents')
jb=app/'jbr/Contents/Home/bin'
launch=json.loads((app/'Resources/product-info.json').read_text())['launch'][0]
code=root/'code'
plugins=root/'config/plugins'
cp=os.pathsep.join(str(p/'*') for p in [plugins/'lsp4ij/lib',app/'lib',app/'lib/modules',plugins/'pycpp/lib'])
subprocess.run([jb/'javac','-proc:none','-classpath',cp,'-d',code,source/'Probe.java'],check=True)
jar=plugins/'pycpp-probe/lib/pycpp-probe.jar'
jar.parent.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(jar,'w') as z:
    z.writestr('META-INF/plugin.xml','''<idea-plugin><id>local.pycpp.probe</id><name>PyCpp test driver</name><vendor>Local</vendor><version>1</version><depends>com.intellij.modules.platform</depends><depends>com.redhat.devtools.lsp4ij</depends><depends>dev.opusarc.pycpp</depends><extensions defaultExtensionNs="com.intellij"><appStarter id="pycpp-check" implementation="local.pycpp.probe.Probe" /></extensions></idea-plugin>''')
    for p in code.rglob('*.class'): z.write(p,p.relative_to(code))
args=[str(jb/'java'),'-Xmx1400m','-Djava.awt.headless=true','-Dapple.awt.UIElement=true','-Didea.is.internal=false','-Didea.initially.ask.config=false','-Didea.home.path='+str(app),'-Didea.trust.all.projects=true','-Dprobe.project='+str(root/'project')]
args.extend(a.replace('$APP_PACKAGE',str(app.parent)) for a in launch['additionalJvmArguments'] if not a.startswith(('-Didea.paths.selector=', '-Dsplash=')))
args.extend('-Didea.'+n+'.path='+str(root/d) for n,d in [('config','config'),('system','system'),('plugins','config/plugins'),('log','log')])
args+=['-cp',os.pathsep.join(str(app/'lib'/name) for name in launch['bootClassPathJarNames']),launch['mainClass'],'pycpp-check']
for p in ('probe.hpp','probe.cpp'):
    assert (root/'project/demo/src'/p).read_bytes() == b''
log=root/'driver.log'
with log.open('wb') as out:
    run=subprocess.run(args,cwd=root,stdout=out,stderr=subprocess.STDOUT,timeout=95)
text=log.read_text(errors='replace')
print('\n'.join(r for r in text.splitlines() if 'PYCPP-TEST' in r))
if run.returncode: print(text[-2500:])
assert 'PYCPP-TEST PASS' in text
sys.exit(run.returncode)
