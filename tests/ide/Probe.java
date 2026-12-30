package local.pycpp.probe;

import com.intellij.ide.DataManager;
import com.intellij.openapi.ide.CopyPasteManager;
import com.intellij.ide.impl.OpenProjectTask;
import com.intellij.ide.impl.TrustedProjects;
import com.intellij.openapi.actionSystem.*;
import com.intellij.openapi.application.*;
import com.intellij.openapi.editor.*;
import com.intellij.openapi.editor.actionSystem.*;
import com.intellij.openapi.command.CommandProcessor;
import com.intellij.codeInsight.CodeInsightSettings;
import com.intellij.openapi.fileEditor.*;
import com.intellij.openapi.project.*;
import com.intellij.openapi.project.ex.ProjectManagerEx;
import com.intellij.openapi.vfs.*;
import com.intellij.psi.*;
import java.nio.file.*;
import java.awt.datatransfer.*;
import java.util.List;
import com.intellij.codeInsight.completion.*;
import com.intellij.codeInsight.lookup.*;
import com.redhat.devtools.lsp4ij.LanguageServiceAccessor;
import com.redhat.devtools.lsp4ij.features.selectionRange.LSPSelectionRangeSupport;
import org.eclipse.lsp4j.Position;
import org.eclipse.lsp4j.CompletionParams;
import org.eclipse.lsp4j.SignatureHelpParams;
import org.eclipse.lsp4j.DefinitionParams;
import org.eclipse.lsp4j.TextDocumentIdentifier;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.openapi.fileEditor.FileEditorManager;
import java.util.concurrent.TimeUnit;
import javax.swing.*;

public final class Probe implements ApplicationStarter {
    Project project;
    Editor editor;
    VirtualFile file;
    DataContext data;
    public String getCommandName() { return "pycpp-check"; }
    public int getRequiredModality() { return NOT_IN_EDT; }
    public boolean isHeadless() { return true; }
    void log(String s) { System.out.println("PYCPP-TEST " + s); System.out.flush(); }
    void edt(Runnable r) { ApplicationManager.getApplication().invokeAndWait(r); }
    void open(String name) {
        file = LocalFileSystem.getInstance().findFileByPath(project.getBasePath()+"/"+name);
        if (file == null) throw new AssertionError(name);
        com.intellij.openapi.fileEditor.impl.NonProjectFileWritingAccessProvider.allowWriting(file);
        var mgr = FileEditorManager.getInstance(project);
        editor = mgr.openTextEditor(new OpenFileDescriptor(project, file), true);
        if (editor == null) editor = EditorFactory.getInstance().createEditor(FileDocumentManager.getInstance().getDocument(file), project, file, false);
        editor.getComponent().setSize(1000, 850);
        editor.getComponent().doLayout();
        editor.getContentComponent().setSize(1000, 850);
        var base = DataManager.getInstance().getDataContext(editor.getContentComponent());
        data = com.intellij.openapi.actionSystem.impl.SimpleDataContext.builder()
            .add(CommonDataKeys.EDITOR,editor).add(CommonDataKeys.PROJECT, project)
            .add(CommonDataKeys.VIRTUAL_FILE,file).setParent(base).build();
        log("open " + file.getPath()+" "+editor.getClass()+" "+file.getFileType()+" virtual="+editor.getSettings().isVirtualSpace());
    }
    void type(String s) {
        for (char c: s.toCharArray()) {
            if (c=='\n') action("EditorEnter");
            else TypedAction.getInstance().actionPerformed(editor,c,data);
        }
    }
    void action(String id) {
        ((EditorAction)ActionManager.getInstance().getAction(id)).actionPerformed(editor, data);
    }
    void state(String label) {
        var doc = editor.getDocument();
        var pos = editor.getCaretModel().getLogicalPosition();
        log(label + " " + pos.line + "," + pos.column + " " + doc.getModificationStamp() + " ["+doc.getText().replace("\n","|")+"]");
    }
    void keys(String s) {
        for (char c: s.toCharArray()) edt(()->type(String.valueOf(c)));
    }
    void click(int line, int column) {
        var p = editor.logicalPositionToXY(new LogicalPosition(line,column));
        clicks(p.x+1,p.y,1);
    }
    void clicks(int x, int y, int count) {
        var c = editor.getContentComponent();
        for (int k=1; k<=count; ++k) for (int id : new int[]{501,502,500}) {
            c.dispatchEvent(new java.awt.event.MouseEvent(c,id,System.currentTimeMillis(),
                id==501 ? 1024 : 0,x,y+editor.getLineHeight()/2,k,false,1));
        }
    }
    void openWithClangd(String name) throws Exception {
        edt(()->open(name));
        // Without a running server the IDE already selects individual words.
        var ready = new java.util.concurrent.atomic.AtomicBoolean();
        for (int i=0; i<60 && !ready.get(); i++) {
            Thread.sleep(100);
            edt(()->{
                var psi=PsiDocumentManager.getInstance(project).getPsiFile(editor.getDocument());
                ready.set(psi!=null && LSPSelectionRangeSupport.isSelectionRangesAvailable(psi));
            });
        }
        check(ready.get(),"clangd selection ranges unavailable for "+name);
    }
    void wordSelection(String name) throws Exception {
        openWithClangd(name);
        edt(()->{
            var doc=editor.getDocument();
            long stamp=doc.getModificationStamp();
            String text=doc.getText();
            var selection=editor.getSelectionModel();
            for (String word : List.of("vocab","upperLimit","vector","tokens","size","vocab_size")) {
                int start=word.equals("size") ? text.lastIndexOf(word) : text.indexOf(word);
                check(start>=0,word);
                for (int i : new int[]{0,word.length()/2,word.length()-1}) {
                    var p=editor.offsetToXY(start+i);
                    var next=editor.offsetToXY(start+i+1);
                    selection.removeSelection();
                    clicks(p.x+(next.x-p.x)*(i==0?1:3)/4,p.y,2);
                    check(word.equals(selection.getSelectedText()),
                          "double-click "+word+" at "+i+" selected ["+selection.getSelectedText()+"]");
                }
            }
            action("EditorSelectWord");
            String more=selection.getSelectedText();
            check(more!=null && more.contains("vocab_size") && more.length()>"vocab_size".length(),"extend selection: "+more);
            selection.removeSelection();
            var p=editor.offsetToXY(text.indexOf("vocab")+2);
            clicks(p.x+1,p.y,3);
            check((lineText(0)+"\n").equals(selection.getSelectedText()),"triple click");
            check(stamp==doc.getModificationStamp(),"selection modified text");
            log("WORD_SELECTION "+name+" clangd active, 18 double-clicks, extend and triple-click passed");
        });
    }
    // The headless IDE keeps its clipboard in memory, separate from macOS.
    CopyPasteManager clipboard() {
        check(ApplicationManager.getApplication().isHeadlessEnvironment(),"requires an isolated clipboard");
        return CopyPasteManager.getInstance();
    }
    void fixture(String marked) {
        int a=marked.indexOf('|'), b=marked.lastIndexOf('|');
        var d=editor.getDocument();
        CommandProcessor.getInstance().executeCommand(project,()->ApplicationManager.getApplication()
            .runWriteAction(()->d.setText(marked.replace("|",""))),"Fixture",null);
        editor.getSelectionModel().removeSelection();
        editor.getCaretModel().moveToOffset(a);
        if (a!=b) editor.getSelectionModel().setSelection(a,b-1);
    }
    Transferable copy(String marked) {
        fixture(marked);
        var c=clipboard();
        action("EditorCopy");
        return c.getContents();
    }
    void paste(Transferable value) {
        clipboard().setContents(value);
        action("EditorPaste");
    }
    void pasted(String marked, Transferable value, String insert) {
        fixture(marked);
        int at=marked.indexOf('|');
        String expected=marked.substring(0,at)+insert+marked.substring(marked.lastIndexOf('|')+1);
        paste(value);
        String actual=editor.getDocument().getText();
        check(actual.equals(expected),"paste ["+actual.replace('\n','|')+"] expected ["+expected.replace('\n','|')+"]");
        check(editor.getCaretModel().getOffset()==at+insert.length(),"paste caret ["+actual+"]");
    }
    void pasteCases() throws Exception {
        openWithClangd("demo/src/select.cpp");
        edt(()->{
            fixture("void f() {\n    if constexpr (mode == Mode::First)|\n}");
            action("EditorEnter");
            check(lineText(2).equals("        "),"constexpr indent ["+lineText(2)+"]");
            type("return;");
            action("EditorEnter");
            check(lineText(2).equals("        return;") && lineText(3).equals("    "),"unbraced return");
            fixture("void f() {\n    /**|\n}");
            action("EditorEnter");
            type("中文");
            action("EditorEnter");
            type("next");
            state("COMMENT");
            check(lineText(2).equals("     * 中文") && lineText(3).equals("     * next")
                && lineText(4).equals("     */"),"doc block");
            fixture("    /*|*/");
            action("EditorEnter");
            check(editor.getDocument().getText().equals("    /*\n     * \n     */"),"paired block");
            fixture("    /* note|\n     */");
            action("EditorEnter");
            check(editor.getDocument().getText().equals("    /* note\n     * \n     */"),"existing closer");
            log("ENTER_CASES unbraced control and block comments passed");
        });
        var options=CodeInsightSettings.getInstance();
        int mode=options.REFORMAT_ON_PASTE;
        boolean indent=options.INDENT_TO_CARET_ON_PASTE;
        try {
            edt(()->{
                String block="        if (n) {\n            foo();\n        }";
                String body="if (n) {\n        foo();\n    }";
                var token=copy("        |"+block.substring(8)+"|");
                var whole=copy("|"+block+"|");
                for (int m : new int[]{CodeInsightSettings.NO_REFORMAT,CodeInsightSettings.INDENT_BLOCK,
                        CodeInsightSettings.INDENT_EACH_LINE,CodeInsightSettings.REFORMAT_BLOCK}) {
                    options.REFORMAT_ON_PASTE=m;
                    options.INDENT_TO_CARET_ON_PASTE=m==CodeInsightSettings.NO_REFORMAT;
                    for (var v : List.of(token,whole,new StringSelection(block),new StringSelection(block.substring(8))))
                        pasted("void f() {\n    |\n}",v,body);
                    pasted("void f() {\n|\n}",token,"    "+body);
                    pasted("void f() {\n|    old();\n    old();|\n}",whole,"    "+body);
                }
                options.REFORMAT_ON_PASTE=CodeInsightSettings.NO_REFORMAT;
                options.INDENT_TO_CARET_ON_PASTE=true;
                pasted("void f() {|}",whole,"\n    "+body+"\n");
                pasted("void f() {\n    if (n) {\n    |}\n}",new StringSelection("a();\nb();"),
                    "    a();\n        b();\n    ");
                pasted("void f() {\n    auto step = |;\n}",new StringSelection("[](int n) {\n    return n + 1;\n}"),
                    "[](int n) {\n        return n + 1;\n    }");
                pasted("void f() {\n    if (n) {\n|\n    }\n}",new StringSelection(
                    "// 中文 { }\r\nx  = 1;\r\n\r\nlong_name  = 2;"),"        // 中文 { }\n        x  = 1;\n\n        long_name  = 2;");
                pasted("void f() {\n    |return;\n}",new StringSelection("        g();\n"),"g();\n    ");
                pasted("void f() {\n    |old();|\n}",new StringSelection("        g();"),"g();");
                pasted("void f() {\n    return |a|;\n}",new StringSelection("a  +  b"),"a  +  b");
                pasted("void f() {\n    |  tail\n}",new StringSelection("  "),"  ");
                String raw="  a\n    b\nc";
                pasted("void f() {\n    auto s = R\"doc(\n    |\n)doc\";\n}",new StringSelection(raw),raw);
                String literal="auto s = R\"doc(\n"+raw+"\n)doc\";";
                pasted("void f() {\n    |\n}",new StringSelection(literal+"\nx();"),literal+"\n    x();");
                fixture("void f() {\n    |a();\n    b();\n}");
                editor.getCaretModel().addCaret(new VisualPosition(2,4));
                paste(new StringSelection("x\ny"));
                check(lineText(1).equals("    xa();") && lineText(2).equals("    yb();"),"multi-caret paste");
                editor.getCaretModel().removeSecondaryCarets();
                String change="void f() {\n    |a();\n    b();|\n}";
                pasted(change,token,body);
                var undo=com.intellij.openapi.command.undo.UndoManager.getInstance(project);
                var fe=FileEditorManager.getInstance(project).getSelectedEditor(file);
                String result=editor.getDocument().getText();
                undo.undo(fe);
                check(editor.getDocument().getText().equals(change.replace("|","")),"partial undo of paste");
                undo.redo(fe);
                check(editor.getDocument().getText().equals(result),"partial redo of paste");
            });
            Thread.sleep(500);
            edt(()->check(lineText(2).equals("        foo();"),"paste drift after clangd"));
            var fragment=new java.util.concurrent.atomic.AtomicReference<Transferable>();
            edt(()->fragment.set(copy("        |if (n) {\n            foo();|")));
            openWithClangd("demo/custom/short.hpp");
            edt(()->{
                pasted("void f() {\n|\n}",fragment.get(),"  if (n) {\n      foo();");
                pasted("void f() {\n|\n}",new StringSelection("if (n) {\n  ++n;\n}"),"  if (n) {\n    ++n;\n  }");
                open("plain.cpp");
                String text="if (n) {\n    foo();\n}";
                pasted("void f() {\n    |\n}",new StringSelection(text),text);
                log("PASTE_CASES managed and plain, copy origins, modes, selection, undo and redo passed");
            });
        } finally {
            options.REFORMAT_ON_PASTE=mode;
            options.INDENT_TO_CARET_ON_PASTE=indent;
        }
    }
    void snap(String label) { edt(()->state(label)); }
    void down() {edt(()->{action("EditorDown");action("EditorLineEnd");});}
    void check(boolean ok, String why) { if (!ok) throw new AssertionError(why); }
    int after(String token) {
        var doc = editor.getDocument();
        int offset=doc.getText().indexOf(token);
        check(offset>=0,token);
        return doc.getLineNumber(offset)+1;
    }
    String lineText(int n) {
        var d=editor.getDocument();
        return d.getCharsSequence().subSequence(d.getLineStartOffset(n),d.getLineEndOffset(n)).toString();
    }
    void mark(String stage) {
        LogicalPosition pos=editor.getCaretModel().getLogicalPosition();
        var doc=editor.getDocument();
        log(stage+" line="+pos.line+" col="+pos.column+" stamp="+doc.getModificationStamp()+" text="+lineText(pos.line).replace(" ","·"));
    }
    void save() { edt(()->FileDocumentManager.getInstance().saveDocument(editor.getDocument())); }
    void insert(String after, String word, int expected, boolean vertical, boolean undo) throws Exception {
        edt(()->{
            int line=after(after);
            var doc=editor.getDocument();
            long stamp=doc.getModificationStamp();
            check(lineText(line).isBlank(),"target occupied "+lineText(line));
            if (vertical) { click(line-1,0); action("EditorDown"); action("EditorDown"); action("EditorUp"); }
            else click(line, expected+5);
            check(editor.getCaretModel().getLogicalPosition().line==line,"navigation "+line);
            check(doc.getModificationStamp()==stamp,"navigation modified text");
            mark("NAV "+word);
        });
        String previous=editor.getDocument().getText();
        keys(word.substring(0,1));
        edt(()->{
            mark("FIRST "+word);
            var pos=editor.getCaretModel().getLogicalPosition();
            check(pos.column==expected+1,word+" expected "+(expected+1)+" got "+pos.column);
        });
        keys(word.substring(1));
        edt(()->mark("TYPED "+word));
        Thread.sleep(undo ? 1150 : 80);
        edt(()->{
            var pos=editor.getCaretModel().getLogicalPosition();
            mark("IDLE "+word);
            check(pos.line==after(after) && pos.column==expected+word.length(),"asynchronous drift "+word);
        });
        if (undo) {
            edt(()->{
                var mgr=com.intellij.openapi.command.undo.UndoManager.getInstance(project);
                var fe=FileEditorManager.getInstance(project).getSelectedEditor(file);
                mgr.undo(fe);
                mark("UNDO "+word);
                check(editor.getDocument().getText().equals(previous),"indent not undone");
                mgr.redo(fe);
                mark("REDO "+word);
            });
        }
        Thread.sleep(70);
        edt(()->{
            mark("SETTLED "+word);
            check(lineText(after(after)).equals(" ".repeat(expected)+word),"bad final "+word);
        });
    }
    void complete(String name) throws Exception {
        Thread.sleep(550);
        var server=LanguageServiceAccessor.getInstance(project).getStartedServers().stream().filter(x->x.isActive()).findFirst().orElseThrow();
        // PyCharm ships its own LSP4J. Resolve the server's interface using
        // the LSP4IJ loader, which need not be the platform loader.
        Object rpc=server.getInitializedServer().get(5,TimeUnit.SECONDS);
        var loader=rpc.getClass().getClassLoader();
        Object svc=loader.loadClass("org.eclipse.lsp4j.services.LanguageServer").getMethod("getTextDocumentService").invoke(rpc);
        Class<?> docT=loader.loadClass("org.eclipse.lsp4j.TextDocumentIdentifier");
        Class<?> posT=loader.loadClass("org.eclipse.lsp4j.Position");
        var doc=docT.getConstructor(String.class).newInstance(file.toNioPath().toUri().toString());
        var caret=editor.getCaretModel().getLogicalPosition();
        var pos=posT.getConstructor(int.class,int.class).newInstance(caret.line,caret.column);
        if (name.equals("signature")) {
            String sig=request(svc,loader,"signatureHelp","SignatureHelpParams",doc,pos).toString();
            check(sig.contains("total(int n)") && sig.contains("total(int a, int b)"),"overloads");
            log("SIG "+sig.lines().filter(l->l.contains("label")).toList());
            return;
        }
        String result=request(svc,loader,"completion","CompletionParams",doc,pos).toString();
        log("CANDIDATES "+name+" "+result.lines().filter(l->l.contains("label =")).limit(10).toList());
        try {
            edt(()->new CodeCompletionHandlerBase(CompletionType.BASIC).invokeCompletion(project, editor));
            Thread.sleep(850);
            edt(()->{
                LookupEx lookup=LookupManager.getActiveLookup(editor);
                if(lookup==null) {mark("NO_LOOKUP");return;}
                var chosen=lookup.getItems().stream().filter(x->x.getLookupString().equals(name)).findFirst();
                if(chosen.isEmpty()) {log("lookup missing "+name); lookup.hideLookup(true);return;}
                lookup.setCurrentItem(chosen.get());
                ((com.intellij.codeInsight.lookup.impl.LookupImpl)lookup).finishLookup(Lookup.NORMAL_SELECT_CHAR);
                mark("ACCEPTED");
            });
        } catch(Throwable t) {log("headless completion "+t);}
        var row=lineText(caret.line);
        check(row.contains(name),"completion was not inserted: "+name);
        if(name.equals("count")) {
            keys("++;"); Thread.sleep(550);
            var next=posT.getConstructor(int.class,int.class).newInstance(caret.line,caret.column+1);
            var d=request(svc,loader,"definition","DefinitionParams",doc,next);
            check(d.toString().contains("probe.hpp"), "missing definition");
            log("DEFINITION "+d.toString().replace("\n"," "));
        }
    }
    Object request(Object svc,ClassLoader loader,String name,String cls,Object doc,Object pos) throws Exception {
        Class<?> t=loader.loadClass("org.eclipse.lsp4j."+cls);
        Object arg=t.getConstructor().newInstance();
        t.getMethod("setTextDocument",doc.getClass()).invoke(arg,doc);
        t.getMethod("setPosition",pos.getClass()).invoke(arg,pos);
        var service=loader.loadClass("org.eclipse.lsp4j.services.TextDocumentService");
        var result=(java.util.concurrent.CompletableFuture<?>)service.getMethod(name,t).invoke(svc,arg);
        return result.get(6,TimeUnit.SECONDS);
    }
    void runTest() throws Exception {
        edt(()->open("demo/src/probe.hpp"));
        Thread.sleep(1350);
        keys("class PairStats {\npublic:\nint count;\n\nPairStats(int n) : count(n) {}\nvoid increment(int x);\nstatic int total(int n);\nstatic int total(int a, int b);");
        keys("\nvoid run(int a,\n\nint b) {\nint first = 1;\n\ncall_now(a,\n\nb);\nfor (int i = 0; i < a; ++i) {\nint c = i;\n\nif (b) {\ncount++;\n\ncount--;");
        down();keys(" else {\ncount = 0;");
        down();down();keys("\nswitch (a) {\ncase 1:\nbreak;");
        down();down();keys("\nprivate:\nint other;\nvoid call_now(int, int, int) {}");down();keys(";");snap("inline");
        insert("int count;", "int spare;",4,false,false);
        save();
        Thread.sleep(1100);
        snap("saved");
        edt(()->{FileEditorManager.getInstance(project).closeFile(file);open("demo/src/probe.hpp");});
        insert("count++;","count += 2;",16,false,true);
        insert("int c = i;","c++;",12,true,false);
        insert("int first =","first++;",8,false,false);
        insert("void run(","int middle,",13,true,false);
        insert("call_now(a,","middle,",17,false,false);
        Thread.sleep(1400);snap("afterSync");
        edt(()->{
            String s=editor.getDocument().getText();
            for(String row:List.of("public:","private:","            } else {","        case 1:","            break;",
                    "             int b) {","                 b);"))
                check(s.contains("\n"+row+"\n"),"wrong alignment "+row);
        });
        edt(()->open("demo/src/probe.cpp"));
        Thread.sleep(400);
        keys("#include <vector>\n#include \"probe.hpp\"\nvoid PairStats::increment(int x) {\nint v = x;\n\nfor (int i = 0; i < x; ++i) {\nv++;\n\nif (v) {\nv--;\n\ncount += v;\nfor (int j = 0; j < i; ++j) {\nint sample = v;\n\nsample++;");
        snap("cpp");
        save();
        insert("int v =","v *= 2;",4,true,false);
        insert("v++;","v += i;",8,false,false);
        insert("v--;","++count;",12,false,false);
        insert("int sample =","sample += j;",16,true,false);
        snap("cppFinal");
        down();down();down();keys("\nPairStats obj(1);\nPairStats *ptr = &obj;\nobj.");complete("count");
        keys("\nptr->");complete("count");keys("\nPairStats::");complete("total");
        if (!lineText(editor.getCaretModel().getLogicalPosition().line).contains("(")) keys("(");
        complete("signature");keys("1, 2);");snap("completeFinal");
        keys("\nstd::vector<std::pair<int, int>> pairs;");
        snap("template");
        save();
        edt(()->{
            var doc=editor.getDocument();
            var text=doc.getText();
            check(text.contains("        PairStats::total(1, 2);") &&
                    text.contains("        std::vector<std::pair<int, int>> pairs;"),"insertion drift");
            check(!text.contains("pairs;;"),"duplicate semicolon");
        });
        var path = Path.of(project.getBasePath(),"demo","_pycpp","__init__.pyi");
        var stub = Files.readString(path);
        log("STUB "+stub.replace("\n","|"));
        check(stub.contains("middle: int") && stub.contains("count: int"),"idle sync");
        edt(()->open("demo/src/typing.cpp"));
        keys("void edit() {\nint a;\n\nint b;\n\nint c;");
        // Spaces on an existing line remain editable, including a deliberate
        // backspace from the expected indentation before entering text.
        edt(()->{click(2,14); action("EditorBackSpace"); mark("BACKSPACE");});
        var chosenColumn=editor.getCaretModel().getLogicalPosition().column;
        keys("v");
        edt(()->{mark("MANUAL");check(editor.getCaretModel().getLogicalPosition().column==chosenColumn+1,"manual indent");});
        edt(()->{click(4,14); action("EditorLeft"); action("EditorLeft");});
        keys("w");
        edt(()->{mark("LEFT"); check(lineText(4).indexOf("w")==2,"horizontal positioning");});
        edt(()->{
            var d=editor.getDocument();
            int n=after("int a;")-1;
            editor.getSelectionModel().setSelection(d.getLineStartOffset(n)+4,d.getLineEndOffset(n));
        });
        keys("int changed;");
        edt(()->{mark("REPLACE");check(lineText(1).equals("    int changed;"),"selection");});
        edt(()->{
            editor.getCaretModel().moveToLogicalPosition(new LogicalPosition(1,4));
            editor.getCaretModel().addCaret(new VisualPosition(3,4));
        });
        keys("x");
        edt(()->{
            check(lineText(1).contains("xint changed;") && lineText(3).contains("xint b;"),"multiple carets");
            editor.getCaretModel().removeSecondaryCarets();
            mark("MULTI");
            editor.getCaretModel().moveToLogicalPosition(new LogicalPosition(5,10));
            action("EditorEnter");
            paste(new StringSelection("int pasted;"));
            mark("PASTE");
            check(lineText(6).equals("    int pasted;"),"paste changed");
        });
        keys("\nif (pasted) {\n++pasted;");
        edt(()->{
            var d=editor.getDocument();
            int n=after("++pasted;");
            check(lineText(n).strip().equals("}"),"missing auto brace");
            editor.getCaretModel().moveToOffset(d.getLineStartOffset(n));
            editor.getSelectionModel().setSelection(d.getLineStartOffset(n),d.getLineEndOffset(n));
            action("EditorDelete");
            check(lineText(n).isEmpty(),"closing row not empty");
        });
        keys("}");
        edt(()->{mark("CLOSE");check(lineText(after("++pasted;")).equals("    }"),"typed brace");});
        edt(()->open("demo/custom/short.hpp"));
        Thread.sleep(300);
        keys("class Short {\npublic:\nvoid f() {\nint a;\n\nint b;");
        save();
        insert("int a;","int mid;",4,false,false);
        edt(()->{check(lineText(2).equals("  void f() {"),"custom style");mark("TWO_SPACE_STYLE");});
        edt(()->open("use.py"));
        keys("from demo import PairStats\ns = PairStats(1)\ns.");
        Thread.sleep(600);
        edt(()->new CodeCompletionHandlerBase(CompletionType.BASIC).invokeCompletion(project,editor));
        Thread.sleep(850);
        edt(()->{
            LookupEx lookup=LookupManager.getActiveLookup(editor);
            check(lookup != null, "Python lookup unavailable");
            if(lookup!=null) {
                var names=lookup.getItems().stream().map(x->x.getLookupString()).toList();
                check(names.containsAll(List.of("run","count","increment","spare","total")) &&
                      !names.contains("other"),"Python stub resolution "+names);
                log("PYTHON_LOOKUP "+lookup.getItems().stream().map(x->x.getLookupString()).limit(25).toList());
                lookup.hideLookup(true);
            }
        });
        wordSelection("demo/src/select.hpp");
        wordSelection("demo/src/select.cpp");
        edt(()->open("plain.cpp"));
        keys("void f() {\n\n");
        edt(()->{click(1,0);mark("OUTSIDE");});
        keys("x");
        edt(()->check(lineText(1).startsWith("x"),"unmanaged editor affected"));
        pasteCases();
    }
    @Override public void main(List<String> args) {
        try {
            Path root = Path.of(System.getProperty("probe.project")).toRealPath();
            log("starter "+root);
            project = ProjectManagerEx.getInstanceEx().openProject(root, OpenProjectTask.build());
            if (project==null) throw new AssertionError("project open failed");
            log("opened "+project.getBasePath()+" trusted="+ TrustedProjects.isTrusted(project));
            edt(()->{
                var modules=com.intellij.openapi.module.ModuleManager.getInstance(project).getModules();
                var dir=LocalFileSystem.getInstance().findFileByPath(project.getBasePath());
                var index=com.intellij.openapi.roots.ProjectFileIndex.getInstance(project);
                if(modules.length>0 && !index.isInContent(dir))
                    com.intellij.openapi.roots.ModuleRootModificationUtil.addContentRoot(modules[0],dir);
                log("modules "+modules.length+" rootInContent="+index.isInContent(dir));
            });
            DumbService.getInstance(project).waitForSmartMode();
            runTest();
            edt(()->FileEditorManager.getInstance(project).closeFile(file));
            edt(()->ProjectManagerEx.getInstanceEx().closeAndDispose(project));
            log("PASS");
            System.exit(0);
        } catch(Throwable t) {
            t.printStackTrace();
            log("FAILED "+t);
            System.exit(1);
        }
    }
}
