import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import java.nio.file.Files;
import java.nio.file.Paths;

public class P1Loop extends GhidraScript {
    private static final long FB = 0x0000B8DCL;
    private static final int FB_SIZE = 0x280 * 280;
    private static final long TEXT = 0x39000L;
    private static final long SP = 0x3D000L;
    private static final long SENTINEL = 0xB000L;

    private static byte[] le16(int v) {
        return new byte[] {(byte)v, (byte)(v >> 8)};
    }
    private static byte[] le32(long v) {
        return new byte[] {(byte)v, (byte)(v >> 8), (byte)(v >> 16), (byte)(v >> 24)};
    }
    private static int be16(byte[] b, int p) { return ((b[p] & 255) << 8) | (b[p + 1] & 255); }
    private static long be32(byte[] b, int p) {
        return ((long)(b[p] & 255) << 24) | ((long)(b[p + 1] & 255) << 16) |
               ((long)(b[p + 2] & 255) << 8) | (b[p + 3] & 255L);
    }

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        byte[] c1 = Files.readAllBytes(Paths.get(a[0]));
        byte[] c4 = Files.readAllBytes(Paths.get(a[1]));
        byte[] labels = Files.readAllBytes(Paths.get(a[2]));
        int selectedRamp = Integer.decode(a[3]);
        int normalRamp = Integer.decode(a[4]);
        String[] expected = a[5].split(",");
        int font = Integer.parseInt(a[6]);
        int count = Integer.parseInt(a[8]);
        EmulatorHelper e = new EmulatorHelper(currentProgram);
        try {
            // Restore the selected font's directory fields to RX little-endian representation.
            int fo = 0x4D010 + 24 * font;
            byte[] f = java.util.Arrays.copyOfRange(c1, fo, fo + 24);
            byte[] fl = new byte[24];
            System.arraycopy(f, 0, fl, 0, 4);
            for (int i = 4; i < 12; i += 2) { fl[i] = f[i + 1]; fl[i + 1] = f[i]; }
            for (int i = 12; i < 24; i += 4) {
                fl[i] = f[i + 3]; fl[i + 1] = f[i + 2]; fl[i + 2] = f[i + 1]; fl[i + 3] = f[i];
            }
            e.writeMemory(toAddr(0xFFE4D010L + 24 * font), fl);

            // Convert descriptor pointers in this font's three glyph tables before loading C4.
            for (int group = 0; group < 3; group++) {
                int lo, hi, po = 12 + group * 4;
                if (group == 0) { lo = f[2] & 255; hi = f[3] & 255; }
                else if (group == 1) { lo = be16(f, 4); hi = be16(f, 8); }
                else { lo = be16(f, 6); hi = be16(f, 10); }
                long ptr = be32(f, po);
                if (ptr < 0x05000000L || hi < lo) continue;
                int base = (int)(ptr - 0x05000000L);
                for (int n = 0; n <= hi - lo; n++) {
                    int p = base + n * 8 + 4;
                    byte t = c4[p]; c4[p] = c4[p + 3]; c4[p + 3] = t;
                    t = c4[p + 1]; c4[p + 1] = c4[p + 2]; c4[p + 2] = t;
                }
            }

            // Load the already converted external glyph resource and prepare palette/CPU RAM.
            e.writeMemory(toAddr(0x05000000L), c4);
            e.writeMemory(toAddr(0xFFA7C3L), new byte[] {0});
            byte[] pal = e.readMemory(toAddr(0xFFE41790L), 0x2000), fixed = new byte[pal.length];
            for (int i = 0; i + 3 < pal.length; i += 4) {
                fixed[i] = pal[i + 2]; fixed[i + 1] = pal[i + 3];
                fixed[i + 2] = pal[i]; fixed[i + 3] = pal[i + 1];
            }
            e.writeMemory(toAddr(0xFFE41790L), fixed);

            byte[] background = new byte[FB_SIZE];
            java.util.Arrays.fill(background, (byte)0xff);
            e.writeMemory(toAddr(FB), background);
            e.writeMemory(toAddr(SENTINEL), new byte[] {0x2e, (byte)0xfe});
            e.setBreakpoint(toAddr(SENTINEL));

            for (int item = 0; item < count; item++) {
                byte[] text = java.util.Arrays.copyOfRange(labels, item * 64, (item + 1) * 64);
                int length = 0;
                while (length < text.length && text[length] != 0) length++;
                text = java.util.Arrays.copyOf(text, length);
                e.writeMemory(toAddr(TEXT), text);
                int top = item * 38;
                int ramp = item == 1 ? selectedRamp : normalRamp;
                int paletteOffset = 0x41790 + 0x6A + ramp * 32 + 30;
                byte[] bgPixel = le16(be16(c1, paletteOffset));
                byte[] rowBackground = new byte[0x280 * 34];
                for (int p = 0; p < rowBackground.length; p += 2) {
                    rowBackground[p] = bgPixel[0];
                    rowBackground[p + 1] = bgPixel[1];
                }
                e.writeMemory(toAddr(FB + top * 0x280L), rowBackground);
                e.writeMemory(toAddr(SP), le32(SENTINEL));
                e.writeMemory(toAddr(SP + 4), le32(ramp));
                e.writeMemory(toAddr(SP + 8), new byte[] {1, 1, 0});
                e.writeMemory(toAddr(SP + 12), le32(SP + 0x40));
                e.writeMemory(toAddr(SP + 16), le32(0));
                byte[] rect = new byte[8];
                System.arraycopy(le16(0), 0, rect, 0, 2);
                System.arraycopy(le16(top), 0, rect, 2, 2);
                System.arraycopy(le16(319), 0, rect, 4, 2);
                System.arraycopy(le16(279), 0, rect, 6, 2);
                e.writeMemory(toAddr(SP + 0x40), rect);
                e.writeRegister("SP", SP);
                e.writeRegister("R1", TEXT);
                e.writeRegister("R2", length);
                e.writeRegister("R3", font);
                e.writeRegister("R4", 0);
                e.writeRegister(e.getPCRegister(), 0xFFF10FAEL);
                boolean ok = e.run(monitor);
                long pc = e.getExecutionAddress().getOffset();
                long width = e.readRegister("R1").longValue();
                long expectedWidth = Long.parseLong(expected[item]);
                println("item=" + item + " bytes=" + length + " ok=" + ok + " pc=" +
                        Long.toHexString(pc) + " width=" + width + " expected=" + expectedWidth);
                if (!ok || pc != SENTINEL || width != expectedWidth)
                    throw new IllegalStateException("P1 loop validation failed at item " + item);
            }
            byte[] fb = e.readMemory(toAddr(FB), FB_SIZE);
            Files.write(Paths.get(a[7]), fb);
            println("framebuffer bytes=" + fb.length);
        } finally { e.dispose(); }
    }
}
