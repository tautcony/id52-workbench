// Trace call sites of the known text decoder and dump their containing functions.
// Run against component1.elf with Ghidra analysis enabled; output is intended as
// reproducible static evidence, not as a claim of runtime state.
import ghidra.app.script.GhidraScript;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.InstructionIterator;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;

public class TraceMenu127 extends GhidraScript {
    private static final long DECODER = 0xFFF10F3AL;

    private void dumpFunctionAt(long addr) throws Exception {
        Function fn = currentProgram.getFunctionManager().getFunctionContaining(toAddr(addr));
        println("\nANCHOR " + toAddr(addr) + " function=" +
                (fn == null ? "<none>" : fn.getName()+" "+fn.getEntryPoint()+".."+fn.getBody().getMaxAddress()));
        if (fn == null) return;
        InstructionIterator it = currentProgram.getListing().getInstructions(fn.getBody(), true);
        while (it.hasNext()) {
            Instruction ins = it.next();
            StringBuilder hex = new StringBuilder();
            for (byte b : ins.getBytes()) hex.append(String.format("%02x", b & 0xff));
            println(String.format("%s  %-14s %s", ins.getAddress(), hex, ins));
        }
    }

    private void dumpRange(long first, long last) throws Exception {
        AddressSet bounds = new AddressSet(toAddr(first), toAddr(last));
        new DisassembleCommand(toAddr(first), bounds, true).applyTo(currentProgram, monitor);
        println("\nRANGE " + toAddr(first) + ".." + toAddr(last));
        for (Instruction ins : currentProgram.getListing().getInstructions(bounds, true)) {
            StringBuilder hex = new StringBuilder();
            for (byte b : ins.getBytes()) hex.append(String.format("%02x", b & 0xff));
            println(String.format("%s  %-14s %s", ins.getAddress(), hex, ins));
        }
    }

    private void dumpReferencesAt(long addr) throws Exception {
        Address target = toAddr(addr);
        println("\nREFERENCES TO " + target);
        ReferenceIterator it = currentProgram.getReferenceManager().getReferencesTo(target);
        while (it.hasNext()) {
            Reference ref = it.next();
            println("CALLSITE " + ref.getFromAddress() + " " + ref.getReferenceType());
            dumpFunctionAt(ref.getFromAddress().getOffset());
        }
    }

    @Override
    public void run() throws Exception {
        Address target = toAddr(DECODER);
        println("program=" + currentProgram.getName() + " language=" + currentProgram.getLanguage().getLanguageID());
        println("decoder=" + target);
        ReferenceIterator refs = currentProgram.getReferenceManager().getReferencesTo(target);
        while (refs.hasNext() && !monitor.isCancelled()) {
            Reference ref = refs.next();
            Function fn = currentProgram.getFunctionManager().getFunctionContaining(ref.getFromAddress());
            println("\nREF " + ref.getFromAddress() + " type=" + ref.getReferenceType() +
                    " function=" + (fn == null ? "<none>" : fn.getName()+" "+fn.getEntryPoint()+".."+fn.getBody().getMaxAddress()));
            if (fn == null) continue;
            for (Instruction ins : currentProgram.getListing().getInstructions(fn.getBody(), true)) {
                StringBuilder hex = new StringBuilder();
                for (byte b : ins.getBytes()) hex.append(String.format("%02x", b & 0xff));
                println(String.format("%s  %-14s %s", ins.getAddress(), hex, ins));
            }
        }
        dumpFunctionAt(0xFFF1E231L); // 1.27 settings-list renderer
        dumpFunctionAt(0xFFF090BCL); // row text-style selector
        dumpFunctionAt(0xFFF121D7L); // clipped text wrapper
        dumpFunctionAt(0xFFF12219L); // text draw setup
        dumpFunctionAt(0xFFF09241L);
        dumpFunctionAt(0xFFF091E4L);
        dumpFunctionAt(0xFFF090D3L);
        dumpFunctionAt(0xFFF0918EL);
        dumpFunctionAt(0xFFF124A9L);
        dumpReferencesAt(0xFFF1E231L);
        dumpReferencesAt(0xFFF22823L);
        dumpRange(0xFFE77343L, 0xFFE77372L); // system-language getter
        dumpRange(0xFFE7738AL, 0xFFE773CAL); // display-language getter
        dumpRange(0xFFE8B29FL, 0xFFE8B2B5L); // store mode/display bytes in RAM
    }
}
