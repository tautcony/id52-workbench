// 查找关键函数的所有调用点，并导出调用点前后窗口的指令。
import ghidra.app.script.GhidraScript;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.program.model.address.Address;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;
import ghidra.program.model.listing.Instruction;

public class FindRefs extends GhidraScript {
    private static final Object[][] TARGETS = {
        {"pixel_writer", 0xFFF11063L},
        {"select_style", 0xFFF090BCL},
        {"charcode", 0xFFF10F3AL},
        {"glyph_lookup", 0xFFF120A8L},
    };

    @Override
    public void run() throws Exception {
        for (Object[] t : TARGETS) {
            Address a = toAddr((Long) t[1]);
            println("");
            println("=== refs to " + t[0] + " @" + a + " ===");
            ReferenceIterator it = currentProgram.getReferenceManager().getReferencesTo(a);
            int n = 0;
            for (Reference r : it) {
                println("  from " + r.getFromAddress() + "  " + r.getReferenceType());
                n++;
            }
            println("  total " + n);
        }
    }
}
