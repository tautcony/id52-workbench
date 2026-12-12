// Execute the firmware decoder and fff122a3 measurement loop in Ghidra PCode.
import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Arrays;

public class MeasureP1 extends GhidraScript {
    static final long SP0 = 0x38000L;
    static final long IN = 0x30000L;
    static final long STOP = 0xB000L;

    public void run() throws Exception {
        String[] args = getScriptArgs();
        byte[] c1 = Files.readAllBytes(Paths.get(args[0]));
        byte[] labels = Files.readAllBytes(Paths.get(args[1]));
        byte[] c4 = Files.readAllBytes(Paths.get(args[2]));
        int rowFont = Integer.decode(args[3]);
        EmulatorHelper emu = new EmulatorHelper(currentProgram);
        try {
            emu.writeMemory(toAddr(STOP), new byte[] {0x2e, (byte) 0xfe});
            emu.setBreakpoint(toAddr(0xFFF122EEL));
            emu.writeMemory(toAddr(0x05000000L), c4);

            // c1 patch image stores >BBBBHHHHIII; firmware PCode reads native RX:LE.
            for (int i = 0; i < 9; i++) {
                int offset = 0x4d010 + i * 24;
                byte[] record = new byte[24];
                System.arraycopy(c1, offset, record, 0, 4);
                for (int j = 4; j < 12; j += 2) {
                    record[j] = c1[offset + j + 1];
                    record[j + 1] = c1[offset + j];
                }
                for (int j = 12; j < 24; j += 4) {
                    record[j] = c1[offset + j + 3];
                    record[j + 1] = c1[offset + j + 2];
                    record[j + 2] = c1[offset + j + 1];
                    record[j + 3] = c1[offset + j];
                }
                emu.writeMemory(toAddr(0xFFE4D010L + i * 24), record);
            }

            for (int i = 0; i < 7; i++) {
                int offset = i * 64;
                int length = 0;
                while (length < 64 && labels[offset + length] != 0) {
                    length++;
                }
                emu.writeMemory(toAddr(IN), Arrays.copyOfRange(labels, offset, offset + length));
                long sp = SP0;
                emu.writeRegister("SP", sp);
                emu.writeMemory(toAddr(sp + 0x28), new byte[] {1, 0});
                emu.writeRegister("R6", 0);
                emu.writeRegister("R10", length);
                emu.writeRegister("R9", IN);
                // title uses font record 4; list rows use rowFont.
                emu.writeRegister("R11", i == 0 ? 4 : rowFont);
                emu.writeRegister("R13", 0);
                emu.writeRegister("R7", 0);
                emu.writeRegister("R8", 0);
                emu.writeRegister("R12", 0);
                emu.writeRegister(emu.getPCRegister(), 0xFFF122A3L);

                boolean ok = emu.run(monitor);
                long pc = emu.getExecutionAddress().getOffset();
                println("line=" + i + " bytes=" + length + " measure_ok=" + ok
                        + " stop=" + Long.toHexString(pc)
                        + " consumed=" + emu.readRegister("R6").longValue()
                        + " advance=" + emu.readRegister("R8").longValue()
                        + " glyphs=" + emu.readRegister("R13").longValue()
                        + " err=" + emu.getLastError());
            }
        } finally {
            emu.dispose();
        }
    }
}
