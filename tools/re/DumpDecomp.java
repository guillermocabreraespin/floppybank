import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.listing.*;
import java.io.*;
public class DumpDecomp extends GhidraScript {
  public void run() throws Exception {
    String out = getScriptArgs()[0];
    DecompInterface d = new DecompInterface(); d.openProgram(currentProgram);
    PrintWriter w = new PrintWriter(new FileWriter(out));
    FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
    int n=0;
    for (Function f : it) { if (f.isThunk()) continue;
      DecompileResults r = d.decompileFunction(f, 60, monitor);
      w.println("/* ==== " + f.getName() + " @ " + f.getEntryPoint() + " ==== */");
      if (r.decompileCompleted()) w.println(r.getDecompiledFunction().getC()); else w.println("// FAIL");
      n++;
    }
    w.close(); println("decompiled " + n);
  }
}
