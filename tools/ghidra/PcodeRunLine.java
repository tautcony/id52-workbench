// 批量调用固件 pixel_writer 画一行字，输出帧缓冲。
// 用法: -postScript PcodeRunLine.java <ramp> <out.bin> <off,w,h,stride,top,x;...> [component4.bin]
import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

public class PcodeRunLine extends GhidraScript {
    private static final long C4_BASE = 0x05000000L;
    private static final long RAM_GLOBALS = 0xFFA7C3L;
    private static final long FB_BASE = 0x0000B8DCL;
    private static final int FB_STRIDE = 0x280;
    private static final long STACK_TOP = 0x00038000L;
    private static final long SENTINEL = 0x0000B000L;

    private static byte[] slice(byte[] src, int off, int len) {
        byte[] out = new byte[len];
        int n = Math.min(len, src.length - off);
        if (n > 0) System.arraycopy(src, off, out, 0, n);
        return out;
    }

    private static byte[] le16(int v) {
        return new byte[] {(byte) (v & 0xff), (byte) ((v >> 8) & 0xff)};
    }

    private static byte[] le32(long v) {
        return new byte[] {(byte) (v & 0xff), (byte) ((v >> 8) & 0xff),
                           (byte) ((v >> 16) & 0xff), (byte) ((v >> 24) & 0xff)};
    }

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        int defaultRamp = Integer.decode(a[0]);
        String outPath = a[1];
        String spec = a[2];

        Path c4Path = a.length > 3 ? Paths.get(a[3])
            : Paths.get(System.getProperty("user.dir"), "build", "127", "component4.bin");
        byte[] c4 = Files.readAllBytes(c4Path);

        EmulatorHelper emu = new EmulatorHelper(currentProgram);
        try {
            emu.writeMemory(toAddr(RAM_GLOBALS), new byte[] {0});
            emu.writeMemory(toAddr(SENTINEL), new byte[] {0x2e, (byte) 0xfe});
            emu.setBreakpoint(toAddr(SENTINEL));

            // c1 镜像是 4 字节翻转的：每 4 字节 [a b c d] 变成 [c d a b]，
            // 16 位表项因此两两换位。这里把调色板区还原成"字序正确 + 字节交换"。
            long palAddr = 0xFFE41790L;
            int palLen = 0x2000;
            byte[] pal = emu.readMemory(toAddr(palAddr), palLen);
            byte[] fixed = new byte[palLen];
            for (int i = 0; i + 3 < palLen; i += 4) {
                fixed[i] = pal[i + 2];
                fixed[i + 1] = pal[i + 3];
                fixed[i + 2] = pal[i];
                fixed[i + 3] = pal[i + 1];
            }
            emu.writeMemory(toAddr(palAddr), fixed);

            int drawn = 0;
            for (String item : spec.split(";")) {
                if (item.isBlank()) continue;
                String[] f = item.split(",");
                int off = Integer.decode(f[0]);
                int w = Integer.decode(f[1]);
                int h = Integer.decode(f[2]);
                int stride = Integer.decode(f[3]);
                int top = Integer.decode(f[4]);
                int x = Integer.decode(f[5]);
                int ramp = f.length > 6 ? Integer.decode(f[6]) : defaultRamp;

                // 字形像素按 64 KiB 页铺入
                int pageBase = off & ~0xFFFF;
                emu.writeMemory(toAddr(C4_BASE + pageBase), slice(c4, pageBase, 0x10000));

                long sp = STACK_TOP;
                emu.writeRegister("R1", C4_BASE + off);
                emu.writeRegister("R2", ramp);
                emu.writeRegister("R3", 1);
                emu.writeRegister("R4", sp + 0x40);
                emu.writeMemory(toAddr(sp + 0x40), new byte[] {
                    (byte) (x & 0xff), (byte) ((x >> 8) & 0xff),
                    (byte) (top & 0xff), (byte) ((top >> 8) & 0xff)});
                emu.writeMemory(toAddr(sp), new byte[] {
                    (byte) (w & 0xff), (byte) ((w >> 8) & 0xff),
                    (byte) (h & 0xff), (byte) ((h >> 8) & 0xff),
                    (byte) (stride & 0xff), (byte) ((stride >> 8) & 0xff)});
                emu.writeMemory(toAddr(sp - 4), le32(SENTINEL));
                emu.writeRegister("SP", sp - 4);
                emu.writeRegister(emu.getPCRegister(), 0xFFF11063L);

                boolean ok = emu.run(monitor);
                if (!ok) {
                    throw new Exception("pixel_writer failed at item " + drawn + ": " + emu.getLastError());
                }
                if (drawn == 0) {
                    println(String.format("after #0: R2=0x%x R6=0x%x R7=0x%x R1=0x%x",
                        emu.readRegister("R2").longValue(),
                        emu.readRegister("R6").longValue(),
                        emu.readRegister("R7").longValue(),
                        emu.readRegister("R1").longValue()));
                    byte[] probe = emu.readMemory(toAddr(0xFFE417E0L), 0x60);
                    StringBuilder sb = new StringBuilder();
                    for (int i = 0; i < probe.length; i += 2) {
                        sb.append(String.format("%02x%02x ", probe[i], probe[i + 1]));
                    }
                    println("mem@ffe417e0: " + sb);
                }
                drawn++;
            }
            println("drawn=" + drawn + "/" + spec.split(";").length);

            byte[] fb = emu.readMemory(toAddr(FB_BASE), FB_STRIDE * 280);
            Files.write(Paths.get(outPath), fb);
            int nz = 0;
            for (byte b : fb) if (b != 0) nz++;
            println("framebuffer non-zero = " + nz);
        } finally {
            emu.dispose();
        }
    }
}
