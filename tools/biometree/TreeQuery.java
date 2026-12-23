import java.lang.reflect.*;
import java.util.*;
import java.util.function.Function;
import java.io.*;
public class TreeQuery {
    public static void main(String[] a) throws Exception {
        Class<?> sc = Class.forName("net.minecraft.SharedConstants");
        try { sc.getMethod("tryDetectVersion").invoke(null); } catch (Exception e) {}
        Class.forName("net.minecraft.server.Bootstrap").getMethod("bootStrap").invoke(null);
        Class<?> pre = Class.forName("net.minecraft.world.level.biome.MultiNoiseBiomeSourceParameterList$Preset");
        Method g = pre.getDeclaredMethod("generateOverworldBiomes", Function.class); g.setAccessible(true);
        Function<Object, Object> id = x -> x;
        Object pl = g.invoke(null, id);
        Class<?> plc = Class.forName("net.minecraft.world.level.biome.Climate$ParameterList");
        Method fvi = plc.getMethod("findValueIndex", Class.forName("net.minecraft.world.level.biome.Climate$TargetPoint"));
        Method fbf = plc.getMethod("findValueBruteForce", Class.forName("net.minecraft.world.level.biome.Climate$TargetPoint"));
        Constructor<?> tc = Class.forName("net.minecraft.world.level.biome.Climate$TargetPoint").getDeclaredConstructor(long.class, long.class, long.class, long.class, long.class, long.class);
        tc.setAccessible(true);
        BufferedReader r = new BufferedReader(new FileReader(a[0]));
        PrintWriter w = new PrintWriter(new FileWriter(a[1]));
        String line; long n = 0, diffbf = 0;
        while ((line = r.readLine()) != null) {
            String[] p = line.trim().split(" ");
            if (p[0].equals("R")) { // reset lastResult: new thread equivalent -> use a fresh ParameterList? emulate by brute force marker
                w.println("R"); continue;
            }
            long[] v = new long[6]; for (int i = 0; i < 6; i++) v[i] = Long.parseLong(p[i]);
            Object t = tc.newInstance(v[0], v[1], v[2], v[3], v[4], v[5]);
            Object b = fvi.invoke(pl, t);
            String s = b.toString(); s = s.substring(s.lastIndexOf(':') + 1, s.length() - 1);
            Object bb = fbf.invoke(pl, t);
            String s2 = bb.toString(); s2 = s2.substring(s2.lastIndexOf(':') + 1, s2.length() - 1);
            if (!s.equals(s2)) diffbf++;
            w.println(s + " " + s2); n++;
        }
        w.close();
        System.out.println("n " + n + " index!=brute " + diffbf);
    }
}
