import java.lang.reflect.*;
import java.util.*;
import java.util.function.Function;
import java.io.*;

public class TreeDump {
    static PrintWriter out;
    static Field fSpace, fChildren, fValue;
    static void dump(Object node, int depth) throws Exception {
        Object[] space = (Object[]) fSpace.get(node);
        StringBuilder sb = new StringBuilder();
        for (Object p : space) {
            Method mn = p.getClass().getMethod("min"), mx = p.getClass().getMethod("max");
            sb.append(mn.invoke(p)).append(',').append(mx.invoke(p)).append(' ');
        }
        String cn = node.getClass().getSimpleName();
        if (cn.equals("Leaf")) {
            out.println("L " + depth + " " + sb + fValue.get(node));
        } else {
            Object[] ch = (Object[]) fChildren.get(node);
            out.println("N " + depth + " " + sb + ch.length);
            for (Object c : ch) dump(c, depth + 1);
        }
    }
    public static void main(String[] a) throws Exception {
        Class<?> sc = Class.forName("net.minecraft.SharedConstants");
        try { sc.getMethod("tryDetectVersion").invoke(null); } catch (Exception e) { System.err.println("ver " + e); }
        Class<?> bs = Class.forName("net.minecraft.server.Bootstrap");
        bs.getMethod("bootStrap").invoke(null);
        Class<?> pre = Class.forName("net.minecraft.world.level.biome.MultiNoiseBiomeSourceParameterList$Preset");
        Method g = pre.getDeclaredMethod("generateOverworldBiomes", Function.class);
        g.setAccessible(true);
        Function<Object, Object> id = x -> x;
        Object pl = g.invoke(null, id);
        Class<?> plc = Class.forName("net.minecraft.world.level.biome.Climate$ParameterList");
        Field fv = plc.getDeclaredField("values"); fv.setAccessible(true);
        Field fi = plc.getDeclaredField("index"); fi.setAccessible(true);
        List<?> vals = (List<?>) fv.get(pl);
        out = new PrintWriter(new FileWriter(a[0]));
        out.println("# values " + vals.size());
        for (Object pr : vals) {
            Object pt = pr.getClass().getMethod("getFirst").invoke(pr);
            Object bio = pr.getClass().getMethod("getSecond").invoke(pr);
            out.println("P " + pt + " " + bio);
        }
        Object rt = fi.get(pl);
        Class<?> rtc = Class.forName("net.minecraft.world.level.biome.Climate$RTree");
        Field fr = rtc.getDeclaredField("root"); fr.setAccessible(true);
        Class<?> nc = Class.forName("net.minecraft.world.level.biome.Climate$RTree$Node");
        fSpace = nc.getDeclaredField("parameterSpace"); fSpace.setAccessible(true);
        fChildren = Class.forName("net.minecraft.world.level.biome.Climate$RTree$SubTree").getDeclaredField("children"); fChildren.setAccessible(true);
        fValue = Class.forName("net.minecraft.world.level.biome.Climate$RTree$Leaf").getDeclaredField("value"); fValue.setAccessible(true);
        dump(fr.get(rt), 0);
        out.close();
        System.out.println("ok " + vals.size());
    }
}
