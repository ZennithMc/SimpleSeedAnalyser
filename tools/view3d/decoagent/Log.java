package ssaagent;

import java.io.*;

public class Log {
    static PrintWriter w;
    static long n;
    static synchronized void open(String path) {
        try { w = new PrintWriter(new FileWriter(path == null ? "deco_order.log" : path, true), true); }
        catch (IOException e) { throw new RuntimeException(e); }
    }
    static java.lang.reflect.Method mPos;
    static String pos(Object chunk) {
        try {
            if (mPos == null) {
                try { mPos = chunk.getClass().getMethod("getPos"); }
                catch (NoSuchMethodException e) {          // (28/11) obfuscated: the no-argument method giving "[x, z]"
                    for (java.lang.reflect.Method m : chunk.getClass().getMethods()) {
                        if (m.getParameterCount() != 0 || m.getReturnType().isPrimitive()
                            || m.getReturnType() == String.class || m.getReturnType().isArray()) continue;
                        try {
                            Object v = m.invoke(chunk);
                            if (v != null && v.toString().matches("\\[-?\\d+, -?\\d+\\]")) { mPos = m; break; }
                        } catch (Exception x) { }
                    }
                }
            }
            return mPos == null ? "?" : mPos.invoke(chunk).toString();
        } catch (Exception e) { return "?"; }
    }
    public static synchronized void enter(Object chunk) {
        w.println("E " + (n++) + " " + pos(chunk) + " " + Thread.currentThread().getName() + " " + System.nanoTime());
    }
    public static synchronized void exit(Object chunk) {
        w.println("X " + (n++) + " " + pos(chunk) + " " + Thread.currentThread().getName() + " " + System.nanoTime());
    }

    static java.lang.reflect.Field fRs, fRng, fLo, fHi, fLeg;
    static String rstate(Object r) {
        try {
            Object x = r;
            for (int k = 0; k < 4 && x != null; k++) {
                Class<?> c = x.getClass();
                String cn = c.getSimpleName();
                if (cn.equals("WorldgenRandom")) { x = field(c, "randomSource").get(x); continue; }
                if (cn.equals("XoroshiroRandomSource")) { x = field(c, "randomNumberGenerator").get(x); continue; }
                if (cn.equals("Xoroshiro128PlusPlus"))
                    return Long.toHexString(field(c, "seedLo").getLong(x)) + ":" + Long.toHexString(field(c, "seedHi").getLong(x));
                if (cn.equals("LegacyRandomSource") || cn.equals("SingleThreadedRandomSource")) {
                    java.lang.reflect.Field f = field(c, "seed");
                    Object v = f.get(x);
                    return "L" + (v instanceof java.util.concurrent.atomic.AtomicLong ? Long.toHexString(((java.util.concurrent.atomic.AtomicLong) v).get()) : Long.toHexString(((Number) v).longValue()));
                }
                return cn;
            }
        } catch (Exception e) { return "?" + e; }
        return "?";
    }
    static java.lang.reflect.Field field(Class<?> c, String n) throws Exception {
        for (Class<?> k = c; k != null; k = k.getSuperclass()) {
            try { java.lang.reflect.Field f = k.getDeclaredField(n); f.setAccessible(true); return f; } catch (NoSuchFieldException e) { }
        }
        throw new NoSuchFieldException(n);
    }
    public static synchronized void feat(Object cf, Object random, Object pos) {
        String fn = "?";
        try { fn = cf.getClass().getMethod("feature").invoke(cf).getClass().getSimpleName(); }
        catch (Exception e) { fn = cf.getClass().getSimpleName(); }       // (03/12) 26.3+: the feature record itself
        String p = String.valueOf(pos);
        w.println("F " + fn + " " + p.replace("BlockPos{x=", "").replace(", y=", " ").replace(", z=", " ").replace("}", "") + " " + rstate(random));
    }
    /** (03/12) a tree piece's entry: its random (a RandomSource, or a decorator Context's random()). */
    public static synchronized void trace(Object self, String m, Object r) {
        Object x = r;
        try {
            java.lang.reflect.Method rm = r.getClass().getMethod("random");
            x = rm.invoke(r);
        } catch (Exception e) { }
        w.println("T " + self.getClass().getSimpleName() + " " + m + " " + rstate(x));
    }
    /** (03/12) PlaceOnGroundDecorator's tries: the position, the random. */
    public static synchronized void trace2(Object ctx, Object pos) {
        Object x = ctx;
        try { x = ctx.getClass().getMethod("random").invoke(ctx); } catch (Exception e) { }
        String p = String.valueOf(pos);
        w.println("A " + p.replace("BlockPos{x=", "").replace(", y=", " ").replace(", z=", " ").replace("}", "") + " " + rstate(x));
    }
    public static synchronized void res(boolean ok) { w.println("R " + (ok ? 1 : 0)); }
}
