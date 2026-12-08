decoagent — (27/11) a Java agent for a test server that logs the order the server decorates chunks in
(ChunkGenerator.applyBiomeDecoration: "E n [cx, cz] thread nanotime" at entry, "X …" at exit).

    javac -d out *.java   (package ssaagent: put Agent.java / Log.java in ssaagent/)
    printf 'Premain-Class: ssaagent.Agent\n' > manifest.txt && jar cfm decoagent.jar manifest.txt -C out .
    java -Dmax.bg.threads=1 -javaagent:decoagent.jar=<log path> -cp <server classpath> net.minecraft.server.Main --nogui

check_deco.py ORDER=log:<log path> decorates in that order (dense forests, sculk, dripstone depend on it).

(27/11) -javaagent:decoagent.jar=<log path>,features also logs every ConfiguredFeature.place call:
"F <Feature class> x y z <random state>" (Xoroshiro lo:hi, or L<seed> for a legacy random) then "R 0|1" (its result).
Compare with SSA's (deco.py, SSA_W3_NOVM=1 + a hook on Decorator.place_configured) to find where the randoms part.

(28/11) Obfuscated versions (1.18.2 – 1.21.11): name ChunkGenerator and applyBiomeDecoration —
-javaagent:decoagent.jar=<log path>,cls=<class>,m=<method>,sig=<descriptor>; the class is the one with the string
"Feature placement" (javap -c -p): 1.18.2 cqr a (Lcbn;Lcqq;Lcbm;)V, 1.19.2 cxk a (Lchp;Lcxj;Lcho;)V,
1.19.4 ddo a (Lcnb;Lddn;Lcmz;)V, 1.20.6 dub a (Ldcv;Ldua;Ldct;)V, 1.21.1 duz a (Ldds;Lduy;Lddq;)V,
1.21.4 dyu a (Ldhh;Ldyt;Ldhf;)V, 1.21.5 edo a (Ldli;Ledn;Ldlf;)V, 1.21.11 eqg a (Ldxn;Leqf;Ldxk;)V.
The chunk position: the chunk's no-argument method whose value prints as "[x, z]" (ChunkPos.toString).

(03/12) ",trace" also logs "T <class> <method> <random state>" at the entry of the trunk placers' placeTrunk, the
foliage placers' createFoliage and the tree decorators' place, and "A x y z <random>" for each try of
PlaceOnGroundDecorator (26.3 jar, unobfuscated).
