// 通用反汇编区间导出。用法：
//   -postScript DumpRange.java 0xfff11063 0xfff11140 pixel_writer
// 参数：<起始地址> <结束地址> [名称]
import ghidra.app.script.GhidraScript;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.listing.Instruction;

public class DumpRange extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] argv = getScriptArgs();
        if (argv.length < 2) {
            println("usage: DumpRange.java <start> <end> [name]");
            return;
        }
        long first = Long.decode(argv[0]);
        long last = Long.decode(argv[1]);
        String name = argv.length > 2 ? argv[2] : "range";

        AddressSet bounds = new AddressSet(toAddr(first), toAddr(last));
        new DisassembleCommand(toAddr(first), bounds, true).applyTo(currentProgram, monitor);

        println("");
        println("=== " + name + " @ " + toAddr(first) + " - " + toAddr(last) + " ===");
        for (Instruction ins : currentProgram.getListing().getInstructions(bounds, true)) {
            StringBuilder hex = new StringBuilder();
            for (byte b : ins.getBytes()) hex.append(String.format("%02x", b & 0xff));
            println(String.format("%s  %-14s %s", ins.getAddress(), hex, ins));
        }
    }
}
