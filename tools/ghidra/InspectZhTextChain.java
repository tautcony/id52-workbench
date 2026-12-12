// ID-52 1.27 文本绘制链路探针：前导字节判定 -> 字符解码 -> 字形查表 -> 宽度累加。
// 用法（component1.elf 由 tools/id52_unpack.py 产出，已按 4 字节翻转成小端）：
//   analyzeHeadless <proj> <name> -import build/127/component1.elf -noanalysis \
//       -scriptPath tools/ghidra -postScript InspectZhTextChain.java
// 说明：Ghidra 12.0 的 RX 大端取指失效，故镜像先翻转后用 RX:LE:32 载入；
//       ELF 中的虚拟地址与原厂映射一致，脚本里的地址无需换算。
import ghidra.app.script.GhidraScript;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.listing.Instruction;

public class InspectZhTextChain extends GhidraScript {
    private static final Object[][] RANGES = {
        {"lead-byte test (0x81-0x9F | 0xE0-0xEF)", 0xFFE98051L, 0xFFE9806EL},
        {"character decoder (double-byte passthrough)", 0xFFF10F3AL, 0xFFF10FFEL},
        {"glyph descriptor lookup", 0xFFF120A8L, 0xFFF12128L},
        {"encoded string measurement (advance)", 0xFFF122A3L, 0xFFF122ECL},
    };

    private void dump(String name, long first, long last) throws Exception {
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

    @Override
    public void run() throws Exception {
        println("language = " + currentProgram.getLanguage().getLanguageID());
        println("image base = " + currentProgram.getMinAddress());
        for (Object[] range : RANGES) {
            dump((String) range[0], (Long) range[1], (Long) range[2]);
        }
    }
}
