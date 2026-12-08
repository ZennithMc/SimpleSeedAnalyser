package ssaagent;

import java.lang.classfile.*;
import java.lang.classfile.instruction.ReturnInstruction;
import java.lang.constant.ClassDesc;
import java.lang.constant.MethodTypeDesc;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.security.ProtectionDomain;

public class Agent {
    public static void premain(String args, Instrumentation inst) {
        String path = args, opt = "";
        if (args != null && args.contains(",")) { path = args.substring(0, args.indexOf(',')); opt = args.substring(args.indexOf(',') + 1); }
        Log.open(path);
        if (opt.contains("features")) inst.addTransformer(new FeatureHook());     // (27/11) every feature placed
        if (opt.contains("trace")) inst.addTransformer(new TreeHook());           // (03/12) trunk / foliage / decorators
        // (28/11) obfuscated versions (≤ 1.21.11): cls=<ChunkGenerator's class>,m=<applyBiomeDecoration's name>,
        // sig=<its descriptor> — the class holding the "Feature placement" string (tools: see README.txt)
        String cls0 = "net/minecraft/world/level/chunk/ChunkGenerator", m0 = "applyBiomeDecoration", sig0 = null;
        for (String o : opt.split(",")) {
            if (o.startsWith("cls=")) cls0 = o.substring(4);
            if (o.startsWith("m=")) m0 = o.substring(2);
            if (o.startsWith("sig=")) sig0 = o.substring(4);
        }
        final String cls = cls0, mname = m0, msig = sig0;
        inst.addTransformer(new ClassFileTransformer() {
            public byte[] transform(ClassLoader l, String name, Class<?> c, ProtectionDomain d, byte[] b) {
                if (!cls.equals(name)) return null;
                try {
                    ClassFile cf = ClassFile.of();
                    ClassModel m = cf.parse(b);
                    ClassDesc log = ClassDesc.of("ssaagent.Log");
                    MethodTypeDesc sig = MethodTypeDesc.ofDescriptor("(Ljava/lang/Object;)V");
                    ClassTransform ct = ClassTransform.transformingMethodBodies(
                        mm -> mm.methodName().equalsString(mname)
                              && (msig == null || mm.methodType().equalsString(msig)),
                        CodeTransform.ofStateful(() -> new CodeTransform() {
                            boolean first = true;
                            public void accept(CodeBuilder cb, CodeElement e) {
                                if (first && e instanceof Instruction) {
                                    cb.aload(2); cb.invokestatic(log, "enter", sig);
                                    first = false;
                                }
                                if (e instanceof ReturnInstruction) { cb.aload(2); cb.invokestatic(log, "exit", sig); }
                                cb.with(e);
                            }
                        }));
                    byte[] out = cf.transformClass(m, ct);
                    System.err.println("[ssaagent] instrumented ChunkGenerator.applyBiomeDecoration");
                    return out;
                } catch (Throwable t) { t.printStackTrace(); return null; }
            }
        });
    }

    /** (03/12) "T <class> <method> <random state>" at the entry of the tree pieces (option "trace"): trunk placers'
     *  placeTrunk, foliage placers' createFoliage (the 9-argument one), tree decorators' place(Context). */
    static class TreeHook implements ClassFileTransformer {
        public byte[] transform(ClassLoader l, String name, Class<?> c, ProtectionDomain d, byte[] b) {
            if (name == null) return null;
            String pk = "net/minecraft/world/level/levelgen/feature/";
            int slot;
            String meth;
            if (name.startsWith(pk + "trunkplacers/")) { meth = "placeTrunk"; slot = 3; }
            else if (name.startsWith(pk + "foliageplacers/")) { meth = "createFoliage"; slot = 3; }
            else if (name.startsWith(pk + "treedecorators/")) { meth = "place"; slot = 1; }
            else return null;
            final int sl = slot;
            final String mn = meth;
            try {
                ClassFile cf = ClassFile.of();
                ClassModel m = cf.parse(b);
                ClassDesc log = ClassDesc.of("ssaagent.Log");
                MethodTypeDesc sig = MethodTypeDesc.ofDescriptor("(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Object;)V");
                ClassTransform ct = ClassTransform.transformingMethodBodies(
                    mm -> mm.methodName().equalsString(mn) && mm.code().isPresent()
                          && (mm.flags().flagsMask() & 0x0008) == 0
                          && (!mn.equals("createFoliage") || mm.methodTypeSymbol().parameterCount() == 9)
                          && (!mn.equals("place") || mm.methodTypeSymbol().parameterCount() == 1),
                    CodeTransform.ofStateful(() -> new CodeTransform() {
                        boolean first = true;
                        public void accept(CodeBuilder cb, CodeElement e) {
                            if (first && e instanceof Instruction) {
                                cb.aload(0); cb.ldc(mn); cb.aload(sl); cb.invokestatic(log, "trace", sig);
                                first = false;
                            }
                            cb.with(e);
                        }
                    }));
                MethodTypeDesc sig2 = MethodTypeDesc.ofDescriptor("(Ljava/lang/Object;Ljava/lang/Object;)V");
                ClassTransform ct2 = ClassTransform.transformingMethodBodies(
                    mm -> mm.methodName().equalsString("attemptToPlaceBlockAbove") && mm.code().isPresent(),
                    CodeTransform.ofStateful(() -> new CodeTransform() {
                        boolean first = true;
                        public void accept(CodeBuilder cb, CodeElement e) {
                            if (first && e instanceof Instruction) {
                                cb.aload(1); cb.aload(2); cb.invokestatic(log, "trace2", sig2);
                                first = false;
                            }
                            cb.with(e);
                        }
                    }));
                byte[] b1 = cf.transformClass(m, ct);
                return cf.transformClass(cf.parse(b1), ct2);
            } catch (Throwable t) { t.printStackTrace(); return null; }
        }
    }

    /** (27/11) ConfiguredFeature.place(level, generator, random, origin): "F <feature> x y z <random state>" at entry,
     *  "R <result>" at exit (log option "features"). */
    static class FeatureHook implements ClassFileTransformer {
        public byte[] transform(ClassLoader l, String name, Class<?> c, ProtectionDomain d, byte[] b) {
            // 26.2: ConfiguredFeature.place; (03/12) 26.3+: every feature record's place(level, generator, random, pos)
            boolean cfd = "net/minecraft/world/level/levelgen/feature/ConfiguredFeature".equals(name);
            if (!cfd && (name == null || !name.startsWith("net/minecraft/world/level/levelgen/feature/"))) return null;
            if (!cfd) {
                String pd = "(Lnet/minecraft/world/level/WorldGenLevel;Lnet/minecraft/world/level/chunk/ChunkGenerator;"
                         + "Lnet/minecraft/util/RandomSource;Lnet/minecraft/core/BlockPos;)Z";
                try {
                    ClassModel m0 = ClassFile.of().parse(b);
                    boolean has = false;
                    for (MethodModel mm : m0.methods())
                        if (mm.methodName().equalsString("place") && mm.methodType().equalsString(pd)
                            && mm.code().isPresent()) has = true;
                    if (!has) return null;
                } catch (Throwable t) { return null; }
            }
            try {
                ClassFile cf = ClassFile.of();
                ClassModel m = cf.parse(b);
                ClassDesc log = ClassDesc.of("ssaagent.Log");
                MethodTypeDesc sig = MethodTypeDesc.ofDescriptor("(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;)V");
                MethodTypeDesc rsig = MethodTypeDesc.ofDescriptor("(Z)V");
                ClassTransform ct = ClassTransform.transformingMethodBodies(
                    mm -> mm.methodName().equalsString("place") && mm.methodTypeSymbol().parameterCount() == 4
                          && mm.code().isPresent(),
                    CodeTransform.ofStateful(() -> new CodeTransform() {
                        boolean first = true;
                        public void accept(CodeBuilder cb, CodeElement e) {
                            if (first && e instanceof Instruction) {
                                cb.aload(0); cb.aload(3); cb.aload(4); cb.invokestatic(log, "feat", sig);
                                first = false;
                            }
                            if (e instanceof ReturnInstruction) { cb.dup(); cb.invokestatic(log, "res", rsig); }
                            cb.with(e);
                        }
                    }));
                byte[] out = cf.transformClass(m, ct);
                if (cfd) System.err.println("[ssaagent] instrumented ConfiguredFeature.place");
                return out;
            } catch (Throwable t) { t.printStackTrace(); return null; }
        }
    }
}
